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
import logging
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


# ---------------------------------------------------------------------------- 服务端错误归一化（U19 G5）
# 都继承 RuntimeError，信息文字与原来相同；上层按类型捕获（不再在异常文字里找 "context"）。
class ProviderError(RuntimeError):
    """服务端返回非 200（重试之后仍失败）。status：HTTP 状态码。"""
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class ContextTooLong(ProviderError):
    """输入超出模型上下文（DeepSeek / 本机 llama-server / Claude / GLM 的超长报错归到这一类）。"""


class RateLimited(ProviderError):
    """限流（429）重试之后仍失败。"""


# 各家"上下文超长"的报错：DeepSeek / OpenAI 兼容 "maximum context length"；llama-server "exceeds the available context size"；
# Claude "prompt is too long"；GLM 中文提示。只在 400 / 413 / 422 上判断，其他状态码一律不是超长
_CONTEXT_PAT = re.compile(r"maximum context length|context (?:length|size|window)|exceeds? the (?:available )?context|"
                          r"prompt is too long|too many tokens|input is too long|上下文|超长|超过最大长度", re.IGNORECASE)


def provider_error(status: int, msg: str, text: str) -> ProviderError:
    """按状态码与服务端报错归一化成异常类型（信息文字 text 原样保留）。"""
    if status in (400, 413, 422) and _CONTEXT_PAT.search(str(msg or "")):
        return ContextTooLong(text, status)
    if status == 429:
        return RateLimited(text, status)
    return ProviderError(text, status)


# ---------------------------------------------------------------------------- effort 映射表（U19 G3）
# 自己的词汇：none / low / medium / high / xhigh / max（none = 不思考）。按"厂商 × 型号"查表得到请求体片段；
# 表里没有的档位：effort_policy = "strict" 抛 UnsupportedEffort；"degrade"（默认）就近降级，写 warning 日志并在账本里记
# {requested, applied, degraded, reason}。不再悄悄降级（原来：本机把各档压成开 / 关；外部提供方忽略 thinking；GLM 丢掉 effort）。
EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")
_PROVIDER_DEFAULT = "provider_default"          # Claude：不发 output_config，由服务端默认（Sonnet 5.5 默认 high，Haiku 5.5 默认 medium）


def _claude_effort_row() -> dict:
    return {lvl: {"output_config": {"effort": lvl}} for lvl in ("low", "medium", "high", "xhigh", "max")} | {_PROVIDER_DEFAULT: {}}


# (厂商, 型号) → {档位: 请求体片段}；型号 "*" 表示该厂商的全部型号。片段里键的顺序就是写进请求体的顺序。
EFFORT_TABLE: dict[tuple[str, str], dict[str, dict]] = {
    # DeepSeek：thinking 开关 + reasoning_effort（api-docs.deepseek.com；本项目一直只用 low / high / max）
    ("deepseek", "*"): {"none": {"thinking": {"type": "disabled"}},
                        **{lvl: {"thinking": {"type": "enabled"}, "reasoning_effort": lvl} for lvl in ("low", "high", "max")}},
    # 本机 llama-server（Qwen3.5 聊天模板）：只有开 / 关
    ("local", "*"): {"none": {"chat_template_kwargs": {"enable_thinking": False}},
                     "on": {"chat_template_kwargs": {"enable_thinking": True}}},
    # Claude Sonnet / Haiku 5.5：自适应思考，output_config.effort 五档；不能用 disabled 关掉思考（会 400），所以没有 none
    ("claude", "claude-sonnet-5-5"): _claude_effort_row(),
    ("claude", "claude-haiku-5-5"): _claude_effort_row(),
    # GLM-5.3-Flash / FlashX：thinking.type 只支持 enabled，没有档位；请求体不带字段
    ("glm", "glm-5.3-flash"): {"on": {}},
    ("glm", "glm-5.3-flashx"): {"on": {}},
}


class UnsupportedEffort(ValueError):
    """这个厂商 × 型号表达不了请求的档位（effort_policy = strict 时），或档位 / 型号根本没有登记。"""


@dataclass(frozen=True)
class EffortResult:
    requested: str
    applied: str
    degraded: bool
    reason: str
    body: dict

    def record(self) -> dict:
        return {"requested": self.requested, "applied": self.applied, "degraded": self.degraded, "reason": self.reason}


def _nearest(requested: str, supported: list[str]) -> str:
    if supported == ["on"]:
        return "on"
    if set(supported) == {"none", "on"}:
        return "none" if requested == "none" else "on"
    if requested == "none" and _PROVIDER_DEFAULT in supported:
        return _PROVIDER_DEFAULT                         # Claude 关不掉思考：交给服务端默认档
    lv = [s for s in supported if s in EFFORT_LEVELS]
    i = EFFORT_LEVELS.index(requested)
    return min(lv, key=lambda s: (abs(EFFORT_LEVELS.index(s) - i), -EFFORT_LEVELS.index(s)))   # 等距取高的一档


def resolve_effort(provider: str, model: str, requested: str | None, policy: str = "degrade") -> EffortResult:
    """requested：None 等于 "none"（不思考）。返回实际用的档位与请求体片段；表达不了时按 policy 报错或降级。"""
    req = "none" if requested is None else str(requested)
    if req not in EFFORT_LEVELS:
        raise UnsupportedEffort(f"effort {requested!r} 不是登记的档位（{', '.join(EFFORT_LEVELS)}）")
    row = EFFORT_TABLE.get((provider, model)) or EFFORT_TABLE.get((provider, "*"))
    if row is None:
        raise UnsupportedEffort(f"{provider} / {model} 没有登记 effort 映射（harness.llm.EFFORT_TABLE），拒绝调用")
    if req in row:
        return EffortResult(req, req, False, "", dict(row[req]))
    if policy == "strict":
        raise UnsupportedEffort(f"{provider} / {model} 表达不了 effort={req}（支持：{', '.join(row)}）")
    if policy != "degrade":
        raise UnsupportedEffort(f"未知的 effort_policy {policy!r}（strict / degrade）")
    applied = _nearest(req, list(row))
    reason = f"{provider} / {model} 不支持 {req}，降级为 {applied}（支持：{', '.join(row)}）"
    logging.getLogger("quantmind.harness.effort").warning(reason)
    return EffortResult(req, applied, True, reason, dict(row[applied]))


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


def _write_cache(cpath: Path, res: LLMResult) -> None:
    """缓存原子写入：临时文件名唯一（两个相同请求并发时不会写同一个临时文件、写坏缓存，U19 G8），再 os.replace。
    缓存文件的名字和内容与原来相同。"""
    import uuid
    cpath.parent.mkdir(parents=True, exist_ok=True)
    tmp = cpath.with_name(f"{cpath.stem}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(canonical(res.to_dict()), encoding="utf-8")
        os.replace(tmp, cpath)
    finally:
        if tmp.exists():                    # 只有 replace 之前出错时才会剩下
            tmp.unlink()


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
    effort_policy: str = "degrade"          # U19 G3：表达不了的档位 strict = 报错；degrade = 就近降级、写日志并记进账本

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
        # 思考档位按 EFFORT_TABLE 映射（U19 G3）：DeepSeek 的 none / low / high / max 与原来逐字节相同；
        # 本机（llama-server，Qwen3.5 聊天模板）只有开 / 关，low / high / max 降级为开时写日志并记进账本 meta.effort
        eff = resolve_effort("local" if self.local else "deepseek", self.model, thinking or None, self.effort_policy)
        body.update(eff.body)
        if eff.degraded:
            meta = {**(meta or {}), "effort": eff.record()}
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
            raise provider_error(status, msg, f"LLM request failed: HTTP {status} {msg[:200]}")   # 文字不变，类型归一化（G5）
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
            _write_cache(cpath, res)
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
        if res.tool_calls:                  # U19 G4：这一轮模型要调用的工具名（没有工具调用时不加字段，账本行与原来相同）
            rec["tool_names"] = [(tc.get("function") or {}).get("name") for tc in res.tool_calls]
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
# - U12 加固（Judge P6.4-U9 N1/N2/N3/N4/N6）：
#   · 预检与占额在同一把锁里（进程内锁 + 账本目录下 .budget.lock 的 fcntl.flock）：预检通过先写一条 reserve 行占住最坏额度，
#     调用结束写结算行（或 release 行），两个并发调用在预算边界上最多放行一个；
#   · 账本里任何一行无法解析，或费用 / token 数是 NaN、无穷、负数、非数字，一律拒绝调用（fail-closed）；
#   · GLM 资源包必须登记到期日（expires_on），未登记（null）或已过期都拒绝；
#   · Claude 缓存写入按写入价（5 分钟 / 1 小时两档）计；预检里输入按各类输入单价中最高的一档估算。
# - 始终校验证书；证书校验失败（例如校园网解密 HTTPS）抛 TLSInterceptionError，不重试。
import contextlib as _contextlib
import math as _math
import uuid as _uuid

CLAUDE_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
GLM_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
PROVIDER_URLS = {"claude": CLAUDE_URL, "glm": GLM_URL}
BUDGET_LOCK_NAME = ".budget.lock"                # 账本目录下的文件锁（只用来 flock，内容为空）
RESERVATIONS_NAME = "reservations.jsonl"         # 账本目录下的占额 / 释放记录（与按日的调用账本一起读）
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_BUDGET_TLOCKS: dict[str, threading.Lock] = {}
_BUDGET_TLOCKS_GUARD = threading.Lock()


class ProviderNotSentError(RuntimeError):
    """请求确定没有发出（读不到密钥、没有 key_fn、TCP / TLS 连接没建立）：占额可以释放。"""


def _utc_date(rec: dict) -> str:
    return str(rec.get("utc", ""))[:10]


def _finite_nonneg(v: Any, where: str) -> float:
    """账本里的费用 / token 数必须是有限、非负的数；bool、字符串、None、NaN、无穷、负数一律视为账本损坏。"""
    ok = isinstance(v, (int, float)) and not isinstance(v, bool)
    if ok:
        try:
            ok = _math.isfinite(v) and v >= 0
        except OverflowError:
            ok = False
    if not ok:
        raise BudgetExceededError(f"账本{where}的值 {v!r} 不是有限的非负数，拒绝调用（硬预算遇到损坏的账本一律拒绝，需人工核对）")
    return float(v)


def _valid_cap(v: Any, where: str) -> None:
    """配置里的预算上限，规则和账本数值相同。NaN 的比较永远为假，不拦住就等于没有上限（Judge P6.5-U19 N1）。"""
    try:
        _finite_nonneg(v, where)
    except BudgetExceededError:
        raise BudgetExceededError(f"llm_budget.yaml 的 {where} = {v!r} 不是有限的非负数，拒绝调用（需人工核对）") from None


def _valid_date(s: str) -> bool:
    if not _DATE_RE.fullmatch(s):
        return False
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return False
    return True


@_contextlib.contextmanager
def _budget_lock(ledger_dir: Path):
    """同一账本目录的预检 + 占额 / 记账串行化：进程内锁（同进程多线程）+ fcntl.flock（多进程）。"""
    try:
        import fcntl
    except ImportError:
        raise BudgetExceededError("当前平台没有 fcntl 文件锁，外部提供方的硬预算无法串行化，拒绝调用") from None
    ledger_dir.mkdir(parents=True, exist_ok=True)
    key = str(ledger_dir.resolve())
    with _BUDGET_TLOCKS_GUARD:
        tl = _BUDGET_TLOCKS.setdefault(key, threading.Lock())
    with tl:
        fd = os.open(ledger_dir / BUDGET_LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


class ProviderBudget:
    """外部提供方的硬预算。cfg = configs/v2/llm_budget.yaml；账本目录里所有 *.jsonl 都读。

    记账（U12）：
    - 调用行（ExternalLLM 写；status 200 且未命中缓存）按实际 cost_usd（Claude）/ tokens（GLM）计；
    - reserve 行（reserve() 在锁内写进 reservations.jsonl）按最坏估算计，直到出现同一 reservation 的调用行（结算）或
      release 行（服务端明确报错、请求确定没有发出）为止；进程崩溃、网络中断等结果不明的情况，reserve 行一直按最坏计
      （偏安全；人工核对账单后可追加 release 行）；
    - 任何一行无法解析，或费用 / token 数是 NaN、无穷、负数、非数字，provider / kind 不认识，Claude 行的 utc 日期无法解析，
      一律拒绝调用。

    预算桶（U19 G0）：bucket = "claude"（默认，U16 的 80 美元桶：cfg 顶层的 ledger_dir 与 cfg["claude"] 的上限 / 窗口，口径不变）
    或 yaml 里登记的其他 Claude 桶（例如 claude_agent_eval：自己的 cap_usd / window / ledger_dir，价格表共用 cfg["claude"]）。
    非默认桶只能用于 Claude，并且每次预检同时检查 cfg["claude_global"] 列出的所有 Claude 桶合计不超过 cap_usd。"""

    DEFAULT_BUCKET = "claude"

    def __init__(self, cfg: dict, ledger_dir: Path | None = None, today: Any = None, today_bj: Any = None,
                 bucket: str = DEFAULT_BUCKET):
        self.cfg = cfg
        self.bucket = bucket
        if bucket == self.DEFAULT_BUCKET:
            self.ledger_dir = Path(ledger_dir or cfg["ledger_dir"])
        else:
            b = cfg.get(bucket)
            if not isinstance(b, dict) or not all(k in b for k in ("cap_usd", "window", "ledger_dir")):
                raise BudgetExceededError(f"预算桶 {bucket} 没有在 llm_budget.yaml 里登记（要有 cap_usd、window、ledger_dir），拒绝调用")
            self.ledger_dir = Path(ledger_dir or b["ledger_dir"])
            if self.ledger_dir.resolve() == Path(cfg["ledger_dir"]).resolve():
                raise BudgetExceededError(f"预算桶 {bucket} 的账本目录不能与默认桶相同（会重复计费），拒绝调用")
        for where, sec in ((f"{bucket}.cap_usd", cfg.get(bucket)), ("claude_global.cap_usd", cfg.get("claude_global"))):
            if isinstance(sec, dict) and "cap_usd" in sec:
                _valid_cap(sec["cap_usd"], where)
        self.today = today or (lambda: datetime.now(UTC).strftime("%Y-%m-%d"))
        # GLM 资源包到期日按北京时间日期比较（智谱后台显示北京时间）；测试只注入 today 时两者取同一个
        self.today_bj = today_bj or today or (lambda: datetime.now(BJ).strftime("%Y-%m-%d"))

    def claude_bucket(self) -> dict:
        """本桶的上限与窗口（cap_usd、window）。"""
        return self.cfg["claude"] if self.bucket == self.DEFAULT_BUCKET else self.cfg[self.bucket]

    def global_other_spent(self) -> tuple[float, float]:
        """(其他 Claude 桶在各自窗口内的已用合计, 全局上限)。只给非默认桶用；读别的桶时拿它的锁（不会读到半行）。"""
        g = self.cfg.get("claude_global")
        if not isinstance(g, dict) or "cap_usd" not in g or self.bucket not in (g.get("buckets") or []):
            raise BudgetExceededError(f"预算桶 {self.bucket} 不在 claude_global.buckets 里（全局合计 ≤ 上限无法检查），拒绝调用")
        other = 0.0
        for name in g["buckets"]:
            if name == self.bucket:
                continue
            ob = ProviderBudget(self.cfg, today=self.today, bucket=name)
            with _budget_lock(ob.ledger_dir):
                other += ob.claude_spent()
        return other, float(g["cap_usd"])

    # ---------------------------------------------------------------- 读账本（fail-closed）
    def _all_rows(self) -> list[dict]:
        out: list[dict] = []
        if not self.ledger_dir.exists():
            return out
        for p in sorted(self.ledger_dir.glob("*.jsonl")):
            try:
                text = p.read_text(encoding="utf-8")
            except (OSError, ValueError):
                raise BudgetExceededError(f"账本 {p.name} 读不出来，拒绝调用（硬预算遇到损坏的账本一律拒绝，需人工核对）") from None
            for n, line in enumerate(text.splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    r = None
                if not isinstance(r, dict):
                    raise BudgetExceededError(f"账本 {p.name} 第 {n} 行无法解析，拒绝调用（硬预算遇到损坏的账本一律拒绝，需人工核对）")
                where = f" {p.name} 第 {n} 行"
                prov, kind = r.get("provider"), r.get("kind", "call")
                if prov not in PROVIDER_URLS:
                    raise BudgetExceededError(f"账本{where}的 provider {prov!r} 不认识，拒绝调用")
                if kind not in ("call", "reserve", "release"):
                    raise BudgetExceededError(f"账本{where}的 kind {r.get('kind')!r} 不认识，拒绝调用")
                if not _valid_date(_utc_date(r)):
                    raise BudgetExceededError(f"账本{where}的 utc 日期 {r.get('utc')!r} 无法解析，拒绝调用")
                for k in ("cost_usd", "tokens", "worst_usd", "worst_tokens"):
                    if k in r:
                        _finite_nonneg(r[k], f"{where} {k} ")
                # 结构检查（U12 Judge N2）：任何一行缺必需字段都全部拒绝，不论属于哪个提供方
                need = {"reserve": ("reservation", "worst_usd" if prov == "claude" else "worst_tokens"),
                        "release": ("reservation",),
                        "call": ("cost_usd" if prov == "claude" else "tokens",)}[kind]
                for k in need:
                    if k == "reservation":
                        if not isinstance(r.get(k), str) or not r[k]:
                            raise BudgetExceededError(f"账本{where}的 {kind} 行缺 reservation 编号，拒绝调用")
                    elif k not in r:
                        raise BudgetExceededError(f"账本{where}的 {prov} {kind} 行缺 {k}，拒绝调用")
                out.append(r)
        return out

    def _entries(self, provider: str) -> tuple[list[dict], list[dict]]:
        """(计费的调用行, 还没结算的 reserve 行)。"""
        rows = [r for r in self._all_rows() if r.get("provider") == provider]
        settled: set = set()
        calls, reserves = [], []
        for r in rows:
            kind = r.get("kind", "call")
            if kind == "reserve":
                reserves.append(r)                       # 编号与最坏额度已在 _all_rows 检查
            elif kind == "release":
                settled.add(r.get("reservation"))
            else:
                if r.get("reservation"):
                    settled.add(r["reservation"])
                if r.get("status") == 200 and not r.get("cached"):
                    calls.append(r)
        return calls, [r for r in reserves if r["reservation"] not in settled]

    def rows(self, provider: str) -> list[dict]:
        """计费的调用行（缓存命中、失败请求不计）。"""
        return self._entries(provider)[0]

    # ---------------------------------------------------------------- 价格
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
        """美元：按 usage 的各类 token 与官方价格（美元 / 百万 tokens）。缓存写入按写入价计，不按普通输入价：
        usage.cache_creation 里有 1 小时档（ephemeral_1h_input_tokens）时这部分按 cache_write_1h，其余按 cache_write_5m。"""
        i = int(usage.get("input_tokens", 0) or 0)
        cw = int(usage.get("cache_creation_input_tokens", 0) or 0)
        cr = int(usage.get("cache_read_input_tokens", 0) or 0)
        o = int(usage.get("output_tokens", 0) or 0)
        cc = usage.get("cache_creation")
        h1 = int((cc.get("ephemeral_1h_input_tokens", 0) or 0) if isinstance(cc, dict) else 0)
        w5 = max(cw - h1, 0)
        p = self.claude_price(model, i + w5 + h1 + cr)
        if h1 and "cache_write_1h" not in p:
            raise BudgetExceededError(f"Claude 模型 {model} 的 1 小时缓存写入价没有登记，拒绝计价（不猜价格）")
        return (i * p["input"] + w5 * p["cache_write_5m"] + h1 * p.get("cache_write_1h", 0.0) + cr * p["cache_read"]
                + o * p["output"]) / 1e6

    def claude_worst(self, model: str, in_tokens_upper: int, max_tokens: int) -> float:
        """预检的最坏费用：输入按普通输入 / 缓存写入（两档）/ 缓存读取单价中最高的一档，输出按 max_tokens。"""
        p = self.claude_price(model, in_tokens_upper)
        in_price = max(float(p[k]) for k in ("input", "cache_write_5m", "cache_write_1h", "cache_read") if k in p)
        return (int(in_tokens_upper) * in_price + int(max_tokens) * float(p["output"])) / 1e6

    # ---------------------------------------------------------------- 已用
    def claude_spent(self) -> float:
        w = self.claude_bucket()["window"]
        start, end = str(w["start"]), str(w["end"])
        calls, reserves = self._entries("claude")
        total = 0.0
        for r, k in [(r, "cost_usd") for r in calls] + [(r, "worst_usd") for r in reserves]:
            d = _utc_date(r)
            if not _valid_date(d):
                raise BudgetExceededError(f"账本里 Claude 行的 utc 日期 {r.get('utc')!r} 无法解析，拒绝调用")
            if start <= d <= end:
                total += _finite_nonneg(r.get(k), f"里 Claude 行 {k} ")
        return total

    def glm_used(self, model: str) -> int:
        calls, reserves = self._entries("glm")
        n = sum(_finite_nonneg(r.get("tokens"), "里 GLM 行 tokens ") for r in calls if r.get("model") == model)
        n += sum(_finite_nonneg(r.get("worst_tokens"), "里 GLM 行 worst_tokens ") for r in reserves if r.get("model") == model)
        return int(_math.ceil(n))

    # ---------------------------------------------------------------- 预检
    def glm_pack(self, model: str) -> dict:
        packs = self.cfg["glm"]["packs"]
        if model not in packs:
            raise BudgetExceededError(f"GLM 模型 {model} 没有登记免费资源包，拒绝调用（只用免费资源包）")
        pack = packs[model]
        if not isinstance(pack, dict) or "tokens" not in pack or "expires_on" not in pack:
            raise BudgetExceededError(f"GLM {model} 资源包登记格式不对（要有 tokens 与 expires_on），拒绝调用")
        if pack["expires_on"] is None:
            raise BudgetExceededError(f"GLM {model} 资源包的到期日未登记（expires_on: null），拒绝调用。"
                                      "请在智谱后台确认资源包到期日并登记到 configs/v2/llm_budget.yaml")
        exp = str(pack["expires_on"])
        if not _valid_date(exp):
            raise BudgetExceededError(f"GLM {model} 资源包到期日 {exp!r} 无法解析（要 YYYY-MM-DD），拒绝调用")
        tokens = pack["tokens"]
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens <= 0:
            raise BudgetExceededError(f"GLM {model} 资源包 tokens {tokens!r} 不是正整数，拒绝调用")
        return {"tokens": tokens, "expires_on": exp}

    def check(self, provider: str, model: str, in_tokens_upper: int, max_tokens: int) -> dict:
        """调用之前：最坏情况下会不会超限。超了抛 BudgetExceededError（请求不发出）；否则返回估算（写进账本）。
        只读不写；真实调用走 reserve()（在锁里预检并占额）。"""
        if provider == "claude":
            c = self.claude_bucket()
            day = self.today()
            if not (str(c["window"]["start"]) <= day <= str(c["window"]["end"])):
                raise BudgetExceededError(f"Claude 预算窗口 {c['window']['start']}～{c['window']['end']} 之外（今天 {day}），"
                                          "拒绝调用；需要人工续期")
            worst = self.claude_worst(model, in_tokens_upper, max_tokens)
            spent = self.claude_spent()
            if spent + worst > float(c["cap_usd"]):
                raise BudgetExceededError(f"Claude 已用 {spent:.4f} 美元 + 本次最坏 {worst:.4f} 美元 > 上限 {c['cap_usd']} 美元，拒绝调用")
            est = {"worst_usd": worst, "spent_usd_before": round(spent, 6), "cap_usd": float(c["cap_usd"])}
            if self.bucket != self.DEFAULT_BUCKET:          # 非默认桶：所有 Claude 桶合计也不能超（U19 G0）
                other, gcap = self.global_other_spent()
                if spent + other + worst > gcap:
                    raise BudgetExceededError(f"所有 Claude 桶合计已用 {spent + other:.4f} 美元 + 本次最坏 {worst:.4f} 美元 > "
                                              f"全局上限 {gcap} 美元，拒绝调用")
                est.update({"bucket": self.bucket, "global_spent_usd_before": round(spent + other, 6), "global_cap_usd": gcap})
            return est
        if provider == "glm":
            if self.bucket != self.DEFAULT_BUCKET:
                raise BudgetExceededError(f"预算桶 {self.bucket} 只用于 Claude，GLM 调用拒绝")
            pack = self.glm_pack(model)
            day = self.today_bj()
            if day > pack["expires_on"]:
                raise BudgetExceededError(f"GLM {model} 资源包已于 {pack['expires_on']} 到期（今天 {day}，北京时间），拒绝调用")
            used = self.glm_used(model)
            worst = int(in_tokens_upper) + int(max_tokens)
            if used + worst > pack["tokens"]:
                raise BudgetExceededError(f"GLM {model} 已用 {used} tokens + 本次最坏 {worst} > 资源包 {pack['tokens']}，拒绝调用")
            return {"worst_tokens": worst, "used_tokens_before": used, "pack_tokens": pack["tokens"],
                    "pack_expires_on": pack["expires_on"]}
        raise BudgetExceededError(f"未知提供方 {provider}")

    # ---------------------------------------------------------------- 占额 / 记账（都在锁里）
    def owns(self, ledger: Path | None) -> bool:
        """这个账本文件会不会被本预算读到（账本目录下的 *.jsonl）。"""
        if ledger is None:
            return False
        lf = Path(ledger)
        return lf.suffix == ".jsonl" and lf.name != RESERVATIONS_NAME and lf.parent.resolve() == self.ledger_dir.resolve()

    def static_check(self, provider: str, model: str, in_tokens_upper: int, max_tokens: int) -> None:
        """不依赖账本的检查（U12 Judge N5：在锁外先做，被拒时不在数据目录里建锁文件）：
        Claude 的窗口与价格表，GLM 的资源包登记与到期日。check() 在锁里会再做一遍。"""
        if provider == "claude":
            c = self.claude_bucket()
            day = self.today()
            if not (str(c["window"]["start"]) <= day <= str(c["window"]["end"])):
                raise BudgetExceededError(f"Claude 预算窗口 {c['window']['start']}～{c['window']['end']} 之外（今天 {day}），"
                                          "拒绝调用；需要人工续期")
            self.claude_worst(model, in_tokens_upper, max_tokens)
        elif provider == "glm":
            if self.bucket != self.DEFAULT_BUCKET:
                raise BudgetExceededError(f"预算桶 {self.bucket} 只用于 Claude，GLM 调用拒绝")
            pack = self.glm_pack(model)
            day = self.today_bj()
            if day > pack["expires_on"]:
                raise BudgetExceededError(f"GLM {model} 资源包已于 {pack['expires_on']} 到期（今天 {day}，北京时间），拒绝调用")
        else:
            raise BudgetExceededError(f"未知提供方 {provider}")

    def reserve(self, provider: str, model: str, in_tokens_upper: int, max_tokens: int, ledger: Path | None) -> dict:
        """在锁里：读账本 → 预检 → 写 reserve 行占住最坏额度。返回的估算里带 reservation 编号（调用行用它结算）。"""
        self.static_check(provider, model, in_tokens_upper, max_tokens)
        if not self.owns(ledger):
            raise BudgetExceededError(f"调用账本必须是预算账本目录 {self.ledger_dir} 下的 *.jsonl（否则这次花费不会被计入），拒绝调用")
        with _budget_lock(self.ledger_dir):
            est = self.check(provider, model, in_tokens_upper, max_tokens)
            rid = _uuid.uuid4().hex
            rec = {"utc": datetime.now(UTC).isoformat(timespec="seconds"), "provider": provider, "kind": "reserve",
                   "model": model, "reservation": rid}
            rec.update({"worst_usd": est["worst_usd"]} if provider == "claude" else {"worst_tokens": est["worst_tokens"]})
            self._write(self.ledger_dir / RESERVATIONS_NAME, rec)
        return {**est, "reservation": rid}

    def release(self, provider: str, model: str, rid: str, reason: str) -> None:
        """请求确定没有计费（服务端明确报错、请求没有发出）：释放占额。"""
        rec = {"utc": datetime.now(UTC).isoformat(timespec="seconds"), "provider": provider, "kind": "release",
               "model": model, "reservation": rid, "reason": reason}
        with _budget_lock(self.ledger_dir):
            self._write(self.ledger_dir / RESERVATIONS_NAME, rec)

    def append(self, ledger: Path, rec: dict) -> None:
        """调用行（结算行）在锁里追加，读账本的一方不会读到半行。"""
        if not self.owns(ledger):
            raise BudgetExceededError(f"调用账本必须是预算账本目录 {self.ledger_dir} 下的 *.jsonl")
        with _budget_lock(self.ledger_dir):
            self._write(Path(ledger), rec)

    @staticmethod
    def _write(path: Path, rec: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(canonical(rec) + "\n")
            f.flush()
            os.fsync(f.fileno())


# ---------------------------------------------------------------------------- 工具循环的消息转换（U16）
CLAUDE_BLOCKS_KEY = "x_claude_content"          # Claude 带工具调用的 assistant 回合：服务端原样的内容块（含 thinking 签名）
_GLM_MSG_KEYS = ("role", "content", "tool_calls", "tool_call_id", "name")
_CLAUDE_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls"}


def _usage_dict(data: Any) -> dict:
    """返回体里的 usage；不是对象（缺失、null、字符串……）就当作空的（随后按最坏值结算）。"""
    u = data.get("usage") if isinstance(data, dict) else None
    return u if isinstance(u, dict) else {}


def _usage_complete(provider: str, usage: Any) -> bool:
    """服务端返回的用量是否完整（计费字段都在、都是非负整数）。"""
    def ok(v: Any) -> bool:
        return isinstance(v, int) and not isinstance(v, bool) and v >= 0
    if not isinstance(usage, dict):
        return False
    if provider == "claude":
        return ok(usage.get("input_tokens")) and ok(usage.get("output_tokens"))
    return ok(usage.get("total_tokens")) or (ok(usage.get("prompt_tokens")) and ok(usage.get("completion_tokens")))


def _glm_messages(messages: list[dict]) -> list[dict]:
    """OpenAI 兼容：只保留标准字段（去掉 reasoning_content 与本模块的私有字段）。纯文本消息原样不变。"""
    out = []
    for m in messages:
        mm = {k: m[k] for k in _GLM_MSG_KEYS if k in m}
        if "tool_calls" in mm and mm["tool_calls"]:
            mm["tool_calls"] = [{k: v for k, v in tc.items() if k != CLAUDE_BLOCKS_KEY} for tc in mm["tool_calls"]]
        out.append(mm)
    return out


def _tool_input(tc: dict) -> dict:
    raw = (tc.get("function") or {}).get("arguments") or "{}"
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        v = {}
    return v if isinstance(v, dict) else {}


def _claude_messages(messages: list[dict]) -> list[dict]:
    """OpenAI 形式的多轮消息 → Messages API。system 由调用方单独取出，这里跳过。"""
    out: list[dict] = []

    def push(role: str, blocks: list[dict]) -> None:
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in messages:
        role, content = m.get("role"), m.get("content")
        if role == "system":
            continue
        if role == "user":
            if not isinstance(content, str):
                raise NotImplementedError("Claude 提供方只接受文字形式的 user 消息")
            push("user", [{"type": "text", "text": content}] if content else [])
        elif role == "assistant":
            tcs = m.get("tool_calls") or []
            raw = tcs[0].get(CLAUDE_BLOCKS_KEY) if tcs and isinstance(tcs[0], dict) else None
            if raw:
                blocks = [dict(b) for b in raw]
            else:
                blocks = [{"type": "text", "text": content}] if isinstance(content, str) and content else []
                blocks += [{"type": "tool_use", "id": tc.get("id"), "name": (tc.get("function") or {}).get("name"),
                            "input": _tool_input(tc)} for tc in tcs]
            push("assistant", blocks)
        elif role == "tool":
            body = content if isinstance(content, str) else canonical(content)
            push("user", [{"type": "tool_result", "tool_use_id": m.get("tool_call_id", ""), "content": body}])
        else:
            raise NotImplementedError(f"Claude 提供方不认识的消息角色 {role!r}")
    for m in out:                                   # tool_result 必须排在同一条 user 消息的文字之前
        if m["role"] == "user":
            m["content"].sort(key=lambda b: b.get("type") != "tool_result")
        if len(m["content"]) == 1 and m["content"][0].get("type") == "text":
            m["content"] = m["content"][0]["text"]      # 纯文字、没有合并：字符串内容（与 U9 相同）
    return out


@dataclass
class ExternalLLM(LLM):
    """GLM（OpenAI 兼容接口）与 Claude（Messages API）。接口与 LLM.chat 相同，返回 LLMResult。
    费用不按人民币记（cost_rmb = 0）：Claude 记 cost_usd，GLM 记 tokens（免费资源包），都在账本里。
    工具循环（U16）：上层（harness.loop）始终用 OpenAI 形式的消息（assistant.tool_calls + role=tool / tool_call_id）。
    - GLM：OpenAI 兼容，原样发送，只去掉非标准字段（reasoning_content、本类的私有字段）；
    - Claude：转换成 Messages API 的 tool_use / tool_result 内容块。连续同角色的消息合并成一条（多个 tool_result
      放在同一条 user 消息里、排在文字之前）；纯文字且没有合并的消息仍是字符串内容（与 U9 的请求体相同）。
      Claude 的 assistant 回合在带工具调用时原样带回服务端返回的内容块（含 thinking 块与签名，存在第一个 tool_call 的
      CLAUDE_BLOCKS_KEY 里），否则按 text + tool_use 重建；内容为空的 assistant 消息不发送（Messages API 不接受空内容）。
    - Claude 的 stop_reason 换成上层认得的 finish_reason：end_turn / stop_sequence → stop，max_tokens → length，tool_use → tool_calls。
    transport 只用于离线测试替身（不查预算、不读密钥），不能用来接代理或真实网络。"""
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
    def _effort(self, thinking: str | None) -> EffortResult:
        """显式的 effort 字段优先（U16 的 RC 用它），否则用角色的 thinking；按 EFFORT_TABLE 映射（U19 G3）。"""
        requested = self.effort if self.effort is not None else (thinking or None)
        return resolve_effort(self.provider, self.model, requested, self.effort_policy)

    def _body(self, messages, tools, json_mode, max_tokens, eff: EffortResult | None = None) -> dict:
        eff = eff if eff is not None else self._effort(None)
        if self.provider == "glm":
            body: dict = {"model": self.model, "messages": _glm_messages(messages), "max_tokens": max_tokens, "stream": False}
            if tools:
                body["tools"] = tools
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            return body
        system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
        if json_mode:
            system = (system + "\n\n" if system else "") + "只输出一个 JSON 对象，不要输出其他文字。"
        body = {"model": self.model, "max_tokens": max_tokens, "messages": _claude_messages(messages)}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [{"name": t["function"]["name"], "description": t["function"].get("description", ""),
                              "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}}} for t in tools]
        body.update(eff.body)                       # output_config.effort（或服务端默认：不带字段），与原来同一位置
        return body

    # ---------------------------------------------------------------- 发送
    def _post(self, body: dict) -> tuple[int, dict]:
        url = PROVIDER_URLS[self.provider]
        if self.transport is not None:
            return self.transport(url, {}, body)
        if self.key_fn is None:
            raise ProviderNotSentError(f"{self.provider} 没有配置 key_fn，拒绝发送")
        import httpx
        try:
            key = self.key_fn()
        except Exception as e:  # noqa: BLE001  读不到密钥：请求没有发出（信息里只有变量名，见 llm_keys）
            raise ProviderNotSentError(f"{self.provider} 读不到密钥（{type(e).__name__}），请求没有发出") from e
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
            raise ProviderNotSentError(f"{self.provider} 连接失败：{type(e).__name__}") from None
        except httpx.ConnectTimeout as e:           # TCP 连接没建立就超时：请求没有发出（U12 Judge N4）
            raise ProviderNotSentError(f"{self.provider} 连接超时：{type(e).__name__}") from None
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

    def _release(self, rid: str | None, reason: str) -> None:
        if rid is None or self.guard is None:
            return
        try:
            self.guard.release(self.provider, self.model, rid, reason)
        except Exception:  # noqa: BLE001  释放失败：占额继续按最坏计（偏安全），不掩盖原来的异常
            pass

    # ---------------------------------------------------------------- 调用
    def chat(self, messages: list[dict], *, tools: list[dict] | None = None, json_mode: bool = False,
             thinking: str | None = None, max_tokens: int = 4096, meta: dict | None = None,
             schema: dict | None = None) -> LLMResult:
        """档位（U19 G3）：显式 effort 字段优先，否则用 thinking，按 EFFORT_TABLE 映射。Claude Sonnet / Haiku 5.5 发
        output_config.effort（none 关不掉思考：降级为服务端默认）；GLM-5.3-Flash / FlashX 只有"开"，任何档位都降级为开。
        降级写 warning 日志，账本每行记 effort = {requested, applied, degraded, reason}；effort_policy = strict 时直接报错。"""
        assert_public(messages)
        try:
            eff = self._effort(thinking)
        except UnsupportedEffort:                   # 没有请求体，也就没有缓存可查：价格表 / 窗口 / 资源包的拒绝仍先于档位检查
            if self.transport is None and self.guard is not None and hasattr(self.guard, "static_check"):
                self.guard.static_check(self.provider, self.model, 0, max_tokens)
            raise
        body = self._body(messages, tools, json_mode or schema is not None, max_tokens, eff)
        rh = _sha(canonical({"provider": self.provider, "body": body}))
        cpath = self.cache_dir / f"{rh}.json" if self.cache_dir else None
        if cpath is not None and cpath.exists():
            res = LLMResult(**json.loads(cpath.read_text(encoding="utf-8")))
            res.cached = True
            self._log_ext(res, meta, 200, 0.0, 0, None, eff)     # 命中不发送、不计费，所以不查窗口 / 资源包（离线回放可用）
            return res
        est = None
        if self.transport is None:
            if self.guard is None:
                raise BudgetExceededError(f"{self.provider} 没有配置硬预算（ProviderBudget），拒绝调用")
            # 未命中：reserve 先做 static_check（窗口 / 价格表 / 资源包，不碰账本目录），再在锁里读账本、检查、占额；任何一步拒绝都 0 次发送
            est = self.guard.reserve(self.provider, self.model, len(canonical(body).encode("utf-8")), max_tokens, self.ledger)
        rid = (est or {}).get("reservation")
        t0, attempt = time.time(), 0
        while True:
            try:
                status, data = self._post(body)
            except (TLSInterceptionError, ProviderNotSentError):
                self._release(rid, "not_sent")      # 请求确定没有发出：释放占额
                raise
            # 其他异常（读超时、连接中途断开等）结果不明：占额不释放，继续按最坏计
            if status == 200:
                break
            attempt += 1
            if status in (429, 500, 502, 503, 504, 529) and attempt <= self.max_retries:
                time.sleep(min(60, 2 ** attempt * 2))
                continue
            self._release(rid, f"http_{status}")    # 服务端明确报错：不计费，释放占额
            msg = (data.get("error") or {}).get("message", "") if isinstance(data, dict) else ""
            raise provider_error(status, str(msg), f"{self.provider} request failed: HTTP {status} {str(msg)[:200]}")
        if self.provider == "claude":
            blocks = data.get("content") or []
            content = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            reasoning = "".join(b.get("thinking", "") for b in blocks if b.get("type") == "thinking")
            tool_calls = [{"id": b.get("id"), "type": "function",
                           "function": {"name": b.get("name"), "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}}
                          for b in blocks if b.get("type") == "tool_use"]
            if tool_calls:                          # 下一轮原样带回（Messages API 要求带工具调用的回合保留 thinking 块与签名）
                tool_calls[0][CLAUDE_BLOCKS_KEY] = blocks
            stop = data.get("stop_reason", "") or ""
            finish, usage = _CLAUDE_FINISH.get(stop, stop), _usage_dict(data)
            try:
                cost_usd = self.guard.claude_cost(self.model, usage) if self.guard is not None else float("nan")
            except BudgetExceededError:
                cost_usd = float("nan")             # 写进账本后，之后的调用会因 NaN 被拒绝（fail-closed）
            tokens = sum(int(usage.get(k, 0) or 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                                             "cache_read_input_tokens", "output_tokens"))
        else:
            ch = data["choices"][0]
            m = ch.get("message", {})
            content, reasoning = m.get("content") or "", m.get("reasoning_content") or ""
            tool_calls, finish, usage = m.get("tool_calls") or [], ch.get("finish_reason", ""), _usage_dict(data)
            cost_usd = 0.0
            tokens = int(usage.get("total_tokens") or (int(usage.get("prompt_tokens", 0)) + int(usage.get("completion_tokens", 0))))
        if est is not None and not _usage_complete(self.provider, usage):
            # U16 Judge N1：200 但没有完整的用量（或返回体不是 JSON）：按占额的最坏值结算，不按 0（否则是预算唯一会少记的地方）
            if self.provider == "claude":
                cost_usd = float(est["worst_usd"])
            else:
                tokens = int(est["worst_tokens"])
            meta = {**(meta or {}), "usage_missing": True}
        self.spent_usd += cost_usd if cost_usd == cost_usd else 0.0
        self.spent_tokens += tokens
        res = LLMResult(content=content, reasoning=reasoning, tool_calls=tool_calls, finish_reason=finish, model=self.model,
                        model_version=str(data.get("model", "")), usage=usage, cost_rmb=0.0,
                        latency_s=round(time.time() - t0, 3), request_hash=rh)
        if cpath is not None:
            _write_cache(cpath, res)
        self._log_ext(res, meta, status, cost_usd, tokens, est, eff)
        return res

    def _log_ext(self, res: LLMResult, meta: dict | None, status: int, cost_usd: float, tokens: int, est: dict | None,
                 eff: EffortResult | None = None) -> None:
        if self.ledger is None:
            return
        rec = {"utc": datetime.now(UTC).isoformat(timespec="seconds"), "provider": self.provider, "status": status,
               "model": res.model, "model_version": res.model_version, "request_hash": res.request_hash,
               "cached": res.cached, "usage": res.usage, "cost_usd": 0.0 if res.cached else cost_usd,
               "tokens": 0 if res.cached else tokens, "pre_check": est, "latency_s": res.latency_s,
               "finish_reason": res.finish_reason, "content_sha256": _sha(res.content), "meta": meta or {}}
        if eff is not None:                                  # U19 G4：每行记档位（含是否降级）
            rec["effort"] = eff.record()
        if res.tool_calls:                                   # U19 G4：这一轮模型要调用的工具名
            rec["tool_names"] = [(tc.get("function") or {}).get("name") for tc in res.tool_calls]
        if est is not None and est.get("reservation"):
            rec["reservation"] = est["reservation"]           # 结算：同一编号的 reserve 行不再按最坏计
        if self.guard is not None and hasattr(self.guard, "owns") and self.guard.owns(self.ledger):
            self.guard.append(self.ledger, rec)
            return
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger.open("a", encoding="utf-8") as f:
            f.write(canonical(rec) + "\n")
