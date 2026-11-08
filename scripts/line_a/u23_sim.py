#!/usr/bin/env python
"""U23 5 案模拟：真的 ClaudeBudget、ClaudeLLM、run_research、admit，虚拟时钟，替身 case_runner。0 次联网、0 次模型调用。

输入是生产 DeepSeek 账本的每案每角色逐步 token（/home/lenovo/c3_scratch/judge_u23/prod_seq.pkl，Judge U23 的 prod_tok.py 产出，
三个完整生产日，96 个完整案例）。token 乘 U22 的 m_i、m_o；读取比例 f 缩放“上一步的输入能读缓存”的份额。
单步耗时 = U22 Haiku 延迟回归（-3.08 + 0.00416 × 输出 tokens，下限 1 秒）+ 工具 5 秒。截止时间、日上限都是真实代码在判断。

用法（工作树根目录，PYTHONPATH=.）：python scripts/line_a/u23_sim.py --n 100
局限：步数来自 DeepSeek，Haiku 在 U22 里第 1 步就并行调全部工具，真实步数可能更少；m_i、m_o、延迟都只来自 A1。
"""
from __future__ import annotations

import argparse
import collections
import json
import pickle
import random
import shutil
import socket
import statistics as st
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
import httpx  # noqa: E402
import pandas as pd  # noqa: E402
import yaml  # noqa: E402

from quantmind.line_a import claude_research as cr  # noqa: E402
from quantmind.line_a import f6_research as f6  # noqa: E402
from quantmind.line_a.harness import claude_llm as cl  # noqa: E402

MI, MO, RATIO = 1.4270, 1.8501, 2.31
ROLES = ("A1", "A2", "A3", "A4", "A6")
LAT_A, LAT_B, TOOL_S = -3.08, 0.00416, 5.0
F9_CT = 600                             # F9 每次的输出 tokens，同 Judge 的模拟
AS_OF = "2026-11-05"
BRAIN = False                           # True：marker 开大脑，研究的上限里留出大脑的份额


def _forbid(*a, **k):
    raise AssertionError("NETWORK")


class Clock:
    """虚拟时钟：替换 cl、cr、f6 里的 time。sleep 只拨时钟。"""

    def __init__(self):
        self.now = 1_000_000.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s


def trial(cases: list[dict], f: float, mo: float, base_cfg: dict, tmp_root: Path) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="s", dir=tmp_root))
    lake = tmp / "data/lake"
    lake.mkdir(parents=True)
    cal = pd.date_range("2026-10-01", "2026-11-30", freq="D")
    pd.DataFrame({"cal_date": cal.strftime("%Y%m%d"), "is_open": (cal.weekday < 5).astype(int)}).to_parquet(lake / "trade_cal_sse.parquet")
    c = json.loads(json.dumps(base_cfg))
    c["ledger_dir"], c["cache_dir"] = str(tmp / "u16"), str(tmp / "u16c")
    c[cl.BUCKET] |= {"ledger_dir": str(tmp / "led"), "cache_dir": str(tmp / "c")}
    marker = tmp / "m.json"
    marker.write_text(json.dumps({"model": cr.MODEL, "effort": "high", "cache": True, "max_cases": 5, "daily_cap_usd": 0.5, "expires": "2026-11-30", "brain": BRAIN}))
    tick = [f"{600000 + i}.SH" for i in range(5)]
    by = dict(zip(tick, cases, strict=True))
    f4 = pd.DataFrame([{"horizon": h, "ticker": t, "domain": "research_pool", "reasons": "x", "ens20": 5 - i, "ridge20": 5 - i, "ens63": 5 - i, "ridge63": 5 - i}
                       for h in ("20d", "63d") for i, t in enumerate(tick)])
    plans: dict[str, tuple] = {}
    clock = Clock()

    def transport(url, headers, body):
        m0 = body["messages"][0]["content"]
        txt = m0 if isinstance(m0, str) else m0[0]["text"]
        size = len(cl.canonical(body).encode("utf-8"))
        pt, ct, prev = plans.get(txt[:40], (size / RATIO / MI, F9_CT, 0))     # F9 的请求体是真实构造的，token 按比值算
        out = min(int(ct * mo), body["max_tokens"])                         # 服务端输出不会超过 max_tokens
        clock.sleep(max(1.0, LAT_A + LAT_B * out) + TOOL_S)
        p = int(pt * MI)
        rd = int(min(prev * MI, p) * f)
        u = {"input_tokens": 3, "cache_read_input_tokens": rd, "cache_creation_input_tokens": max(p - rd - 3, 0), "output_tokens": out}
        return 200, {"model": cr.MODEL, "stop_reason": "end_turn", "content": [{"type": "text", "text": "{}"}], "usage": u}

    def runner(llm, lk, as_of, t, roles, out, reuse=None):
        cs = by[t]
        d = Path(out) / as_of / t
        d.mkdir(parents=True, exist_ok=True)
        ups, n = {}, 0
        for r in ROLES:
            prev = 0
            for pt, ct, _ in cs[r]:
                n += 1
                key = f"{t}{r}{n}".ljust(40, "_")
                plans[key] = (pt, ct, prev)
                llm.chat([{"role": "system", "content": "s"}, {"role": "user", "content": key + "x" * int(pt * MI * RATIO)}],
                         max_tokens=32000, meta={"role": r, "ticker": t})
                prev = pt
            if r != "A6":
                p = d / f"{r}_x.json"
                p.write_text(json.dumps({"ticker": t, "as_of": as_of, "role": r, "status": "ok", "cost_rmb": 0.0, "evidence": {},
                                         "output": {"claims": [{"local_id": "c1", "claim_type": "reported_fact", "text": "收入", "value": 1, "unit": "元"}], "risk_flags": []},
                                         "checks": [{"local_id": "c1", "status": "verified"}]}))
                ups[r] = {"status": "ok", "path": str(p), "as_of": as_of, "check_status": {}}
        a6 = d / "A6_x.json"
        a6.write_text(json.dumps({"output": {"judgments": []}}))
        case = {"ticker": t, "as_of": as_of, "roles": roles, "cost_rmb": 0.0, "upstream": ups, "a6": {"status": "ok", "path": str(a6), "verdicts": {}}}
        (d / "case_x.json").write_text(json.dumps(case))
        case["path"] = str(d / "case_x.json")
        return case

    saved = cl.time, cr.time, f6.time, cr.ClaudeBudget
    cl.time, cr.time, f6.time = clock, clock, clock
    cr.ClaudeBudget = lambda cfg, today=None: cl.ClaudeBudget(cfg, today=today, poll_s=1.0)
    t0 = clock.now
    try:
        s = cr.run(tmp, AS_OF, marker=marker, cfg=c, inputs=(f4, pd.DataFrame(columns=["ticker", "importance", "n_events"]), set(), {}), transport=transport,
                   case_runner=runner, log=lambda m: None)
    finally:
        cl.time, cr.time, f6.time, cr.ClaudeBudget = saved
    cases_df = pd.read_parquet(tmp / "data/line_a_v2_claude/research/daily" / AS_OF / "f6_cases.parquet")
    ok = [str(x) == "ok" for x in cases_df["status"]]
    rows = [json.loads(x) for x in (tmp / "led" / f"prod_research_{cr.MODEL}.jsonl").read_text().splitlines()]
    done = {t for t, o in zip(cases_df["ticker"], ok, strict=True) if o}
    wasted = sum(r["cost_usd"] for r in rows if (r.get("meta") or {}).get("ticker") and r["meta"]["ticker"] not in done)
    out = {"n_ok": s["n_ok"], "slots": ok, "spent": s["day_spent_usd"], "read_share": s["usage"]["total"]["read_share"], "wasted": wasted, "secs": clock.now - t0,
           "stop": s["cap_stop"] or "", "stopped": s["stopped"] or "", "breach": s["breach"], "ratio_min": s["usage"]["bytes_per_token"]["min"]}
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--seq", type=Path, default=Path("/home/lenovo/c3_scratch/judge_u23/prod_seq.pkl"))
    ap.add_argument("--tmp", type=Path, default=Path("/home/lenovo/c3_scratch/u23_sim_tmp"))
    ap.add_argument("--workers", type=int, default=cr.WORKERS)
    ap.add_argument("--brain", action="store_true", help="marker 开大脑，研究少 0.04 美元")
    a = ap.parse_args()
    global BRAIN
    BRAIN = a.brain
    socket.socket.connect = _forbid
    socket.create_connection = _forbid
    httpx.post = _forbid
    a.tmp.mkdir(parents=True, exist_ok=True)
    seq = pickle.load(a.seq.open("rb"))
    full = [c for c in seq.values() if all(r in c for r in ROLES)]
    cfg = yaml.safe_load(cr.BUDGET_YAML.read_text(encoding="utf-8"))
    cr.WORKERS = a.workers
    print(f"full cases {len(full)}, trials {a.n}, workers {a.workers}", flush=True)
    for name, est, f, mo in (("f=1.0（判定口径）", max, 1.0, MO), ("f=1.0 均值估计", st.mean, 1.0, MO), ("f=1.0 不做准入", lambda d: 0.0, 1.0, MO),
                             ("f=0.8", max, .8, MO), ("f=0.8 均值估计", st.mean, .8, MO), ("f=0.8 不做准入", lambda d: 0.0, .8, MO),
                             ("f=0.6", max, .6, MO), ("f=0.49（HCL 32.3%）", max, .49, MO), ("f=0.49 均值估计", st.mean, .49, MO), ("f=0.49 不做准入", lambda d: 0.0, .49, MO),
                             ("f=0.28（18.5%）", max, .28, MO), ("f=1.0 m_o+30%", max, 1.0, MO * 1.3)):
        cr.ADMIT_EST = est
        rnd = random.Random(20261107)
        res = [trial(rnd.sample(full, 5), f, mo, cfg, a.tmp) for _ in range(a.n)]
        slots = [round(sum(r["slots"][i] for r in res) / a.n, 2) for i in range(5)]
        print(json.dumps({"name": name, "read_share": round(st.mean(r["read_share"] or 0 for r in res), 3), "spent_mean": round(st.mean(r["spent"] for r in res), 3),
                          "spent_max": max(r["spent"] for r in res), "n_ok": dict(sorted(collections.Counter(r["n_ok"] for r in res).items())),
                          "mean_ok": round(st.mean(r["n_ok"] for r in res), 2), "slot_ok": slots, "wasted_mean": round(st.mean(r["wasted"] for r in res), 4),
                          "wasted_max": round(max(r["wasted"] for r in res), 4), "min_p50": round(st.median(r["secs"] for r in res) / 60, 1),
                          "min_max": round(max(r["secs"] for r in res) / 60, 1), "wall_stop": sum("wall" in r["stopped"] for r in res),
                          "deadline_stop": sum("截止" in r["stop"] for r in res), "admit_stop": sum("开新案例" in r["stop"] for r in res),
                          "cap_stop": sum("日上限" in r["stop"] for r in res), "breach": sum(r["breach"] is not None for r in res)}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
