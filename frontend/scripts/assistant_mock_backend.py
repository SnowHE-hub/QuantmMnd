"""frontend/scripts/assistant_mock_backend.py — S2 前端测试用的助手替身后端（不调用任何外部模型）.

真实的 api_server（全部 /api/* 与 /api/v2/* 照常，持仓用测试库），只把 /api/v2/assistant/ask 的依赖换掉两样：
- 模型：离线重放。S1 真实冒烟夹具 tests/v2/fixtures/assistant_s1_smoke_600519_20261026.json 的 model_output
  （DeepSeek 那次的最终 JSON 原文）；
- 公开数据源：同一个夹具里的 32 条财报证据（financials 工具返回它们），其余工具返回空列表或说明。
其余流程——输入校验、问题文本隐私检查、S2 保险（tickers 里混进持仓代码就拒绝）、预算与账本、工具循环、F7 + 五字段绑定、
本机持仓段落、过滤生效断言——全部是 S1 后端已提交的真实代码，前端看到的是真实接口的真实响应结构。

场景（按问题文字选；E2E 与契约测试按这里的说明构造输入）：
- 默认：本次允许的股票里有 600519.SH → 调 financials(600519.SH, periods=8)，再返回夹具 model_output 原文（10 条声明全部核实）。
- 问题里有“核验演示”：调 financials 和 forecasts（两份同期预告，首发版被修正版取代 → evidence_versions.superseded 有一条），再返回改过的输出：c1 正文把“亿元”改成“万元”（→ binding_mismatch）、
  c3 的 value 与它引用的证据值一起偏 10%（→ mismatch，被删；依赖 c3 的计算声明随之被删）、answer 末尾加一句数字找不到出处的话（→ 句子被删）。
- 没有任何股票：调 market_regime（替身返回“没有态势数据”的说明），然后弃答（status = abstain）。
故障开关（只在本替身里有）：POST /api/__mock__/assistant/fault {"filter_dropped": true|false}
  → 持仓库的 list_lots 不按账户过滤（模拟 where 条件被丢），后端的 U5 断言应拒绝提问（500）。
GET /api/__mock__/assistant/info → {"mock": true, "fixture", "outbound_calls", "replayed"}：契约测试据此确认可以安全地 POST /ask。

安全：启动前检查 QM_V2_HOLDINGS_DB 已设、且不在 ~/.local/share/quantmind/personal/ 下；QM_V2_ASSISTANT_DIR 已设；
harness.llm.read_key 与 httpx.post（harness.llm 唯一的外发入口）都换成直接报错的函数——就算有代码绕开 transport 也发不出去。
只接受合成库（docs/v2/nodump_desktop_api.md 第 11 节）：这个进程不关内存转储而放行个人持仓路由，所以库文件必须在临时目录下，并且带
quantmind/v2/holdings/synthetic.py 的合成库标记；两条有一条不满足就退出，库不会被打开。路径还不存在时这里现建一个空的合成库。
不在临时目录下的、或者别处复制来的没有标记的库都不能用，要在临时目录下重新建。库路径不是普通文件（FIFO、目录等）也退出，不会卡住。
“临时目录”是 tempfile.gettempdir()，跟着环境变量 TMPDIR（其次 TEMP、TMP，都没有才是 /tmp）走：把 TMPDIR 设成家目录，家目录就算临时目录；
这时库仍然必须带合成库标记，个人持仓目录之下的路径仍然先被上面那条检查拒绝（第 11.7 节 L-3）。

用法（WSL，工作树根目录）：
  QM_V2_HOLDINGS_DB=<临时目录下的合成库，不存在时自动新建> QM_V2_ASSISTANT_DIR=<临时目录> PYTHONPATH=. python frontend/scripts/assistant_mock_backend.py --port 8791
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import threading
from pathlib import Path

# Request / Body 必须在模块顶层导入：本文件用了 `from __future__ import annotations`，FastAPI 按模块全局变量解析注解
from fastapi import Body, HTTPException, Request

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
FIXTURE = REPO / "tests" / "v2" / "fixtures" / "assistant_s1_smoke_600519_20261026.json"
PERSONAL = Path.home() / ".local" / "share" / "quantmind" / "personal"
FX_TICKER = "600519.SH"
DEMO_WORD = "核验演示"

STATE = {"filter_dropped": False, "outbound_calls": 0, "replayed": 0}
_LOCK = threading.Lock()


def _refuse_outbound(*_a, **_k):
    with _LOCK:
        STATE["outbound_calls"] += 1
    raise RuntimeError("助手替身后端不允许任何外发请求（transport 应该已经接管）")


def check_env() -> None:
    db = os.environ.get("QM_V2_HOLDINGS_DB", "").strip()
    if not db:
        sys.exit("必须用测试库：设置 QM_V2_HOLDINGS_DB=<测试库路径>（不能用默认的个人持仓库）")
    p = Path(db).expanduser().resolve()
    if p.is_relative_to(PERSONAL.resolve()):
        sys.exit(f"QM_V2_HOLDINGS_DB 指向个人持仓目录 {PERSONAL}，拒绝启动")
    from quantmind.v2.holdings import synthetic
    if not synthetic.in_temp(p):                 # 先看位置：不在临时目录下的文件完全不碰
        sys.exit(f"替身后端只接受合成库：QM_V2_HOLDINGS_DB 必须在临时目录 {synthetic.temp_root()} 之下，拒绝启动")
    if not os.environ.get("QM_V2_ASSISTANT_DIR", "").strip():
        sys.exit("设置 QM_V2_ASSISTANT_DIR=<临时目录>（账本、llm_cache、asks.jsonl 不写进默认的数据目录）")
    if not p.exists():
        synthetic.create(p)                      # 还没有：现建一个空的合成库（带标记）
    elif not synthetic.is_marked(p):             # 只读 100 个字节的库头，不建 sqlite 连接
        sys.exit("替身后端只接受合成库：QM_V2_HOLDINGS_DB 指向的库没有合成库标记（不是 quantmind.v2.holdings.synthetic.create 建的），拒绝启动")


def load_fixture() -> tuple[dict, dict]:
    fx = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return json.loads(fx["model_output"]), fx["evidence"]


MODEL_OUT, EVIDENCE = load_fixture()


def demo_output() -> dict:
    """“核验演示”场景：在夹具输出上做三处已知的改动，分别触发 binding_mismatch、mismatch、句子删除。"""
    out = copy.deepcopy(MODEL_OUT)
    by = {c["local_id"]: c for c in out["claims"]}
    by["c1"]["text"] = by["c1"]["text"].replace("907.03亿元", "907.03万元")
    wrong = round(by["c3"]["value"] * 1.1, 2)            # 声明与它引用的证据值一起偏 10%：F7 对记录核对 → mismatch
    by["c3"]["value"] = wrong
    by["c3"]["evidence"][0]["value"] = wrong
    out["answer"] = out["answer"] + "毛利率约为91.5%。"
    return out


class FixtureDataTools:
    """DataTools 的替身：只有夹具里 600519.SH 的财报证据（公开数据，S1 冒烟时模型实际拿到的那些记录）。"""

    def financial_snapshot(self, ticker, periods=4):
        if ticker != FX_TICKER:
            return {"ticker": ticker, "error": f"替身数据源只有 {FX_TICKER} 的财报（S1 冒烟夹具）"}
        tables: dict[str, list] = {}
        for eid, rec in EVIDENCE.items():
            tables.setdefault(eid.split(":")[1], []).append(copy.deepcopy(rec))
        return {"ticker": ticker, "tables": tables}

    def forecasts_and_express(self, ticker):
        """“核验演示”才会调。两份同期业绩预告（首发与修正，替身构造、不是真实公告）：版本化后只给修正版，
        首发版进响应的 evidence_versions.superseded（只有编号、公告日、取代它的编号与原因，不带数值）。"""
        if ticker != FX_TICKER:
            return {"ticker": ticker, "forecast": [], "express": []}
        u = {"p_change_min": "%", "p_change_max": "%"}
        rec = lambda ann, lo, hi: {"evidence_id": f"tushare:forecast:{ticker}:20260630:{ann}", "ann_date": ann,  # noqa: E731
                                   "end_date": "20260630", "type": "替身构造", "p_change_min": lo, "p_change_max": hi, "_units": u}
        return {"ticker": ticker, "forecast": [rec("20260720", -3.0, 1.0), rec("20260710", -5.0, 0.0)], "express": []}

    def audit_and_pledge(self, ticker):
        return {"ticker": ticker, "audit": [], "pledge": []}

    def list_announcements(self, ticker, **kw):
        return {"ticker": ticker, "announcements": [], "total": 0}

    def event_chains(self, ticker):
        return {"ticker": ticker, "chains": []}


def fixture_sources(as_of: str):
    from quantmind.v2.assistant.tools import Sources
    return Sources(as_of=as_of, data_tools=FixtureDataTools(),
                   pillars_fn=lambda t, d: {"ticker": t, "as_of": d, "error": "替身后端不提供四维评分"},
                   regime_fn=lambda d: {"as_of": d, "error": "替身后端不提供市场态势数据"})


def _tool_call(i: int, name: str, **args) -> dict:
    return {"id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _allowed(task: str) -> list[str]:
    line = next((x for x in task.splitlines() if x.startswith("允许研究的股票：")), "")
    return [t.strip() for t in line.split("：", 1)[1].rstrip("。").split(",") if "." in t] if line else []


def replay(url, headers, body):
    """无状态重放：还没有工具结果 → 发工具调用；有了 → 给最终 JSON。llm_cache 命中时这里不会被调用，结果相同。"""
    msgs = body.get("messages") or []
    task = next((m.get("content") or "" for m in msgs if m.get("role") == "user"), "")
    q = task.split("<<<\n", 1)[1].rsplit("\n>>>", 1)[0] if "<<<\n" in task else ""
    tickers = _allowed(task)
    as_of = next((x.split("=", 1)[1].split("（")[0].strip() for x in task.splitlines() if x.startswith("as_of = ")), "")
    has_tool = any(m.get("role") == "tool" for m in msgs)
    demo = DEMO_WORD in q
    with _LOCK:
        STATE["replayed"] += 1
    if FX_TICKER in tickers:
        if not has_tool:
            calls = [_tool_call(1, "financials", ticker=FX_TICKER, periods=8)]
            if demo:
                calls.append(_tool_call(2, "forecasts", ticker=FX_TICKER))
            msg = {"role": "assistant", "content": "", "tool_calls": calls}
        else:
            msg = {"role": "assistant", "content": json.dumps(demo_output() if demo else MODEL_OUT, ensure_ascii=False)}
    elif not tickers:
        if not has_tool:
            msg = {"role": "assistant", "content": "", "tool_calls": [_tool_call(1, "market_regime")]}
        else:
            msg = {"role": "assistant", "content": json.dumps(
                {"as_of": as_of, "tickers": [], "answer": "", "claims": [], "abstain": True,
                 "abstain_reason": "工具没有返回市场态势数据（替身后端不提供），无法回答"}, ensure_ascii=False)}
    else:
        msg = {"role": "assistant", "content": json.dumps(
            {"as_of": as_of, "tickers": tickers, "answer": "", "claims": [], "abstain": True,
             "abstain_reason": f"替身后端只有 {FX_TICKER} 的夹具数据"}, ensure_ascii=False)}
    # 用量按请求与回复的字数粗估（替身没有真实计费）；费用仍由 harness.llm 按 PRICES 估算，与真实路径同一套代码
    usage = {"prompt_tokens": len(json.dumps(body, ensure_ascii=False)) // 2,
             "completion_tokens": max(1, len(json.dumps(msg, ensure_ascii=False)) // 2)}
    return 200, {"choices": [{"message": msg, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                 "usage": usage, "model": "mock-replay"}


class DroppedFilterStore:
    """故障注入：list_lots 不按账户过滤（返回全库的持仓行），其余方法原样转给真实的测试库。"""

    def __init__(self, store):
        self._s = store

    def __getattr__(self, k):
        return getattr(self._s, k)

    def list_lots(self, account):
        return [r for a in self._s.list_accounts() for r in self._s.list_lots(a["id"])]


def build_app():
    import httpx

    import quantmind.line_a.harness.llm as hllm
    hllm.read_key = _refuse_outbound
    httpx.post = _refuse_outbound                # harness.llm 只经 httpx.post 外发

    from quantmind.line_a.api_server import app
    from quantmind.v2.api import assistant as aapi

    def mock_deps():
        d = aapi.get_deps()                      # 真实配置、代码表、测试库（open_existing，只读打开）
        real_store_fn = d.store_fn
        d.transport = replay
        d.sources_fn = fixture_sources

        def store_fn():
            s = real_store_fn() if real_store_fn else None
            return DroppedFilterStore(s) if (s is not None and STATE["filter_dropped"]) else s
        d.store_fn = store_fn
        return d

    app.dependency_overrides[aapi.get_deps] = mock_deps

    def _local(request: Request):
        if (request.client.host if request.client else "") not in ("127.0.0.1", "::1", "testclient"):
            raise HTTPException(403, "local requests only")

    @app.get("/api/__mock__/assistant/info")
    def info(request: Request) -> dict:
        _local(request)
        return {"mock": True, "fixture": str(FIXTURE.relative_to(REPO)), **STATE}

    @app.post("/api/__mock__/assistant/fault")
    def fault(request: Request, body: dict = Body(...)) -> dict:
        _local(request)
        if set(body) - {"filter_dropped"} or not isinstance(body.get("filter_dropped"), bool):
            raise HTTPException(422, "只接受 {\"filter_dropped\": true|false}")
        STATE["filter_dropped"] = body["filter_dropped"]
        return {"filter_dropped": STATE["filter_dropped"]}

    return app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8791)
    a = ap.parse_args()
    check_env()
    from quantmind.v2 import nodump_gate
    nodump_gate.allow_dumpable()                 # 替身后端不关内存转储；库路径已由 check_env 确认不是个人持仓库，才放行个人持仓路由
    import uvicorn
    uvicorn.run(build_app(), host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
