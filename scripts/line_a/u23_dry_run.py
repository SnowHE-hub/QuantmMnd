#!/usr/bin/env python
"""U23 替身 dry run：真实湖和真实的日任务产物（都只读），全角色走 slices.run_case，模型换成替身。0 次联网、0 次真实调用。

用法（工作树根目录，PYTHONPATH=.）：python scripts/line_a/u23_dry_run.py --as-of 2026-11-05 --tmp <临时目录>
- 账本、缓存、数据根、标记文件都在 --tmp 下；临时配置把两个桶的账本目录都指到 --tmp，所以不碰真实账本；
- 网络闸门打开：httpx.post、socket.connect、create_connection 被调用就报错并计数；
- 替身记录每个请求体，做隐私扫描。替身的 token 数是按字节估的，不是费用证据。
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import sys
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from quantmind.line_a import claude_brain as cb  # noqa: E402
from quantmind.line_a import claude_research as cr  # noqa: E402
from quantmind.line_a.harness import claude_llm as cl  # noqa: E402
from quantmind.line_a.harness.llm import canonical  # noqa: E402

DATA_ROOT = Path("/home/lenovo/projects/quantmind")
# 内部词：类别名、账户配置的字段名。这些词出现在请求里就说明内部信息外发了
INTERNAL = ("holding_event", "brain_request", "top_both", "top_20d", "top_63d", "stratified_sample", "paper_holdings", "纸面持仓", "aum", "formal.yaml",
            "account_profiles", "nav_", "capital_gate", *cl.PRIVATE_MARKERS)
# 这些词可能来自公开数据（基金持仓、持仓比例），只计数并给上下文
WATCH = ("持仓", "账户", "资金", "holdings")


class Mock:
    """Messages API 形状的替身。第 1 步并行调用只需要 ticker 的工具（Haiku 在 U22 里就是这样），第 2 步给合法的最终 JSON。"""

    def __init__(self):
        self.n, self.bytes, self.max_bytes = 0, 0, 0
        self.internal, self.watch, self.ctx = Counter(), Counter(), {}
        self.markers, self.by_role = Counter(), Counter()
        self.brain_requests = 0

    def __call__(self, url: str, headers: dict, body: dict) -> tuple[int, dict]:
        assert url == cl.CLAUDE_URL and not headers
        self.n += 1
        text = canonical(body)
        size = len(text.encode("utf-8"))
        self.bytes += size
        self.max_bytes = max(self.max_bytes, size)
        plain = text.replace('\\"', '"')
        for w in INTERNAL:
            if w in plain:
                self.internal[w] += 1
        for w in WATCH:
            for m in re.finditer(w, plain):
                self.watch[w] += 1
                self.ctx.setdefault(w, set())
                if len(self.ctx[w]) < 4:
                    self.ctx[w].add(plain[max(0, m.start() - 12):m.end() + 12])
        self.markers[text.count('"cache_control"')] += 1
        system = body["system"][0]["text"]
        first = body["messages"][0]["content"]
        first = first if isinstance(first, str) else "".join(b.get("text", "") for b in first)
        if "你是 QuantMind 选股系统的" in system:
            return self._brain(body, text, plain, size // 2)
        tok = size // 2
        prefix = len(canonical(body["messages"][:-1]).encode("utf-8")) // 2 if len(body["messages"]) > 1 else 0
        usage = {"input_tokens": 3, "cache_read_input_tokens": prefix, "cache_creation_input_tokens": max(0, tok - prefix - 3)}
        tools = body.get("tools") or []
        if tools and '"tool_result"' not in canonical(body["messages"]):
            ticker = first.split("研究对象：")[1].split("；")[0]
            calls = [t for t in tools if t["input_schema"].get("required") == ["ticker"]][:8] or tools[:1]
            blocks = [{"type": "thinking", "thinking": "", "signature": "mock"}]
            blocks += [{"type": "tool_use", "id": f"toolu_{i}", "name": t["name"], "input": {"ticker": ticker}} for i, t in enumerate(calls)]
            self.by_role["tool_step"] += 1
            return 200, {"model": body["model"], "stop_reason": "tool_use", "content": blocks, "usage": usage | {"output_tokens": 500}}
        if "研究要点" in system:
            out = {"points": []}
            self.by_role["F9"] += 1
        else:
            ticker = first.split("研究对象：")[1].split("；")[0]
            as_of = first.split("as_of = ")[1][:8]
            if '"judgments"' in system:
                out = {"ticker": ticker, "as_of": as_of, "judgments": [{"claim_ref": "A1:c1", "verdict": "needs_followup", "reason": "替身"}]}
                self.by_role["A6"] += 1
            else:
                out = {"ticker": ticker, "as_of": as_of, "claims": [{"local_id": "c1", "claim_type": "open_question", "text": "替身：待核实"}]}
                self.by_role["role"] += 1
        return 200, {"model": body["model"], "stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": "", "signature": "mock"},
                                                                                     {"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
                     "usage": usage | {"output_tokens": 6000}}


    def _brain(self, body: dict, text: str, plain: str, tok: int) -> tuple[int, dict]:
        """第 1 步调市场、正式计划、事件，第 2 步给一个标记。"""
        self.by_role["A0"] += 1
        self.brain_requests += 1
        usage = {"input_tokens": 3, "cache_read_input_tokens": 0, "cache_creation_input_tokens": tok - 3}
        if '"tool_result"' not in canonical(body["messages"]):
            names = ("market_state", "formal_plan", "bypass_events")
            blocks = [{"type": "thinking", "thinking": "", "signature": "mock"}]
            blocks += [{"type": "tool_use", "id": f"toolu_{n}", "name": n, "input": {}} for n in names]
            return 200, {"model": body["model"], "stop_reason": "tool_use", "content": blocks, "usage": usage | {"output_tokens": 500}}
        held = re.search(r'"holdings":\[\s*"(\d{6}\.[A-Z]{2})"', plain)
        as_of = re.search(r"日期 (\d{4}-\d{2}-\d{2})", plain).group(1)
        flags = [{"ticker": held.group(1), "action": "caution", "reason": "替身标记", "evidence_ids": [f"formal:{as_of}"]}] if held else []
        out = {"as_of": as_of, "summary": "替身", "flags": flags, "research_requests": []}
        return 200, {"model": body["model"], "stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
                     "usage": usage | {"output_tokens": 2000}}


@contextmanager
def network_gate():
    import httpx
    hits: Counter = Counter()

    def block(name):
        def f(*a, **k):
            hits[name] += 1
            raise RuntimeError(f"网络闸门：{name} 被拦下")
        return f
    saved = httpx.post, socket.socket.connect, socket.create_connection
    httpx.post, socket.socket.connect, socket.create_connection = block("httpx.post"), block("socket.connect"), block("create_connection")
    try:
        yield hits
    finally:
        httpx.post, socket.socket.connect, socket.create_connection = saved


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", required=True)
    ap.add_argument("--tmp", type=Path, required=True)
    a = ap.parse_args()
    tmp = a.tmp
    real = DATA_ROOT / cr.CLAUDE_SUBDIR
    assert not str(tmp.resolve()).startswith(str(DATA_ROOT)), "--tmp 不能在真实数据目录下"
    tmp.mkdir(parents=True, exist_ok=True)
    cfg = cr.load_budget_cfg()
    cfg["ledger_dir"] = str(tmp / "u16_ledger_stub")
    cfg["cache_dir"] = str(tmp / "u16_cache_stub")
    cfg[cl.BUCKET] = cfg[cl.BUCKET] | {"ledger_dir": str(tmp / "ledger"), "cache_dir": str(tmp / "cache")}
    marker = tmp / "research_claude.json"
    marker.write_text(json.dumps({"model": cr.MODEL, "effort": cr.EFFORT, "cache": True, "max_cases": 5, "daily_cap_usd": 0.5, "expires": "2026-11-30", "brain": True}), encoding="utf-8")
    mock = Mock()

    def no_key():
        raise AssertionError("替身不读密钥")
    with network_gate() as hits:
        st = cr.run(DATA_ROOT, a.as_of, marker=marker, out_root=tmp / "line_a_v2_claude", cfg=cfg, transport=mock, key_fn=no_key)
        research_internal = dict(mock.internal)
        mock.internal.clear()
        bs = cb.run(DATA_ROOT, a.as_of, marker=marker, out_root=tmp / "line_a_v2_claude", cfg=cfg, transport=mock, key_fn=no_key)
    day = tmp / "line_a_v2_claude/research/daily" / a.as_of
    flags = (tmp / "line_a_v2_claude/brain/flags_ledger.jsonl").read_text(encoding="utf-8").splitlines()
    print(json.dumps({"brain_state": bs["state"], "brain_requests": mock.brain_requests, "brain_status": {k: bs.get(k) for k in ("n_flags", "n_dropped", "n_tool_calls", "day_spent_usd", "cap_stop", "breach", "series")},
                      "brain_internal_hits": dict(mock.internal), "flag_row": json.loads(flags[0]) if flags else None}, ensure_ascii=False, indent=1, default=str))
    mock.internal = Counter(research_internal)
    print(json.dumps({"state": st["state"], "n_selected": st["n_selected"], "n_ok": st["n_ok"], "by_status": st["by_status"], "list": st["list"],
                      "cap_stop": st["cap_stop"], "stopped": st["stopped"], "usage_total": st["usage"]["total"], "by_role": {k: v["calls"] for k, v in st["usage"]["by_role"].items()},
                      "requests": mock.n, "request_bytes": mock.bytes, "max_request_bytes": mock.max_bytes, "cache_markers_per_request": dict(mock.markers),
                      "mock_by": dict(mock.by_role), "internal_hits": dict(mock.internal), "watch_hits": dict(mock.watch), "watch_ctx": {k: sorted(v) for k, v in mock.ctx.items()},
                      "network_attempts": dict(hits), "real_claude_root_exists": real.exists(), "files": sorted(p.name for p in day.iterdir())},
                     ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
