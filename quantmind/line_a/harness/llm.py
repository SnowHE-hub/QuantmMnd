"""quantmind.line_a.harness.llm — 大模型调用层（03_final_plan_v2 第 8.1、8.4、9 节）.

先接口、后实现：上层（工具循环、六个角色）只依赖 `LLM.chat()` 和 `LLMResult`，换提供方不改上层。
第一版实现 DeepSeek（OpenAI 兼容接口，`https://api.deepseek.com/chat/completions`）。

安全与可复现：
- **密钥**：运行时从环境变量读取；WSL 里读不到时，通过 Windows 互操作读取 Windows 的系统环境变量。
  只放在内存里，不打印、不写日志、不进任何产物（`LLMResult`、账本、缓存都不含密钥和请求头）。
- **只发公开材料**：发送前检查消息内容，含账户规模、持仓、资金账户等敏感字样就拒绝发送（`PrivateContentError`）。
- **账本**：每次请求记录模型、请求哈希、token 用量、估算费用、耗时、结果哈希（JSONL，只追加）。
- **预算**：累计估算费用超过上限就拒绝新请求（`BudgetExceededError`）。
- **缓存**：同一请求哈希（模型 + 消息 + 参数 + 工具 + Schema）已有成功结果时直接复用，重放和断点恢复不重复付费。
- **网络**：始终校验证书。证书校验失败（例如校园网防火墙解密 HTTPS，2026-10-21 在悉尼大学网络上遇到）时，
  抛出 TLSInterceptionError 并停止。不关闭校验，不安装第三方根证书，否则密钥会暴露给中间设备。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BJ = timezone(timedelta(hours=8))
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
# 本机后端（X7，T-041 / T-048）：WSL 里的 llama.cpp llama-server（OpenAI 兼容接口），加载 Qwen3.5-9B 的 GGUF；
# 不需要密钥，不出本机，费用记 0。不用 Ollama：Ollama 0.30.6 跑 qwen3.5 时不执行 JSON Schema 约束（2026-10-23 实测）
LOCAL_URL = os.environ.get("QM_LOCAL_LLM_URL", "http://127.0.0.1:8091/v1/chat/completions")
# 元 / 百万 tokens：(缓存命中输入, 未命中输入, 输出)；来源 api-docs.deepseek.com 价格页（2026-10-21 查阅）
PRICES = {"deepseek-flash": {"idle": (0.02, 1.0, 4.0), "peak": (0.04, 2.0, 8.0)},
          "deepseek-v4-pro": {"idle": (0.15, 4.5, 13.5), "peak": (0.30, 9.0, 27.0)}}
# 兜底检查（结构上 Harness 本来就不把账户信息放进提示词）；只列不会出现在公开公告里的说法，避免误拦。
# 2026-10-23（T-048）：去掉"账户资金""资金账户""持仓市值""可用资金"——上市公司公告里常见（募集资金账户、基金持仓市值），
# 试跑中把两份公开公告误拦了；保留第一人称和专用标记
PRIVATE_PATTERNS = (r"账户规模", r"我的持仓", r"真实持仓", r"我的账户", r"本人账户",
                    r"account[_ ]?size", r"my holdings", r"\[PRIVATE\]")


class PrivateContentError(ValueError):
    pass


class BudgetExceededError(RuntimeError):
    pass


class TLSInterceptionError(RuntimeError):
    """证书校验失败（例如校园网防火墙在解密 HTTPS）：不发送请求、不重试，交给上层停止整个案例。"""


@dataclass
class LLMResult:
    content: str
    reasoning: str
    tool_calls: list[dict]
    finish_reason: str
    model: str
    model_version: str          # 服务端返回的模型标识（API 滚动版本要记录，跨月不声称是同一个模型）
    usage: dict
    cost_rmb: float
    latency_s: float
    request_hash: str
    cached: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _sha(b: bytes | str) -> str:
    return hashlib.sha256(b.encode("utf-8") if isinstance(b, str) else b).hexdigest()


def canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def is_peak(now: datetime | None = None) -> bool:
    """北京时间周一至周五 9:00–12:00、14:00–18:00 为高峰（法定节假日按空闲处理需要日历，第一版不区分，偏保守算高峰）。"""
    t = (now or datetime.now(BJ)).astimezone(BJ)
    if t.weekday() >= 5:
        return False
    m = t.hour * 60 + t.minute
    return 540 <= m < 720 or 840 <= m < 1080


def estimate_cost(model: str, usage: dict, now: datetime | None = None) -> float:
    p = PRICES.get(model)
    if p is None:
        return float("nan")
    hit, miss, out = p["peak" if is_peak(now) else "idle"]
    h = usage.get("prompt_cache_hit_tokens", 0)
    m = usage.get("prompt_cache_miss_tokens", max(0, usage.get("prompt_tokens", 0) - h))
    return (h * hit + m * miss + usage.get("completion_tokens", 0) * out) / 1e6


def assert_public(messages: list[dict]) -> None:
    for msg in messages:
        text = msg.get("content") or ""
        if not isinstance(text, str):
            text = canonical(text)
        for pat in PRIVATE_PATTERNS:
            if re.search(pat, text, flags=re.IGNORECASE):
                raise PrivateContentError(f"message contains a private-content marker ({pat}); not sent")


_KEY_CACHE: dict[str, str] = {}
_KEY_LOCK = threading.Lock()


def read_key(name: str = "DEEPSEEK_API_KEY") -> str:
    """环境变量优先；WSL 里没有时，从 Windows 的系统（Machine）与用户环境变量读取。返回值只留在内存里。
    进程内缓存，多线程共用一次读取；PowerShell 偶尔启动慢或返回空（6 路并发时见过），最多重试 3 次。"""
    v = os.environ.get(name, "").strip()
    if v:
        return v
    with _KEY_LOCK:
        if name in _KEY_CACHE:
            return _KEY_CACHE[name]
        ps = "powershell.exe" if os.name == "nt" else "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        if os.name == "nt" or Path(ps).exists():
            for _ in range(3):
                for scope in ("Machine", "User"):
                    try:
                        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command",
                                            f"[Environment]::GetEnvironmentVariable('{name}','{scope}')"],
                                           capture_output=True, text=True, timeout=30)
                    except subprocess.TimeoutExpired:
                        continue
                    v = r.stdout.strip()
                    if v:
                        _KEY_CACHE[name] = v
                        return v
    raise RuntimeError(f"{name} is not set")


@dataclass
class LLM:
    model: str = "deepseek-flash"
    ledger: Path | None = None              # JSONL 账本
    cache_dir: Path | None = None           # 请求哈希 → 结果
    budget_rmb: float = 20.0                # 本对象生命周期内的估算费用上限
    timeout_s: float = 300.0
    max_retries: int = 4
    transport: Any = None                   # 测试注入：callable(url, headers, body) -> (status, json)
    local: bool = False                     # True：本机 llama-server（LOCAL_URL），不读密钥，费用记 0
    spent_rmb: float = 0.0
    _key: str | None = field(default=None, repr=False)

    def _post(self, body: dict) -> tuple[int, dict]:
        if self.transport is not None:
            return self.transport(LOCAL_URL if self.local else DEEPSEEK_URL, {}, body)
        import httpx
        if self.local:
            r = httpx.post(LOCAL_URL, json=body, timeout=self.timeout_s)
            try:
                return r.status_code, r.json()
            except ValueError:
                return r.status_code, {"error": {"message": r.text[:500]}}
        if self._key is None:
            self._key = read_key()
        try:
            r = httpx.post(DEEPSEEK_URL, json=body, timeout=self.timeout_s,
                           headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"})
        except httpx.ConnectError as e:
            # 证书校验失败发生在 TLS 握手阶段，请求头（含密钥）还没有发出。绝不关闭校验、不重试。
            if "CERTIFICATE_VERIFY_FAILED" in str(e):
                raise TLSInterceptionError(
                    "TLS certificate verification failed for api.deepseek.com - the network may be decrypting HTTPS "
                    "(e.g. a campus firewall). The API key was not sent. Run again on a network without interception.") from None
            raise
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"error": {"message": r.text[:500]}}

    def chat(self, messages: list[dict], *, tools: list[dict] | None = None, json_mode: bool = False,
             thinking: str | None = None, max_tokens: int = 4096, meta: dict | None = None,
             schema: dict | None = None) -> LLMResult:
        """thinking：None = 关闭思考；"low" / "high" / "max" = 开启并设强度。
        schema：本机后端按 JSON Schema 约束解码（输出一定是合法 JSON 且符合结构）；DeepSeek 只支持 JSON 对象模式，
        schema 在那里只作为"要求 JSON 输出"，结构由调用方校验（T-048）。"""
        assert_public(messages)
        body: dict = {"model": self.model, "messages": messages, "max_tokens": max_tokens, "stream": False}
        if tools:
            body["tools"] = tools
        if schema is not None and self.local:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "output", "schema": schema,
                                                                               "strict": True}}
        elif json_mode or schema is not None:
            body["response_format"] = {"type": "json_object"}
        if self.local:                     # llama-server：Qwen3.5 的思考开关走聊天模板参数
            body["chat_template_kwargs"] = {"enable_thinking": bool(thinking)}
        elif thinking:
            body["thinking"] = {"type": "enabled"}
            body["reasoning_effort"] = thinking
        else:
            body["thinking"] = {"type": "disabled"}
        rh = _sha(canonical(body))
        cpath = self.cache_dir / f"{rh}.json" if self.cache_dir else None
        if cpath is not None and cpath.exists():
            res = LLMResult(**json.loads(cpath.read_text(encoding="utf-8")))
            res.cached = True
            self._log(res, meta, 200)
            return res
        if self.spent_rmb >= self.budget_rmb:
            raise BudgetExceededError(f"spent {self.spent_rmb:.4f} >= budget {self.budget_rmb}")
        t0, status, data = time.time(), 0, {}
        net_tries, attempt = 0, 0
        while True:
            try:
                status, data = self._post(body)
            except TLSInterceptionError:
                raise                                   # 证书校验失败：密钥没有发出，不重试
            except Exception as e:  # noqa: BLE001  手机热点偶尔断一下：连接被重置、读超时、对端断开，退避后重试
                import httpx
                if not isinstance(e, httpx.TransportError) or net_tries >= 6:
                    raise
                net_tries += 1
                time.sleep(min(120, 5 * 2 ** (net_tries - 1)))
                continue
            if status == 200:
                break
            attempt += 1
            if status in (429, 500, 502, 503, 504) and attempt <= self.max_retries:
                time.sleep(min(60, 2 ** attempt * 2))
                continue
            msg = (data.get("error") or {}).get("message", "") if isinstance(data, dict) else ""
            raise RuntimeError(f"LLM request failed: HTTP {status} {msg[:200]}")
        ch = data["choices"][0]
        m = ch.get("message", {})
        usage = data.get("usage", {})
        cost = 0.0 if self.local else estimate_cost(self.model, usage)
        self.spent_rmb += cost if cost == cost else 0.0
        res = LLMResult(content=m.get("content") or "",
                        reasoning=m.get("reasoning_content") or m.get("reasoning") or "",
                        tool_calls=m.get("tool_calls") or [], finish_reason=ch.get("finish_reason", ""),
                        model=self.model, model_version=str(data.get("model", "")), usage=usage, cost_rmb=cost,
                        latency_s=round(time.time() - t0, 3), request_hash=rh)
        if cpath is not None:
            cpath.parent.mkdir(parents=True, exist_ok=True)
            tmp = cpath.with_suffix(".tmp")
            tmp.write_text(canonical(res.to_dict()), encoding="utf-8")
            os.replace(tmp, cpath)
        self._log(res, meta, status)
        return res

    def _log(self, res: LLMResult, meta: dict | None, status: int) -> None:
        if self.ledger is None:
            return
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        rec = {"utc": datetime.now(UTC).isoformat(timespec="seconds"), "status": status,
               "model": res.model, "model_version": res.model_version, "request_hash": res.request_hash,
               "cached": res.cached, "usage": res.usage, "cost_rmb": 0.0 if res.cached else res.cost_rmb,
               "latency_s": res.latency_s, "finish_reason": res.finish_reason,
               "content_sha256": _sha(res.content), "meta": meta or {}}
        with self.ledger.open("a", encoding="utf-8") as f:
            f.write(canonical(rec) + "\n")


# ============================================================================ U9：外部提供方（智谱 GLM、Anthropic Claude）
# 上面的 DeepSeek / 本机后端（LLM 类及其 _post / chat / _log）一字未改；tests/v2/test_llm_providers.py 有逐字节回归。
# 外部提供方：
# - 密钥只由调用方注入的 key_fn 在发送那一刻取（quantmind.v2.llm_keys：Windows 系统环境变量 GLM_API_KEY / CLAUDE_API_KEY），
#   只放在请求头里；LLMResult、缓存、账本、异常信息都不含密钥与请求头；
# - 发送前同一套 assert_public 私密检查；
# - 硬预算（ProviderBudget，configs/v2/llm_budget.yaml）：每次调用之前读账本，按最坏情况（输入按请求体 UTF-8 字节数、
#   输出按 max_tokens）估算，超限就拒绝、不发请求；没有配预算的真实调用一律拒绝；
# - 始终校验证书；证书校验失败（例如校园网解密 HTTPS）抛 TLSInterceptionError，不重试。
CLAUDE_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
GLM_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
PROVIDER_URLS = {"claude": CLAUDE_URL, "glm": GLM_URL}


def _utc_date(rec: dict) -> str:
    return str(rec.get("utc", ""))[:10]


class ProviderBudget:
    """外部提供方的硬预算。cfg = configs/v2/llm_budget.yaml；账本目录里所有 *.jsonl 都算（缓存命中、失败请求不计）。"""

    def __init__(self, cfg: dict, ledger_dir: Path | None = None, today: Any = None):
        self.cfg = cfg
        self.ledger_dir = Path(ledger_dir or cfg["ledger_dir"])
        self.today = today or (lambda: datetime.now(UTC).strftime("%Y-%m-%d"))

    def rows(self, provider: str) -> list[dict]:
        out = []
        if not self.ledger_dir.exists():
            return out
        for p in sorted(self.ledger_dir.glob("*.jsonl")):
            for line in p.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                if r.get("provider") == provider and not r.get("cached") and r.get("status") == 200:
                    out.append(r)
        return out

    def claude_price(self, model: str, prompt_tokens: int) -> dict:
        m = self.cfg["claude"]["models"].get(model)
        if m is None:
            raise BudgetExceededError(f"Claude 模型 {model} 不在 llm_budget.yaml 的价格表里，拒绝调用（不猜价格）")
        if "tiers" in m:
            for t in m["tiers"]:
                if t.get("max_prompt_tokens") is None or prompt_tokens <= t["max_prompt_tokens"]:
                    return t
        return m

    def claude_cost(self, model: str, usage: dict) -> float:
        """美元：按 usage 的四类 token 与官方价格（美元 / 百万 tokens）。"""
        i = int(usage.get("input_tokens", 0) or 0)
        cw = int(usage.get("cache_creation_input_tokens", 0) or 0)
        cr = int(usage.get("cache_read_input_tokens", 0) or 0)
        o = int(usage.get("output_tokens", 0) or 0)
        p = self.claude_price(model, i + cw + cr)
        return (i * p["input"] + cw * p["cache_write_5m"] + cr * p["cache_read"] + o * p["output"]) / 1e6

    def claude_spent(self) -> float:
        w = self.cfg["claude"]["window"]
        return sum(float(r.get("cost_usd") or 0.0) for r in self.rows("claude") if str(w["start"]) <= _utc_date(r) <= str(w["end"]))

    def glm_used(self, model: str) -> int:
        return sum(int(r.get("tokens") or 0) for r in self.rows("glm") if r.get("model") == model)

    def check(self, provider: str, model: str, in_tokens_upper: int, max_tokens: int) -> dict:
        """调用之前：最坏情况下会不会超限。超了抛 BudgetExceededError（请求不发出）；否则返回估算（写进账本）。"""
        if provider == "claude":
            c = self.cfg["claude"]
            day = self.today()
            if not (str(c["window"]["start"]) <= day <= str(c["window"]["end"])):
                raise BudgetExceededError(f"Claude 预算窗口 {c['window']['start']}～{c['window']['end']} 之外（今天 {day}），"
                                          "拒绝调用；需要人工续期")
            worst = self.claude_cost(model, {"input_tokens": in_tokens_upper, "output_tokens": max_tokens})
            spent = self.claude_spent()
            if spent + worst > float(c["cap_usd"]):
                raise BudgetExceededError(f"Claude 已用 {spent:.4f} 美元 + 本次最坏 {worst:.4f} 美元 > 上限 {c['cap_usd']} 美元，拒绝调用")
            return {"worst_usd": round(worst, 6), "spent_usd_before": round(spent, 6), "cap_usd": float(c["cap_usd"])}
        if provider == "glm":
            packs = self.cfg["glm"]["packs"]
            if model not in packs:
                raise BudgetExceededError(f"GLM 模型 {model} 没有登记免费资源包，拒绝调用（只用免费资源包）")
            used = self.glm_used(model)
            worst = int(in_tokens_upper) + int(max_tokens)
            if used + worst > int(packs[model]):
                raise BudgetExceededError(f"GLM {model} 已用 {used} tokens + 本次最坏 {worst} > 资源包 {packs[model]}，拒绝调用")
            return {"worst_tokens": worst, "used_tokens_before": used, "pack_tokens": int(packs[model])}
        raise BudgetExceededError(f"未知提供方 {provider}")


@dataclass
class ExternalLLM(LLM):
    """GLM（OpenAI 兼容接口）与 Claude（Messages API）。接口与 LLM.chat 相同，返回 LLMResult。
    费用不按人民币记（cost_rmb = 0）：Claude 记 cost_usd，GLM 记 tokens（免费资源包），都在账本里。
    本轮只接入纯文本消息与工具定义；含 tool / tool_calls 的多轮消息（工具循环）在 Claude 上还没有转换，会拒绝。"""
    provider: str = "glm"                   # glm / claude
    key_fn: Any = field(default=None, repr=False)   # () -> str，发送那一刻才调用
    guard: Any = None                       # ProviderBudget；真实调用必须有
    effort: str | None = None               # Claude：output_config.effort（low / medium / high / xhigh / max）
    spent_usd: float = 0.0
    spent_tokens: int = 0

    def __post_init__(self):
        if self.provider not in PROVIDER_URLS:
            raise ValueError(f"未知提供方 {self.provider}")

    # ---------------------------------------------------------------- 请求体
    def _body(self, messages, tools, json_mode, max_tokens) -> dict:
        if self.provider == "glm":
            body: dict = {"model": self.model, "messages": messages, "max_tokens": max_tokens, "stream": False}
            if tools:
                body["tools"] = tools
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            return body
        if any(m.get("role") == "tool" or m.get("tool_calls") or not isinstance(m.get("content"), str) for m in messages):
            raise NotImplementedError("Claude 提供方本轮只接入纯文本消息（工具循环的多轮消息还没有转换）")
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        if json_mode:
            system = (system + "\n\n" if system else "") + "只输出一个 JSON 对象，不要输出其他文字。"
        body = {"model": self.model, "max_tokens": max_tokens,
                "messages": [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] in ("user", "assistant")]}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [{"name": t["function"]["name"], "description": t["function"].get("description", ""),
                              "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}}} for t in tools]
        if self.effort:
            body["output_config"] = {"effort": self.effort}
        return body

    # ---------------------------------------------------------------- 发送
    def _post(self, body: dict) -> tuple[int, dict]:
        url = PROVIDER_URLS[self.provider]
        if self.transport is not None:
            return self.transport(url, {}, body)
        if self.key_fn is None:
            raise RuntimeError(f"{self.provider} 没有配置 key_fn，拒绝发送")
        import httpx
        key = self.key_fn()
        if self.provider == "claude":
            headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}
        else:
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        host = url.split("/")[2]
        try:
            r = httpx.post(url, json=body, timeout=self.timeout_s, headers=headers)
        except httpx.ConnectError as e:
            if "CERTIFICATE_VERIFY_FAILED" in str(e):
                raise TLSInterceptionError(f"TLS certificate verification failed for {host} - the network may be "
                                           "decrypting HTTPS. The API key was not sent.") from None
            raise RuntimeError(f"{self.provider} 连接失败：{type(e).__name__}") from None
        except httpx.TransportError as e:
            raise RuntimeError(f"{self.provider} 网络错误：{type(e).__name__}") from None
        finally:
            del headers
        try:
            data = r.json()
        except ValueError:
            data = {"error": {"message": r.text[:300]}}
        text = canonical(data)
        if key and key in text:                     # 极端情况：服务端回显了密钥
            data = json.loads(text.replace(key, "***"))
        return r.status_code, data

    # ---------------------------------------------------------------- 调用
    def chat(self, messages: list[dict], *, tools: list[dict] | None = None, json_mode: bool = False,
             thinking: str | None = None, max_tokens: int = 4096, meta: dict | None = None,
             schema: dict | None = None) -> LLMResult:
        """thinking 在这两个提供方上不改变请求（Claude Sonnet / Haiku 5.5 是自适应思考，GLM-5.3-Flash 只支持开启思考）。"""
        assert_public(messages)
        body = self._body(messages, tools, json_mode or schema is not None, max_tokens)
        rh = _sha(canonical({"provider": self.provider, "body": body}))
        cpath = self.cache_dir / f"{rh}.json" if self.cache_dir else None
        if cpath is not None and cpath.exists():
            res = LLMResult(**json.loads(cpath.read_text(encoding="utf-8")))
            res.cached = True
            self._log_ext(res, meta, 200, 0.0, 0, None)
            return res
        est = None
        if self.transport is None:
            if self.guard is None:
                raise BudgetExceededError(f"{self.provider} 没有配置硬预算（ProviderBudget），拒绝调用")
            est = self.guard.check(self.provider, self.model, len(canonical(body).encode("utf-8")), max_tokens)
        t0, attempt = time.time(), 0
        while True:
            status, data = self._post(body)
            if status == 200:
                break
            attempt += 1
            if status in (429, 500, 502, 503, 504, 529) and attempt <= self.max_retries:
                time.sleep(min(60, 2 ** attempt * 2))
                continue
            msg = (data.get("error") or {}).get("message", "") if isinstance(data, dict) else ""
            raise RuntimeError(f"{self.provider} request failed: HTTP {status} {str(msg)[:200]}")
        if self.provider == "claude":
            blocks = data.get("content") or []
            content = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            reasoning = "".join(b.get("thinking", "") for b in blocks if b.get("type") == "thinking")
            tool_calls = [{"id": b.get("id"), "type": "function",
                           "function": {"name": b.get("name"), "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}}
                          for b in blocks if b.get("type") == "tool_use"]
            finish, usage = data.get("stop_reason", ""), data.get("usage", {}) or {}
            try:
                cost_usd = self.guard.claude_cost(self.model, usage) if self.guard is not None else float("nan")
            except BudgetExceededError:
                cost_usd = float("nan")
            tokens = sum(int(usage.get(k, 0) or 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                                             "cache_read_input_tokens", "output_tokens"))
        else:
            ch = data["choices"][0]
            m = ch.get("message", {})
            content, reasoning = m.get("content") or "", m.get("reasoning_content") or ""
            tool_calls, finish, usage = m.get("tool_calls") or [], ch.get("finish_reason", ""), data.get("usage", {}) or {}
            cost_usd = 0.0
            tokens = int(usage.get("total_tokens") or (int(usage.get("prompt_tokens", 0)) + int(usage.get("completion_tokens", 0))))
        self.spent_usd += cost_usd if cost_usd == cost_usd else 0.0
        self.spent_tokens += tokens
        res = LLMResult(content=content, reasoning=reasoning, tool_calls=tool_calls, finish_reason=finish, model=self.model,
                        model_version=str(data.get("model", "")), usage=usage, cost_rmb=0.0,
                        latency_s=round(time.time() - t0, 3), request_hash=rh)
        if cpath is not None:
            cpath.parent.mkdir(parents=True, exist_ok=True)
            tmp = cpath.with_suffix(".tmp")
            tmp.write_text(canonical(res.to_dict()), encoding="utf-8")
            os.replace(tmp, cpath)
        self._log_ext(res, meta, status, cost_usd, tokens, est)
        return res

    def _log_ext(self, res: LLMResult, meta: dict | None, status: int, cost_usd: float, tokens: int, est: dict | None) -> None:
        if self.ledger is None:
            return
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        rec = {"utc": datetime.now(UTC).isoformat(timespec="seconds"), "provider": self.provider, "status": status,
               "model": res.model, "model_version": res.model_version, "request_hash": res.request_hash,
               "cached": res.cached, "usage": res.usage, "cost_usd": 0.0 if res.cached else cost_usd,
               "tokens": 0 if res.cached else tokens, "pre_check": est, "latency_s": res.latency_s,
               "finish_reason": res.finish_reason, "content_sha256": _sha(res.content), "meta": meta or {}}
        with self.ledger.open("a", encoding="utf-8") as f:
            f.write(canonical(rec) + "\n")
