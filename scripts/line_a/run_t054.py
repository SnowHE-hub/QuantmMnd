"""scripts/line_a/run_t054.py — T-054：本机小模型的代码辅助（S1–S4）与 DeepSeek 参照组（R），留出集 4 / 开发集.

- R：DeepSeek，v3.1 单次调用（生产默认）；
- S1：本机 9B，v3.1；S2：+ 紧凑证据视图；S3：+ 校验器反馈修复；S4：+ 代码预填事实表；
- S5：+ 数字归代码（render：必须覆盖的事实与同比由代码写入，金额写法按记录改正，计算器按公式求值），去掉 prefill；
- D2：2B 底座 + A1 适配器（本机 peft 服务，--model 指定），代码辅助用 --aids 指定。
用法：python scripts/line_a/run_t054.py --arm R|S1|S2|S3|S4|S5|D2 --set holdout4|holdout5|dev --lake <lake> --out <dir>
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

SETS = {"holdout4": (20261029, ["2023-07-10", "2024-07-10", "2025-03-10", "2026-01-12"]),
        "dev": (20261031, ["2022-09-09", "2023-12-11", "2025-06-10"]),       # 蒸馏开发集时点，用来选 D2 的代码辅助
        # 留出集 5（10-24 登记 S5 时新抽；S5 的设计看过留出集 4 上 S1–S3 的错误，所以不能再用留出集 4 判定）
        "holdout5": (20261101, ["2023-10-18", "2024-12-16", "2025-07-15", "2026-09-21"]),
        # 留出集 6（10-24 登记 S6 时新抽；S6 的设计看过留出集 5 上 S5 的覆盖面）
        "holdout6": (20261103, ["2023-11-16", "2024-10-17", "2025-08-14", "2026-08-18"]),
        # 留出集 7（10-26 登记 D2R2 时新抽；D2R2 的设计看过留出集 5 上 D2R 的错误）
        "holdout7": (20261107, ["2024-02-22", "2024-06-19", "2025-11-19", "2026-05-21"]),
        # 留出集 9（12-04 登记 D3 时新抽，120 个案例）：键清单由 scripts/line_a/t054_d3/holdout9.py 构造（抽样前去掉
        # 120 天内在训练数据里出现过的股票，所以不能用 sample_cases 重抽），这里直接读已提交的键清单
        "holdout9": (20261204, None)}
HOLDOUT9_KEYS = REPO / "docs/work/evidence/T-054/d3/holdout9_cases.json"
ARMS = {"R": ("deepseek", frozenset()), "S1": ("local", frozenset()), "S2": ("local", frozenset({"compact"})),
        "S3": ("local", frozenset({"compact", "repair"})), "S4": ("local", frozenset({"compact", "repair", "prefill"})),
        "S5": ("local", frozenset({"compact", "repair", "render"})),
        "S6": ("local", frozenset({"compact", "repair", "render", "topics"}))}   # S6：+ 按主题检查覆盖面（T-054，10-24 登记）


def main() -> None:
    from quantmind.line_a.harness import slices
    from quantmind.line_a.harness.evalset import gold_facts_a1, sample_cases, score_a1
    from quantmind.line_a.harness.llm import (
        LLM,
        BudgetExceededError,
        TLSInterceptionError,
        canonical,
    )
    from quantmind.line_a.harness.tools_more import ResearchTools
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True)
    ap.add_argument("--set", choices=list(SETS), default="holdout4")
    ap.add_argument("--lake", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--model", default="qwen3.5-9b-q4km")
    ap.add_argument("--url", default=None, help="本机后端地址（D2 用 2B 服务）")
    ap.add_argument("--aids", default=None, help="逗号分隔，覆盖该组默认的代码辅助")
    ap.add_argument("--limit", type=int, default=0)
    # T-054 D3 预登记补充 1（12-04，Judge P1-1 / P2-4）：缺省值就是原来的行为
    ap.add_argument("--budget-rmb", type=float, default=8.0, help="DeepSeek 臂本次进程的费用上限（续跑时传 8 − 已花）")
    ap.add_argument("--stop-after-consec-errors", type=int, default=0,
                    help="连续这么多个案例记为 error（没有拿到模型输出）就中止；0 = 不中止")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    seed, as_ofs = SETS[a.set]
    if a.set == "holdout9":
        import pandas as pd
        cases = pd.DataFrame(json.loads(HOLDOUT9_KEYS.read_text(encoding="utf-8")))
        as_ofs = sorted(set(cases["as_of"]))
    else:
        cases = sample_cases(a.lake, as_ofs, per_date=10, seed=seed)
    (a.out / "cases.json").write_text(cases.to_json(orient="records", force_ascii=False), encoding="utf-8")
    if a.limit:
        cases = cases.head(a.limit)
    backend, aids = ARMS.get(a.arm, ("local", frozenset()))
    if a.aids is not None:
        aids = frozenset(x for x in a.aids.split(",") if x)
    if backend == "local":
        from quantmind.line_a.harness import llm as llm_mod
        if a.url:
            # llm.LOCAL_URL 是导入时从环境变量读的常量，这里已经导入过，改环境变量不起作用（10-25 D2 评测因此连到
            # 默认的 8091 端口、ConnectError 退出，一个案例都没跑）；直接改模块里的地址
            llm_mod.LOCAL_URL = a.url
        print(f"local backend: {llm_mod.LOCAL_URL}", flush=True)
        llm = LLM(model=a.model, local=True, timeout_s=1800, ledger=a.out / "llm_ledger.jsonl", cache_dir=a.out / "_llm_cache")
        base_spec = slices.role_spec

        def slow_spec(*args, **kw):
            s = base_spec(*args, **kw)
            s.wall_clock_s, s.thinking = 1800.0, None
            s.max_tokens = 8192          # 本机输出上限（T-054 变更：补充轮会退化成重复输出、写满 32K，A1 正常输出约 3K）
            return s
        slices.role_spec = slow_spec
    else:
        llm = LLM(ledger=a.out / "llm_ledger.jsonl", cache_dir=a.out / "_llm_cache", budget_rmb=a.budget_rmb)
    res_path = a.out / "results.jsonl"
    done = {json.loads(x)["case_id"] for x in res_path.read_text(encoding="utf-8").splitlines() if x.strip()} \
        if res_path.exists() else set()
    consec_err = 0
    for _, c in cases.iterrows():
        if c["case_id"] in done:
            continue
        t0 = time.time()
        try:
            r = slices.run_slice(llm, ResearchTools(a.lake, c["as_of"]), c["ticker"], "A1", a.out / "runs", single=True,
                                 v3=True, structured_a1=True, aids=aids)
        except (BudgetExceededError, TLSInterceptionError) as e:
            print(f"stop: {type(e).__name__}: {e}", flush=True)
            break
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ in ("ConnectError", "ConnectTimeout") and llm.local:
                print(f"stop: local backend unreachable: {type(e).__name__}", flush=True)
                sys.exit(3)
            r = {"output": None, "checks": [], "status": f"error: {type(e).__name__}", "cost_rmb": 0.0,
                 "errors": [str(e)[:300]], "steps": []}
        s = score_a1(r["output"], r["checks"], gold_facts_a1(a.lake, c["ticker"], c["as_of"]), r["status"])
        own = set((r.get("render") or {}).get("code_owned", []))
        mc = [x for x in r["checks"] if x["local_id"] not in own]           # 只算模型自己写的声明（S5 判定用）
        rec = {"case_id": c["case_id"], "as_of": c["as_of"], "ticker": c["ticker"], "status": r["status"],
               "cost_rmb": r["cost_rmb"], "secs": round(time.time() - t0, 1), **s, "repair": r.get("repair"),
               "n_model_claims": len(mc),
               "model_problem_share": sum(x["status"] in ("mismatch", "missing_evidence") for x in mc) / max(1, len(mc)),
               "render": {k: (len(v) if isinstance(v, list) else v) for k, v in (r.get("render") or {}).items()},
               "errors": r.get("errors", [])[:3], "path": r.get("path")}
        with res_path.open("a", encoding="utf-8") as f:
            f.write(canonical(rec) + "\n")
        print(json.dumps({k: rec[k] for k in ("case_id", "status", "recall", "secs")}, ensure_ascii=False), flush=True)
        consec_err = consec_err + 1 if str(rec["status"]).startswith("error") else 0
        if a.stop_after_consec_errors and consec_err >= a.stop_after_consec_errors:
            print(f"stop: {consec_err} consecutive error cases (no model output): {rec['errors'][:1]}", flush=True)
            break
    rows = [json.loads(x) for x in res_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    ok = [r for r in rows if not r.get("abstained")]
    summ = {"arm": a.arm, "set": a.set, "aids": sorted(aids), "model": llm.model, "n_cases": len(rows), "n_ok": len(ok),
            "abstain_rate": 1 - len(ok) / max(1, len(rows)),
            "mean_recall": sum(r["recall"] for r in ok) / max(1, len(ok)),
            "mean_verified_share": sum(r["verified_share"] for r in ok) / max(1, len(ok)),
            "mean_problem_share": sum(r["problem_share"] for r in ok) / max(1, len(ok)),
            "repair_used": sum(bool((r.get("repair") or {}).get("used")) for r in rows),
            "mean_n_claims": sum(r.get("n_claims", 0) for r in ok) / max(1, len(ok)),
            "mean_n_model_claims": sum(r.get("n_model_claims", 0) for r in ok) / max(1, len(ok)),
            "mean_model_problem_share": sum(r.get("model_problem_share", r.get("problem_share", 0)) for r in ok) / max(1, len(ok)),
            "secs_mean": sum(r["secs"] for r in rows) / max(1, len(rows)), "cost_rmb_total": sum(r["cost_rmb"] for r in rows),
            "seed": seed, "as_ofs": as_ofs}
    (a.out / "summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=1), encoding="utf-8")
    print("SUMMARY", json.dumps(summ, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
