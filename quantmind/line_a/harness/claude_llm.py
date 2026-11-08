"""quantmind.line_a.harness.claude_llm — 影子研究临时改用 Claude 时的调用层（U23，到 2026-11-30 为止）.

生产树没有 qmv2 的 ExternalLLM（harness/llm.py +813 行），这里按摸底的“不整体移植”路线只移植 Claude 这条路：
- 请求体：`_claude_messages`、`_body`、`output_config.effort`，与 qmv2 ExternalLLM 的 Claude 请求逐字段相同；
- 预算：`ClaudeBudget` 与 qmv2 `ProviderBudget(bucket="claude_agent_eval")` 读写同一个账本目录、同一把 flock，行格式相同，
  所以主控用 qmv2 现有工具能看到累计。`tests/test_line_a_claude_research.py` 用真实的 ProviderBudget 对读；
- 提示缓存：`add_cache_markers`，来自 U22 的 HCL 臂（system 和最后一条消息的最后一块各一个 5 分钟标记）。

比 qmv2 多的两件事：
1. **美元日上限**。在预算锁里判断：当天已结算 + 别的进程没结算的占额 + 本次占额 ≤ 上限才发送，所以 workers = 4 时也不会超。
   本进程的占额挡住时等它们结算，因为这部分结算后通常远小于占额；已结算加本次就超线时才停。
   占额用 `daily_worst`，不用 qmv2 的 `claude_worst`：后者把字节数当 token 数，请求体一过 100 KB 就落到第二档价格，
   A6 的一步约 0.20–0.30 美元，占日上限近一半，第 2 案就会停（数字见 docs/line_a/U23_claude_research.md）。
2. **发送前对整个请求体做隐私检查**（`assert_public_body`）：`assert_public` 只看消息的 content，这里连工具定义和 system 一起看。
3. **占额假设的结算核对**（Judge U23 B2）：字节 / 2 是实测估计，不是上界。结算时实际 token 超过字节 / 2，或费用超过占额，
   这次运行立即停止，写日志，账本和 status.json 记录实测比值。超线上界见 docs/line_a/U23_claude_research.md。

密钥只在发送那一刻经 Windows 系统环境变量读取（只读 CLAUDE_API_KEY，不读 ANTHROPIC_API_KEY），只留在内存，
不进账本、缓存、日志和异常信息。始终校验证书。预算出问题一律不发送（fail-closed）。
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from quantmind.line_a.harness.llm import (
    LLM,
    PRIVATE_PATTERNS,
    BudgetExceededError,
    LLMResult,
    PrivateContentError,
    TLSInterceptionError,
    _sha,
    assert_public,
    canonical,
)

BUCKET = "claude_agent_eval"
DEFAULT_BUCKET = "claude"                # U16 的桶：这里只读，用于全局合计，绝不写
TAG = "prod_research"
CLAUDE_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
CONNECT_TIMEOUT_S = 20.0
KEY_NAME = "CLAUDE_API_KEY"
POWERSHELL_WSL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
BUDGET_LOCK_NAME = ".budget.lock"
RESERVATIONS_NAME = "reservations.jsonl"
PROVIDERS = ("claude", "glm")            # 账本里合法的 provider（U16 的账本目录里有 GLM 行）
CC = {"type": "ephemeral"}               # 5 分钟 TTL
BLOCKS_KEY = "x_claude_content"          # 带工具调用的回合：原样带回服务端的内容块（含 thinking 签名）
FINISH = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length", "tool_use": "tool_calls"}
# 占额里的输入 token 估计 = 请求体字节数 / 2。不是上界：U22 的 382 次 Haiku 请求里字节 / token 最小 2.31、中位 2.34（只有 A1），
# A2–A6 没有实测。结算时核对，低于 2 就停
BYTES_PER_TOKEN_MIN = 2.0
# 整个请求体里不该出现的东西：formal_plan 工具和账户配置的字段名（U22 同一份清单）
# T-057 纸面账户的字段：用户决定可以发给 Anthropic，只在大脑路径放开（ClaudeLLM.allow_paper）。研究路径照旧拦
PAPER_FIELDS = ("aum_1e", "formal_plan", "next_rebalance", "orders_next_open", '"equity":', '"cash":')
# 个人持仓库和真实账户规模：任何路径都不放开
PERSONAL_MARKERS = ("holdings_latest", "/.local/share/quantmind/personal", "holdings_db", "personal_holdings", "real_aum")
PRIVATE_MARKERS = PAPER_FIELDS + PERSONAL_MARKERS
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TLOCKS: dict[str, threading.Lock] = {}
_TLOCKS_GUARD = threading.Lock()


class ProviderNotSentError(RuntimeError):
    """请求确定没有发出（读不到密钥、连接没建立）：占额可以释放。"""


class DailyCapExceeded(BudgetExceededError):
    """美元日上限到线：这次请求没有发出。"""


def assert_public_body(body: dict, *, allow_paper: bool = False) -> None:
    """整个请求体（system、工具定义、全部消息）过一遍；证据是字符串里的 JSON，引号被转义过，先还原。
    allow_paper 只放开 PAPER_FIELDS，只有大脑路径传。"""
    text = canonical(body).replace('\\"', '"')
    for pat in PRIVATE_PATTERNS:
        if re.search(pat, text, flags=re.IGNORECASE):
            raise PrivateContentError(f"request contains a private-content marker ({pat}); not sent")
    for m in PERSONAL_MARKERS if allow_paper else PRIVATE_MARKERS:
        if m in text:
            raise PrivateContentError(f"request contains a private field marker ({m}); not sent")


# ---------------------------------------------------------------------------- 密钥
_key_cache: dict[str, str] = {}
_key_lock = threading.Lock()


def read_claude_key() -> str:
    """只读 Windows 系统（Machine）级环境变量 CLAUDE_API_KEY；值只经子进程的标准输出回到本进程，只留在内存。"""
    with _key_lock:
        if KEY_NAME in _key_cache:
            return _key_cache[KEY_NAME]
        cmd = [POWERSHELL_WSL, "-NoProfile", "-NonInteractive", "-Command",
               f"[Environment]::GetEnvironmentVariable('{KEY_NAME}','Machine')"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise ProviderNotSentError(f"{KEY_NAME} 读不到，请求没有发出") from None
        v = (r.stdout or "").strip() if r.returncode == 0 else ""
        if not v:
            raise ProviderNotSentError(f"{KEY_NAME} 读不到，请求没有发出")
        _key_cache[KEY_NAME] = v
        return v


# ---------------------------------------------------------------------------- 账本（fail-closed，与 qmv2 ProviderBudget 同一口径）
def _utc_date(rec: dict) -> str:
    return str(rec.get("utc", ""))[:10]


def _finite_nonneg(v: Any, where: str) -> float:
    ok = isinstance(v, (int, float)) and not isinstance(v, bool)
    if ok:
        try:
            ok = math.isfinite(v) and v >= 0
        except OverflowError:
            ok = False
    if not ok:
        raise BudgetExceededError(f"账本{where}的值 {v!r} 不是有限的非负数，拒绝调用（需人工核对）")
    return float(v)


def _valid_date(s: str) -> bool:
    if not _DATE_RE.fullmatch(s):
        return False
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return False
    return True


@contextlib.contextmanager
def _budget_lock(ledger_dir: Path):
    """同一账本目录的预检、占额、记账串行化：进程内锁 + fcntl.flock。锁文件与 qmv2 相同，所以和 U22 等实验也互斥。"""
    try:
        import fcntl
    except ImportError:
        raise BudgetExceededError("当前平台没有 fcntl 文件锁，拒绝调用") from None
    ledger_dir.mkdir(parents=True, exist_ok=True)
    key = str(ledger_dir.resolve())
    with _TLOCKS_GUARD:
        tl = _TLOCKS.setdefault(key, threading.Lock())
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


def _read_rows(ledger_dir: Path) -> list[dict]:
    """目录里全部 *.jsonl。任何一行有问题都拒绝，检查项与 qmv2 ProviderBudget._all_rows 相同。"""
    out: list[dict] = []
    if not ledger_dir.exists():
        return out
    for p in sorted(ledger_dir.glob("*.jsonl")):
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, ValueError):
            raise BudgetExceededError(f"账本 {p.name} 读不出来，拒绝调用（需人工核对）") from None
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:
                r = None
            where = f" {p.name} 第 {n} 行"
            if not isinstance(r, dict):
                raise BudgetExceededError(f"账本{where}无法解析，拒绝调用（需人工核对）")
            prov, kind = r.get("provider"), r.get("kind", "call")
            if prov not in PROVIDERS:
                raise BudgetExceededError(f"账本{where}的 provider {prov!r} 不认识，拒绝调用")
            if kind not in ("call", "reserve", "release"):
                raise BudgetExceededError(f"账本{where}的 kind {kind!r} 不认识，拒绝调用")
            if not _valid_date(_utc_date(r)):
                raise BudgetExceededError(f"账本{where}的 utc 日期 {r.get('utc')!r} 无法解析，拒绝调用")
            for k in ("cost_usd", "tokens", "worst_usd", "worst_tokens", "daily_worst_usd"):
                if k in r:
                    _finite_nonneg(r[k], f"{where} {k} ")
            need = {"reserve": ("reservation", "worst_usd" if prov == "claude" else "worst_tokens"),
                    "release": ("reservation",), "call": ("cost_usd" if prov == "claude" else "tokens",)}[kind]
            for k in need:
                if k == "reservation":
                    if not isinstance(r.get(k), str) or not r[k]:
                        raise BudgetExceededError(f"账本{where}的 {kind} 行缺 reservation 编号，拒绝调用")
                elif k not in r:
                    raise BudgetExceededError(f"账本{where}的 {prov} {kind} 行缺 {k}，拒绝调用")
            out.append(r)
    return out


def _entries(ledger_dir: Path) -> tuple[list[dict], list[dict]]:
    """(计费的 Claude 调用行, 还没结算的 Claude reserve 行)。"""
    settled: set = set()
    calls, reserves = [], []
    for r in _read_rows(ledger_dir):
        if r.get("provider") != "claude":
            continue
        kind = r.get("kind", "call")
        if kind == "reserve":
            reserves.append(r)
        elif kind == "release":
            settled.add(r.get("reservation"))
        else:
            if r.get("reservation"):
                settled.add(r["reservation"])
            if r.get("status") == 200 and not r.get("cached"):
                calls.append(r)
    return calls, [r for r in reserves if r["reservation"] not in settled]


def _spent(ledger_dir: Path, window: dict) -> float:
    start, end = str(window["start"]), str(window["end"])
    calls, reserves = _entries(ledger_dir)
    total = 0.0
    for r, k in [(r, "cost_usd") for r in calls] + [(r, "worst_usd") for r in reserves]:
        if start <= _utc_date(r) <= end:
            total += _finite_nonneg(r.get(k), f"里 Claude 行 {k} ")
    return total


def _write(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(canonical(rec) + "\n")
        f.flush()
        os.fsync(f.fileno())


@dataclass
class RunGate:
    """一次运行共用的闸门。stop 之后所有线程都不再发送；deadline 之后也不再发送。"""
    as_of: str                               # YYYYMMDD
    cap_usd: float
    deadline: float                          # time.time() 口径：这之后不再发送
    read_until: float | None = None          # 在途请求最晚等到这时，保证总超时之前能写出 status.json
    stop_reason: str | None = None
    breach: str | None = None                # 占额假设被击穿：结算时发现
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def stop(self, why: str) -> None:
        with self._lock:
            if self.stop_reason is None:
                self.stop_reason = why[:200]


class ClaudeBudget:
    """只用 claude_agent_eval 桶。上限、窗口、账本目录都读 llm_budget.yaml，这里不存第二份。"""

    def __init__(self, cfg: dict, *, today: Callable[[], str] | None = None, poll_s: float = 1.0):
        b = cfg.get(BUCKET)
        if not isinstance(b, dict) or not all(k in b for k in ("cap_usd", "window", "ledger_dir")):
            raise BudgetExceededError(f"预算桶 {BUCKET} 没有登记，拒绝调用")
        self.cfg, self.bucket_cfg = cfg, b
        self.ledger_dir = Path(b["ledger_dir"])
        if self.ledger_dir.resolve() == Path(cfg["ledger_dir"]).resolve():
            raise BudgetExceededError(f"{BUCKET} 的账本目录不能与 U16 的 claude 桶相同，拒绝调用")
        _finite_nonneg(b["cap_usd"], f" {BUCKET}.cap_usd ")
        self.today = today or (lambda: datetime.now(UTC).strftime("%Y-%m-%d"))
        self.run_id = uuid.uuid4().hex
        self.poll_s = poll_s

    def ledger_path(self, model: str) -> Path:
        return self.ledger_dir / f"{TAG}_{model}.jsonl"

    def owns(self, ledger: Path) -> bool:
        return ledger.suffix == ".jsonl" and ledger.name != RESERVATIONS_NAME and ledger.parent.resolve() == self.ledger_dir.resolve()

    # ---------------------------------------------------------------- 价格
    def price(self, model: str, prompt_tokens: int) -> dict:
        m = self.cfg["claude"]["models"].get(model)
        if m is None:
            raise BudgetExceededError(f"Claude 模型 {model} 不在价格表里，拒绝调用（不猜价格）")
        if "tiers" in m:
            for t in m["tiers"]:
                if t.get("max_prompt_tokens") is None or prompt_tokens <= t["max_prompt_tokens"]:
                    return t
        return m

    def cost(self, model: str, usage: dict) -> float:
        i = int(usage.get("input_tokens", 0) or 0)
        cw = int(usage.get("cache_creation_input_tokens", 0) or 0)
        cr = int(usage.get("cache_read_input_tokens", 0) or 0)
        o = int(usage.get("output_tokens", 0) or 0)
        cc = usage.get("cache_creation")
        h1 = int((cc.get("ephemeral_1h_input_tokens", 0) or 0) if isinstance(cc, dict) else 0)
        w5 = max(cw - h1, 0)
        p = self.price(model, i + w5 + h1 + cr)
        return (i * p["input"] + w5 * p["cache_write_5m"] + h1 * p.get("cache_write_1h", 0.0) + cr * p["cache_read"]
                + o * p["output"]) / 1e6

    def worst(self, model: str, in_tokens_upper: int, max_tokens: int) -> float:
        """桶的硬上限用的最坏值，与 qmv2 claude_worst 相同（字节数当 token 数，取最高的输入单价）。"""
        p = self.price(model, in_tokens_upper)
        in_price = max(float(p[k]) for k in ("input", "cache_write_5m", "cache_write_1h", "cache_read") if k in p)
        return (int(in_tokens_upper) * in_price + int(max_tokens) * float(p["output"])) / 1e6

    def daily_worst(self, model: str, body_bytes: int, max_tokens: int) -> float:
        """日上限用的占额。输入按 5 分钟缓存写入价（本路径实际会用到的最高价），输出按 max_tokens。"""
        tok = math.ceil(body_bytes / BYTES_PER_TOKEN_MIN)
        p = self.price(model, tok)
        return (tok * float(p["cache_write_5m"]) + int(max_tokens) * float(p["output"])) / 1e6

    # ---------------------------------------------------------------- 检查
    def window_check(self, model: str | None = None) -> None:
        w, day = self.bucket_cfg["window"], self.today()
        if not (str(w["start"]) <= day <= str(w["end"])):
            raise BudgetExceededError(f"{BUCKET} 窗口 {w['start']}～{w['end']} 之外（今天 {day}），拒绝调用；需要人工续期")
        if model is not None:
            self.price(model, 0)

    def _other_spent(self) -> tuple[float, float]:
        g = self.cfg.get("claude_global")
        if not isinstance(g, dict) or "cap_usd" not in g or BUCKET not in (g.get("buckets") or []):
            raise BudgetExceededError(f"{BUCKET} 不在 claude_global.buckets 里（全局合计无法检查），拒绝调用")
        _finite_nonneg(g["cap_usd"], " claude_global.cap_usd ")
        other = 0.0
        for name in g["buckets"]:
            if name == BUCKET:
                continue
            if name == DEFAULT_BUCKET:
                d, w = Path(self.cfg["ledger_dir"]), self.cfg["claude"]["window"]
            else:
                d, w = Path(self.cfg[name]["ledger_dir"]), self.cfg[name]["window"]
            with _budget_lock(d):
                other += _spent(d, w)
        return other, float(g["cap_usd"])

    def check(self, model: str, in_tokens_upper: int, max_tokens: int) -> dict:
        self.window_check(model)
        worst = self.worst(model, in_tokens_upper, max_tokens)
        spent, cap = _spent(self.ledger_dir, self.bucket_cfg["window"]), float(self.bucket_cfg["cap_usd"])
        if spent + worst > cap:
            raise BudgetExceededError(f"{BUCKET} 已用 {spent:.4f} 美元 + 本次最坏 {worst:.4f} 美元 > 上限 {cap} 美元，拒绝调用")
        other, gcap = self._other_spent()
        if spent + other + worst > gcap:
            raise BudgetExceededError(f"所有 Claude 桶合计已用 {spent + other:.4f} 美元 + 本次最坏 {worst:.4f} 美元 > 全局上限 {gcap} 美元，拒绝调用")
        return {"worst_usd": worst, "spent_usd_before": round(spent, 6), "cap_usd": cap, "bucket": BUCKET,
                "global_spent_usd_before": round(spent + other, 6), "global_cap_usd": gcap}

    # ---------------------------------------------------------------- 日上限
    def daily_state(self, as_of: str) -> tuple[float, float, float]:
        """(已结算, 别的进程没结算的占额, 本进程没结算的占额)。算进当天的行：as_of 相同，或 UTC 日期是今天。
        两个条件取并集：补跑时一天跑多个 as_of 不会各有一份上限，跨 UTC 午夜的一次运行也不会多一份。"""
        calls, reserves = _entries(self.ledger_dir)
        day = self.today()

        def mine(r: dict) -> bool:
            return r.get("tag") == TAG and (r.get("as_of") == as_of or _utc_date(r) == day)
        settled = sum(_finite_nonneg(r.get("cost_usd"), " cost_usd ") for r in calls if mine(r))
        foreign = own = 0.0
        for r in reserves:
            if mine(r):
                w = _finite_nonneg(r.get("daily_worst_usd", r.get("worst_usd")), " daily_worst_usd ")
                if r.get("run_id") == self.run_id:
                    own += w
                else:
                    foreign += w             # 崩溃留下的占额：结果不明，按花掉算
        return settled, foreign, own

    def daily_spent(self, as_of: str) -> float:
        with _budget_lock(self.ledger_dir):
            settled, foreign, own = self.daily_state(as_of)
        return settled + foreign + own

    def reserve(self, model: str, body_bytes: int, max_tokens: int, ledger: Path, gate: RunGate) -> dict:
        """锁里：桶的硬上限 → 日上限 → 写 reserve 行。本进程其他请求的占额挡住时放开锁等它们结算。"""
        self.window_check(model)
        if not self.owns(ledger):
            raise BudgetExceededError(f"调用账本必须在 {self.ledger_dir} 下（否则花费不会被计入），拒绝调用")
        daily = self.daily_worst(model, body_bytes, max_tokens)
        while True:
            if gate.stop_reason is not None:
                raise BudgetExceededError(f"本次运行已停止：{gate.stop_reason}")
            with _budget_lock(self.ledger_dir):
                est = self.check(model, body_bytes, max_tokens)
                settled, foreign, own = self.daily_state(gate.as_of)
                base = settled + foreign
                if base + daily > gate.cap_usd:
                    raise DailyCapExceeded(f"日上限：已用 {base:.4f} + 本次占额 {daily:.4f} > {gate.cap_usd} 美元，不发送")
                if base + own + daily <= gate.cap_usd:
                    rid = uuid.uuid4().hex
                    _write(self.ledger_dir / RESERVATIONS_NAME, {
                        "utc": datetime.now(UTC).isoformat(timespec="seconds"), "provider": "claude", "kind": "reserve",
                        "model": model, "reservation": rid, "worst_usd": est["worst_usd"], "tag": TAG, "as_of": gate.as_of,
                        "run_id": self.run_id, "daily_worst_usd": daily})
                    return {**est, "reservation": rid, "daily_worst_usd": daily, "daily_spent_before": round(base, 6)}
            if time.time() > gate.deadline:
                raise DailyCapExceeded("等占额结算时到了本次运行的截止时间，不发送")
            time.sleep(self.poll_s)

    def release(self, model: str, rid: str, reason: str) -> None:
        with _budget_lock(self.ledger_dir):
            _write(self.ledger_dir / RESERVATIONS_NAME, {"utc": datetime.now(UTC).isoformat(timespec="seconds"), "provider": "claude",
                                                         "kind": "release", "model": model, "reservation": rid, "reason": reason, "tag": TAG})

    def append(self, ledger: Path, rec: dict) -> None:
        with _budget_lock(self.ledger_dir):
            _write(ledger, rec)

    def usage(self, as_of: str) -> dict:
        """本次 as_of 的实际用量（只读账本）。read_share 是判断费用投影的关键数：破发点约 33.9%。"""
        by: dict[str, dict] = {}
        with _budget_lock(self.ledger_dir):
            rows = [r for r in _entries(self.ledger_dir)[0] if r.get("tag") == TAG and r.get("as_of") == as_of]
        for r in rows:
            m, u = r.get("meta") or {}, r.get("usage") or {}
            a = by.setdefault(str(m.get("role") or m.get("stage") or "?"), {"calls": 0, "input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "cost_usd": 0.0})
            a["calls"] += 1
            a["input"] += int(u.get("input_tokens", 0) or 0)
            a["cache_write"] += int(u.get("cache_creation_input_tokens", 0) or 0)
            a["cache_read"] += int(u.get("cache_read_input_tokens", 0) or 0)
            a["output"] += int(u.get("output_tokens", 0) or 0)
            a["cost_usd"] += float(r.get("cost_usd") or 0.0)
        tot = {k: sum(a[k] for a in by.values()) for k in ("calls", "input", "cache_write", "cache_read", "output", "cost_usd")}
        all_in = tot["input"] + tot["cache_write"] + tot["cache_read"]
        ratios: dict[str, list[float]] = {}
        for r in rows:
            if r.get("prompt_tokens"):
                m = r.get("meta") or {}
                ratios.setdefault(str(m.get("role") or m.get("stage") or "?"), []).append(r["body_bytes"] / r["prompt_tokens"])
        flat = sorted(x for v in ratios.values() for x in v)
        return {"total": tot | {"cost_usd": round(tot["cost_usd"], 6), "read_share": round(tot["cache_read"] / all_in, 4) if all_in else None},
                "by_role": {k: v | {"cost_usd": round(v["cost_usd"], 6)} for k, v in sorted(by.items())},
                "bytes_per_token": {"assumed_min": BYTES_PER_TOKEN_MIN, "n": len(flat), "min": round(flat[0], 4) if flat else None,
                                    "median": round(flat[len(flat) // 2], 4) if flat else None,
                                    "min_by_role": {k: round(min(v), 4) for k, v in sorted(ratios.items())}}}


# ---------------------------------------------------------------------------- 请求体
def _tool_input(tc: dict) -> dict:
    raw = (tc.get("function") or {}).get("arguments") or "{}"
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        v = {}
    return v if isinstance(v, dict) else {}


def claude_messages(messages: list[dict]) -> list[dict]:
    """OpenAI 形式的多轮消息 → Messages API。与 qmv2 harness.llm._claude_messages 相同。"""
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
            raw = tcs[0].get(BLOCKS_KEY) if tcs and isinstance(tcs[0], dict) else None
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
    for m in out:                            # tool_result 必须排在同一条 user 消息的文字之前
        if m["role"] == "user":
            m["content"].sort(key=lambda b: b.get("type") != "tool_result")
        if len(m["content"]) == 1 and m["content"][0].get("type") == "text":
            m["content"] = m["content"][0]["text"]
    return out


def add_cache_markers(body: dict) -> dict:
    """system 块和最后一条消息的最后一个内容块各加一个 cache_control。不修改传入的 body（带回的 thinking 块保持原样）。"""
    b = dict(body)
    if isinstance(b.get("system"), str):
        b["system"] = [{"type": "text", "text": b["system"], "cache_control": dict(CC)}]
    msgs = list(b["messages"])
    last = dict(msgs[-1])
    c = last["content"]
    if isinstance(c, str):
        last["content"] = [{"type": "text", "text": c, "cache_control": dict(CC)}]
    else:
        blocks = [dict(x) for x in c]
        blocks[-1]["cache_control"] = dict(CC)
        last["content"] = blocks
    msgs[-1] = last
    b["messages"] = msgs
    return b


@dataclass
class ClaudeLLM(LLM):
    """接口与 LLM.chat 相同。cost_rmb 恒为 0，美元记在账本的 cost_usd。transport 只给测试和替身用，**不绕过预算**。"""
    budget: Any = None                       # ClaudeBudget
    gate: Any = None                         # RunGate
    effort: str = "high"
    cache_markers: bool = True
    key_fn: Any = field(default=None, repr=False)     # () -> str，发送那一刻才调用
    min_max_tokens: int = 0                  # F9 的 3,000 不够 effort high 的思考，调用方可以抬高下限
    log: Any = field(default=print, repr=False)
    allow_paper: bool = False                # 只有大脑路径为 True：放开 T-057 纸面账户的字段

    def __post_init__(self):
        if self.budget is None or self.gate is None:
            raise BudgetExceededError("ClaudeLLM 必须有预算和闸门，拒绝构造")
        self.ledger = self.budget.ledger_path(self.model)
        if not self.budget.owns(self.ledger):
            raise BudgetExceededError("账本路径不在预算目录下，拒绝构造")

    def body(self, messages: list[dict], tools: list[dict] | None, json_mode: bool, max_tokens: int) -> dict:
        system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
        if json_mode:
            system = (system + "\n\n" if system else "") + "只输出一个 JSON 对象，不要输出其他文字。"
        body: dict = {"model": self.model, "max_tokens": max_tokens, "messages": claude_messages(messages)}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [{"name": t["function"]["name"], "description": t["function"].get("description", ""),
                              "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}}} for t in tools]
        body["output_config"] = {"effort": self.effort}
        return add_cache_markers(body) if self.cache_markers else body

    def _post(self, body: dict) -> tuple[int, dict]:
        if self.transport is not None:
            return self.transport(CLAUDE_URL, {}, body)
        import httpx
        try:
            key = (self.key_fn or read_claude_key)()
        except ProviderNotSentError:
            raise
        except Exception as e:  # noqa: BLE001  信息里不带任何输出内容
            raise ProviderNotSentError(f"claude 读不到密钥（{type(e).__name__}），请求没有发出") from None
        headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}
        try:
            r = httpx.post(CLAUDE_URL, json=body, timeout=httpx.Timeout(self._read_timeout(), connect=CONNECT_TIMEOUT_S), headers=headers)
        except httpx.ConnectError as e:
            if "CERTIFICATE_VERIFY_FAILED" in str(e):
                raise TLSInterceptionError("TLS certificate verification failed for api.anthropic.com - the network may be "
                                           "decrypting HTTPS. The API key was not sent.") from None
            raise ProviderNotSentError(f"claude 连接失败：{type(e).__name__}") from None
        except httpx.ConnectTimeout as e:
            raise ProviderNotSentError(f"claude 连接超时：{type(e).__name__}") from None
        except httpx.TransportError as e:
            raise RuntimeError(f"claude 网络错误：{type(e).__name__}") from None
        finally:
            del headers
        try:
            data = r.json()
        except ValueError:
            data = {"error": {"message": r.text[:300]}}
        text = canonical(data)
        if key and key in text:              # 极端情况：服务端回显了密钥
            data = json.loads(text.replace(key, "***"))
        return r.status_code, data

    def _read_timeout(self) -> float:
        if self.gate.read_until is None:
            return self.timeout_s
        return min(self.timeout_s, max(5.0, self.gate.read_until - time.time()))

    def _release(self, rid: str, reason: str) -> None:
        with contextlib.suppress(Exception):  # 释放失败：占额继续按最坏计，不掩盖原来的异常
            self.budget.release(self.model, rid, reason)

    def chat(self, messages: list[dict], *, tools: list[dict] | None = None, json_mode: bool = False,
             thinking: str | None = None, max_tokens: int = 4096, meta: dict | None = None,
             schema: dict | None = None) -> LLMResult:
        """thinking 不起作用：effort 固定（U22 HH 臂），不随角色变化。"""
        assert_public(messages)
        max_tokens = max(max_tokens, self.min_max_tokens)
        body = self.body(messages, tools, json_mode or schema is not None, max_tokens)
        assert_public_body(body, allow_paper=self.allow_paper)
        rh = _sha(canonical({"provider": "claude", "body": body}))
        cpath = self.cache_dir / f"{rh}.json" if self.cache_dir else None
        if cpath is not None and cpath.exists():
            res = LLMResult(**json.loads(cpath.read_text(encoding="utf-8")))
            res.cached = True
            self._record(res, meta, 200, 0.0, 0, None)
            return res
        gate = self.gate
        if gate.stop_reason is not None:
            raise BudgetExceededError(f"本次运行已停止：{gate.stop_reason}")
        if time.time() > gate.deadline:
            gate.stop("到了本次运行的截止时间")
            raise BudgetExceededError(f"本次运行已停止：{gate.stop_reason}")
        try:
            body_bytes = len(canonical(body).encode("utf-8"))
            est = self.budget.reserve(self.model, body_bytes, max_tokens, self.ledger, gate)
        except BudgetExceededError as e:     # 上限、窗口、账本损坏：之后都不再发送
            gate.stop(str(e))
            raise
        rid = est["reservation"]
        t0, attempt = time.time(), 0
        while True:
            try:
                status, data = self._post(body)
            except (TLSInterceptionError, ProviderNotSentError):
                self._release(rid, "not_sent")
                raise
            # 其他异常（读超时、连接中途断开）结果不明：占额不释放，继续按最坏计
            if status == 200:
                break
            attempt += 1
            if status in (429, 500, 502, 503, 504, 529) and attempt <= self.max_retries and time.time() < gate.deadline:
                time.sleep(min(60, 2 ** attempt * 2))
                continue
            self._release(rid, f"http_{status}")
            msg = (data.get("error") or {}).get("message", "") if isinstance(data, dict) else ""
            raise RuntimeError(f"claude request failed: HTTP {status} {str(msg)[:200]}")
        blocks = data.get("content") or []
        content = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        reasoning = "".join(b.get("thinking", "") for b in blocks if b.get("type") == "thinking")
        tool_calls = [{"id": b.get("id"), "type": "function",
                       "function": {"name": b.get("name"), "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}}
                      for b in blocks if b.get("type") == "tool_use"]
        if tool_calls:
            tool_calls[0][BLOCKS_KEY] = blocks
        stop, usage = data.get("stop_reason", "") or "", data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        complete = all(isinstance(usage.get(k), int) and not isinstance(usage.get(k), bool) and usage[k] >= 0
                       for k in ("input_tokens", "output_tokens"))
        if complete:
            cost = self.budget.cost(self.model, usage)
        else:                                # 200 但用量不完整：按最坏值结算，不按 0
            cost = float(est["worst_usd"])
            meta = {**(meta or {}), "usage_missing": True}
        tokens = sum(int(usage.get(k, 0) or 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                                         "cache_read_input_tokens", "output_tokens"))
        res = LLMResult(content=content, reasoning=reasoning, tool_calls=tool_calls, finish_reason=FINISH.get(stop, stop),
                        model=self.model, model_version=str(data.get("model", "")), usage=usage, cost_rmb=0.0,
                        latency_s=round(time.time() - t0, 3), request_hash=rh)
        if cpath is not None:
            cpath.parent.mkdir(parents=True, exist_ok=True)
            tmp = cpath.with_name(f"{cpath.stem}.{uuid.uuid4().hex}.tmp")
            tmp.write_text(canonical(res.to_dict()), encoding="utf-8")
            os.replace(tmp, cpath)
        prompt = sum(int(usage.get(k, 0) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        self._record(res, meta, status, cost, tokens, est, body_bytes, prompt)
        self._audit(prompt, body_bytes, cost, float(est["daily_worst_usd"]))
        return res

    def _audit(self, prompt: int, body_bytes: int, cost: float, daily: float) -> None:
        """结算核对：这次已经花了，改不了；不让下一次再按错的假设占额。"""
        limit = body_bytes / BYTES_PER_TOKEN_MIN
        if prompt <= limit and cost <= daily:
            return
        why = (f"占额假设被击穿：实际提示 {prompt} tokens，字节 {body_bytes}，比值 {body_bytes / max(prompt, 1):.3f}"
               f"（假设 ≥ {BYTES_PER_TOKEN_MIN}）；费用 {cost:.6f}，占额 {daily:.6f}。本次运行停止")
        self.gate.breach = why
        self.gate.stop(why)
        self.log(why)

    def _record(self, res: LLMResult, meta: dict | None, status: int, cost_usd: float, tokens: int, est: dict | None,
                body_bytes: int | None = None, prompt: int | None = None) -> None:
        rec = {"utc": datetime.now(UTC).isoformat(timespec="seconds"), "provider": "claude", "status": status, "model": res.model,
               "model_version": res.model_version, "request_hash": res.request_hash, "cached": res.cached, "usage": res.usage,
               "cost_usd": 0.0 if res.cached else cost_usd, "tokens": 0 if res.cached else tokens, "pre_check": est,
               "latency_s": res.latency_s, "finish_reason": res.finish_reason, "content_sha256": _sha(res.content),
               "meta": meta or {}, "effort": {"requested": self.effort, "applied": self.effort, "degraded": False, "reason": ""},
               "tag": TAG, "as_of": self.gate.as_of}
        if res.tool_calls:
            rec["tool_names"] = [(tc.get("function") or {}).get("name") for tc in res.tool_calls]
        if est is not None:
            rec["reservation"] = est["reservation"]
        if body_bytes is not None:
            rec["body_bytes"], rec["prompt_tokens"] = body_bytes, prompt
        self.budget.append(self.ledger, rec)
