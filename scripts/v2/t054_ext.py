"""scripts/v2/t054_ext.py — T-054 外部参照臂（U16）：RC = Claude Sonnet 5.5，RG = GLM-5.3-Flash，RGX = GLM-5.3-FlashX，
在留出集 8 上跑 A1（与 R 臂同一条路径：slices.run_slice 单次调用、v3.1、无代码辅助），给本机 2B / 9B 提供强参照。

预登记：qm-t035 `docs/work/tasks/T-054.md` 的"RC / RG 参照臂预登记"一节（先于任何留出集 8 结果提交）。

子命令
  plan    生成留出集 8：新种子抽时点（与已有评测集、蒸馏数据不重叠）、案例池与固定顺序、重叠核查。只读数据，不调用模型。
  run     批跑。--mode pilot：每臂最多 --pilot-cases 个案例（默认 2），不按节奏；--mode full：要 --approval（主控确认试跑费用
          后的说明），按预算节奏跑到软上限 / 案例池跑完 / 截止时间。每跑完一案追加 results.jsonl 并记费用；中断后重跑时
          已完成的案例跳过（断点续跑）。
  status  只读汇总：各臂完成数、费用 / tokens、节奏进度。

安全：
- 只发公开材料：A1 证据都是公开数据（财报、公告、事件），每次发送前 ExternalLLM 过 assert_public；不读个人持仓库。
- 预算：每次调用经 ProviderBudget（configs/v2/llm_budget.yaml）占额 + 结算，超限拒绝（BudgetExceededError → 该臂立即停）；
  另有本脚本的软上限（Claude 75 美元，留 5 美元余量；GLM 各包的 99%）。
- 真实调用之前检查状态机里 U12 已 completed（U12 通过验收之前 0 次真实调用）。
- 密钥只经 quantmind.v2.llm_keys 在发送那一刻读，不打印。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

BJ = timezone(timedelta(hours=8))
DATA = Path("/home/lenovo/projects/quantmind/data")
LAKE = DATA / "lake"
LAKE_PIT = DATA / "lake_pit"
# 预登记的 lake_pit 快照：2026-10-22（manifest.json 的 sha256）。U15 以后可能把 data/lake_pit 指针切到新快照
# （第一次切换时原目录整体改名为 lake_pit_snapshots/20261022/），所以每案都按 sha256 找这一份，找不到就全部停。
LAKE_PIT_SNAPSHOT, LAKE_PIT_MANIFEST_SHA256 = "20261022", "4f09e721594d5ec2f95af242198a273be2d60ac3de229cc622c57d2d2a0340eb"


class SnapshotError(RuntimeError):
    """登记的 lake_pit 快照找不到或内容变了：证据口径会变，全部停。"""


class SnapshotMovedError(SnapshotError):
    """一案进行中 lake_pit 指针被切换过：这一案前后可能读到两份快照。不写这一案、不记完成，全部停；重启后这一案按登记快照重跑。"""


def snapshot_state(pit: Path, data: Path | None = None) -> dict:
    """一案开始 / 结束时 lake_pit 的状态：pit 解析到的真实路径、它的 manifest sha256、指针日志的大小。
    U15 Judge 跟进：pinned_lake_pit() 在第一次切换前返回的就是 data/lake_pit 本身（10-22 真实目录没有别的路径），
    ResearchTools / pit_versions 每次按路径重新打开文件，中途切换会让后半段读到新快照，事后只看记录里的常量看不出来。
    所以每案结束再核对一次：真实路径、manifest、指针日志（切过去又切回来也算）任何一项变了就是这一案混了口径。
    pit 已经解析到 lake_pit_snapshots/<日期>/（第一次切换之后）时，指针怎么切都动不了这个路径，不看指针日志（只会误报）。"""
    data = DATA if data is None else data
    m, lg = pit / "manifest.json", data / "lake_pit_snapshots" / "_pointer_log.jsonl"
    import hashlib
    real = os.path.realpath(pit)
    fixed = Path(real).parent.name == "lake_pit_snapshots"
    return {"resolved": real, "manifest_sha256": hashlib.sha256(m.read_bytes()).hexdigest() if m.is_file() else None,
            "pointer_log_bytes": None if fixed else (lg.stat().st_size if lg.is_file() else 0)}


def pinned_lake_pit(data: Path = DATA) -> Path:
    import hashlib
    for p in (data / "lake_pit_snapshots" / LAKE_PIT_SNAPSHOT, data / "lake_pit"):
        m = p / "manifest.json"
        if m.is_file() and hashlib.sha256(m.read_bytes()).hexdigest() == LAKE_PIT_MANIFEST_SHA256:
            return p.resolve()
    raise SnapshotError(f"找不到登记的 lake_pit 快照 {LAKE_PIT_SNAPSHOT}（manifest sha256 {LAKE_PIT_MANIFEST_SHA256[:12]}…）")
EVAL = DATA / "line_a_v2" / "eval"
DISTILL_CASES = DATA / "line_a_v2" / "p4" / "t054_distill" / "cases.parquet"
OUT = DATA / "line_a_v2" / "v2" / "u16_t054"
CHECKPOINT = Path("/home/lenovo/projects/qmv2-integration/state/refactor_checkpoint.json")

# 留出集 8（U16 预登记）：新种子；时点从 2023-01-03～2026-09-30 的交易日里抽 30 个（离任何已有评测集时点 ≥ 7 天、
# 不是蒸馏数据的时点），每个时点 40 个案例（主板 24 / 创业板 10 / 科创板 6），共 1,200 个；按固定随机顺序跑，
# 预算决定各臂实际跑到第几个（前缀）。
SET_NAME, SEED, N_DATES, PER_DATE = "holdout8", 20261115, 30, 40
DATE_LO, DATE_HI, MIN_GAP_DAYS = "20230103", "20260930", 7
# 已有评测集的时点（脚本里登记过的 + eval/ 目录里扫到的，两者取并集）
KNOWN_SET_DATES = [
    "2023-05-10", "2023-09-10", "2023-11-10", "2024-04-10",                 # A1 v1 开发集（run_eval_a1.py）
    "2024-05-10", "2024-09-10", "2024-11-11", "2025-05-12",                 # 留出集 1（run_x7_x8.py / run_x10.py）
    "2025-09-10", "2025-11-10", "2026-05-11", "2026-09-10",                 # 留出集 2（run_t051.py）
    "2023-03-10", "2025-01-10", "2025-04-10", "2026-03-10",                 # 留出集 3
    "2023-07-10", "2024-07-10", "2025-03-10", "2026-01-12",                 # 留出集 4（run_t054.py）
    "2022-09-09", "2023-12-11", "2025-06-10",                               # T-054 蒸馏开发集
    "2023-10-18", "2024-12-16", "2025-07-15", "2026-09-21",                 # 留出集 5
    "2023-11-16", "2024-10-17", "2025-08-14", "2026-08-18",                 # 留出集 6
    "2024-02-22", "2024-06-19", "2025-11-19", "2026-05-21"]                 # 留出集 7


@dataclass
class Arm:
    name: str
    provider: str
    model: str
    key_env: str
    unit: str                    # usd / tokens
    soft_cap: float              # 本脚本的软上限（硬上限在 ProviderBudget）
    deadline: str                # 节奏截止（北京时间）
    est_case: float              # 每案初始估计（预登记的估算，跑起来后用实测替换）
    effort: str | None = None
    max_cases: int | None = None  # 案例数上限（含试跑；None = 只由预算决定）


# RC 的案例数上限 1,020 = 预登记写的 RC 区间上界（T-054.md，qm-t035 07eab7b）。试跑实测每案约 0.072 美元，只按预算会跑到约 1,040 案，
# 超出预登记的范围；主控 11-01 决定写死 1,020（约 73.4 美元），不改预登记。
RC_MAX_CASES = 1020
ARMS = {
    "RC": Arm("RC", "claude", "claude-sonnet-5-5", "CLAUDE_API_KEY", "usd", 75.0, "2026-11-13T00:00:00+08:00", 0.114, "high",
              max_cases=RC_MAX_CASES),
    "RG": Arm("RG", "glm", "glm-5.3-flash", "GLM_API_KEY", "tokens", 15_000_000 * 0.99, "2026-11-28T00:00:00+08:00", 18_750),
    "RGX": Arm("RGX", "glm", "glm-5.3-flashx", "GLM_API_KEY", "tokens", 3_000_000 * 0.99, "2026-11-28T00:00:00+08:00", 18_750),
}
MAX_CONSEC_ERRORS = 3


# ============================================================================ 留出集 8
def ymd(x: Any) -> str:
    """任意日期写法（YYYYMMDD、YYYY-MM-DD、Timestamp、datetime）→ YYYYMMDD。"""
    import pandas as pd
    return pd.Timestamp(str(x)).strftime("%Y%m%d")


def existing_dates(eval_dir: Path = EVAL, distill: Path | None = DISTILL_CASES) -> tuple[set[str], set[str]]:
    """(已有评测集时点, 蒸馏数据时点)，YYYYMMDD。"""
    ev = {ymd(d) for d in KNOWN_SET_DATES}
    for p in sorted(eval_dir.glob("*/cases.json")) if eval_dir.exists() else []:
        ev |= {ymd(c["as_of"]) for c in json.loads(p.read_text(encoding="utf-8"))}
    for p in sorted(eval_dir.glob("*/results.jsonl")) if eval_dir.exists() else []:
        for x in p.read_text(encoding="utf-8").splitlines():
            if x.strip():
                a = json.loads(x).get("as_of")
                if a:
                    ev.add(ymd(a))
    dist: set[str] = set()
    if distill is not None and distill.exists():
        import pandas as pd
        dist = {ymd(x) for x in pd.read_parquet(distill, columns=["as_of"])["as_of"]}
    return ev, dist


def choose_dates(trade_days: list[str], set_dates: set[str], distill_dates: set[str], n: int = N_DATES, seed: int = SEED,
                 lo: str = DATE_LO, hi: str = DATE_HI, min_gap: int = MIN_GAP_DAYS) -> list[str]:
    """从 [lo, hi] 的交易日里按种子抽 n 个：离任何已有评测集时点 ≥ min_gap 天、不是蒸馏数据的时点、彼此也 ≥ min_gap 天。"""
    import numpy as np
    ref = [datetime.strptime(d, "%Y%m%d") for d in sorted(set_dates)]
    cand = []
    for d in sorted(trade_days):
        if not (lo <= d <= hi) or d in distill_dates or d in set_dates:
            continue
        t = datetime.strptime(d, "%Y%m%d")
        if all(abs((t - r).days) >= min_gap for r in ref):
            cand.append(d)
    rng = np.random.default_rng(seed)
    picked: list[str] = []
    for i in rng.permutation(len(cand)):
        t = datetime.strptime(cand[i], "%Y%m%d")
        if all(abs((t - datetime.strptime(p, "%Y%m%d")).days) >= min_gap for p in picked):
            picked.append(cand[i])
        if len(picked) == n:
            break
    if len(picked) < n:
        raise RuntimeError(f"可选交易日不够：要 {n} 个，只有 {len(picked)} 个")
    return sorted(picked)


def build_plan(lake: Path = LAKE, out: Path = OUT, eval_dir: Path = EVAL, distill: Path | None = DISTILL_CASES) -> dict:
    import numpy as np
    import pandas as pd

    from quantmind.line_a.harness.evalset import sample_cases
    cal = pd.read_parquet(lake / "trade_cal_sse.parquet")
    open_col = "is_open" if "is_open" in cal.columns else None
    days = sorted({ymd(x) for x in (cal[cal[open_col].astype(int) == 1] if open_col else cal)["cal_date"]})
    ev, dist = existing_dates(eval_dir, distill)
    dates = choose_dates(days, ev, dist)
    as_ofs = [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in dates]
    cases = sample_cases(lake, as_ofs, per_date=PER_DATE, seed=SEED)
    order = np.random.default_rng(SEED + 1).permutation(len(cases))
    cases = cases.assign(order=order).sort_values("order").reset_index(drop=True)
    # 重叠核查
    prior_ids, prior_pairs = set(), set()
    for p in sorted(eval_dir.glob("*/cases.json")) if eval_dir.exists() else []:
        for c in json.loads(p.read_text(encoding="utf-8")):
            prior_ids.add(c["case_id"])
            prior_pairs.add((ymd(c["as_of"]), c["ticker"]))
    near_distill = 0
    if distill is not None and distill.exists():
        dd = pd.read_parquet(distill, columns=["as_of", "ticker"])
        by_t: dict[str, list[datetime]] = {}
        for r in dd.itertuples():
            by_t.setdefault(r.ticker, []).append(datetime.strptime(ymd(r.as_of), "%Y%m%d"))
        for r in cases.itertuples():
            t = datetime.strptime(r.as_of, "%Y%m%d")
            near_distill += any(abs((t - x).days) <= 120 for x in by_t.get(r.ticker, []))
    sb = sorted(lake.glob("stock_basic_full_merged_2*.parquet"))[-1]
    plan = {"set": SET_NAME, "seed": SEED, "as_ofs": as_ofs, "per_date": PER_DATE, "n_cases": int(len(cases)),
            "boards": {k: int(v) for k, v in cases["board"].value_counts().items()},
            "stock_basic": sb.name, "trade_cal": "trade_cal_sse.parquet",
            "overlap": {"case_id_with_prior_eval_sets": len(prior_ids & set(cases["case_id"])),
                        "as_of_ticker_with_prior_eval_sets": len(prior_pairs & {(r.as_of, r.ticker) for r in cases.itertuples()}),
                        "as_of_with_prior_set_dates": len(set(dates) & ev), "as_of_with_distill_dates": len(set(dates) & dist),
                        "min_days_to_prior_set_date": min(min(abs((datetime.strptime(d, "%Y%m%d") - datetime.strptime(e, "%Y%m%d")).days)
                                                              for e in ev) for d in dates),
                        "cases_same_ticker_within_120d_of_distill": int(near_distill)},
            "n_prior_set_dates": len(ev), "n_distill_dates": len(dist),
            "built_utc": datetime.now(UTC).isoformat(timespec="seconds")}
    d = out / SET_NAME
    d.mkdir(parents=True, exist_ok=True)
    (d / "cases.json").write_text(cases.to_json(orient="records", force_ascii=False), encoding="utf-8")
    (d / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return plan


def load_cases(out: Path | None = None) -> list[dict]:
    p = (out or OUT) / SET_NAME / "cases.json"
    if not p.exists():
        raise FileNotFoundError(f"{p} 不存在：先跑 plan")
    return sorted(json.loads(p.read_text(encoding="utf-8")), key=lambda c: c["order"])


# ============================================================================ 逐案记录（与 run_t054.py 同口径）
def case_record(c: dict, r: dict, secs: float, gold: list[dict]) -> dict:
    """与 scripts/line_a/run_t054.py 主循环里的逐案记录逐字段相同（tests/v2/test_t054_ext.py 用 run_t054.py 的原文核对）。"""
    from quantmind.line_a.harness.evalset import score_a1
    s = score_a1(r["output"], r["checks"], gold, r["status"])
    own = set((r.get("render") or {}).get("code_owned", []))
    mc = [x for x in r["checks"] if x["local_id"] not in own]
    return {"case_id": c["case_id"], "as_of": c["as_of"], "ticker": c["ticker"], "status": r["status"],
            "cost_rmb": r["cost_rmb"], "secs": round(secs, 1), **s, "repair": r.get("repair"),
            "n_model_claims": len(mc),
            "model_problem_share": sum(x["status"] in ("mismatch", "missing_evidence") for x in mc) / max(1, len(mc)),
            "render": {k: (len(v) if isinstance(v, list) else v) for k, v in (r.get("render") or {}).items()},
            "errors": r.get("errors", [])[:3], "path": r.get("path")}


def is_error(r: dict) -> bool:
    """出错（没有得到模型的有效回答：网络、服务端报错、私密标记命中等）；与弃答（回答不合格 / 超长）分开计（预登记变更 (d)）。"""
    return str(r.get("status", "")).startswith("error")


def summarize(rows: list[dict], arm: Arm) -> dict:
    """与 run_t054.py 的 summary 同口径，另加费用 / tokens、withheld 单列、出错与弃答分开计数。"""
    ok = [r for r in rows if not r.get("abstained")]
    n = max(1, len(ok))
    wh = [r for r in rows if r.get("n_withheld", 0) > 0]
    errs = [r for r in rows if is_error(r)]
    no_err = [r for r in rows if not is_error(r)]
    return {"arm": arm.name, "set": SET_NAME, "aids": [], "model": arm.model, "provider": arm.provider,
            "n_cases": len(rows), "n_ok": len(ok), "abstain_rate": 1 - len(ok) / max(1, len(rows)),
            "mean_recall": sum(r["recall"] for r in ok) / n,
            "mean_verified_share": sum(r["verified_share"] for r in ok) / n,
            "mean_problem_share": sum(r["problem_share"] for r in ok) / n,
            "repair_used": sum(bool((r.get("repair") or {}).get("used")) for r in rows),
            "mean_n_claims": sum(r.get("n_claims", 0) for r in ok) / n,
            "mean_n_model_claims": sum(r.get("n_model_claims", 0) for r in ok) / n,
            "mean_model_problem_share": sum(r.get("model_problem_share", r.get("problem_share", 0)) for r in ok) / n,
            "secs_mean": sum(r["secs"] for r in rows) / max(1, len(rows)),
            "cost_usd_total": sum(r.get("cost_usd", 0.0) for r in rows), "tokens_total": sum(r.get("tokens", 0) for r in rows),
            "withheld": {"cases": len(wh), "problem_claims_in_those_cases":
                         sum(round(r.get("problem_share", 0) * r.get("n_claims", 0)) for r in wh)},
            "n_error": len(errs), "n_abstain": sum(bool(r.get("abstained")) and not is_error(r) for r in rows),
            "excluding_errors": {"n_cases": len(no_err),
                                 "abstain_rate": sum(bool(r.get("abstained")) for r in no_err) / max(1, len(no_err)),
                                 "mean_recall": sum(r["recall"] for r in no_err if not r.get("abstained"))
                                 / max(1, sum(not r.get("abstained") for r in no_err))},
            "seed": SEED, "pit_versions": True}


# ============================================================================ 节奏与停止
def target(arm: Arm, start: datetime, now: datetime) -> float:
    """线性节奏：从 start 到 deadline 匀速用到软上限。"""
    end = datetime.fromisoformat(arm.deadline)
    frac = (now - start).total_seconds() / max(1.0, (end - start).total_seconds())
    return arm.soft_cap * min(1.0, max(0.0, frac))


@dataclass
class ArmState:
    arm: Arm
    done: set = field(default_factory=set)
    costs: list = field(default_factory=list)          # 每案实际（美元或 tokens）
    consec_errors: int = 0
    stopped: str | None = None
    ran: int = 0

    def est(self) -> float:
        recent = self.costs[-20:]
        return max(recent) if recent else self.arm.est_case


@dataclass
class Runner:
    """调度：每轮按臂的顺序各跑一个下一案（若该臂没停、没超前于节奏）。依赖都可注入，测试不碰网络。"""
    arms: list[Arm]
    cases: list[dict]
    out: Path
    used_fn: Callable[[Arm], float]                     # 该臂计费口径下的已用（Claude：窗口内总花费；GLM：该包已用 tokens）
    run_case_fn: Callable[[Arm, dict], dict]            # 返回逐案记录（含 cost_usd / tokens）；超限抛 BudgetExceededError
    mode: str = "pilot"
    pilot_cases: int = 2
    start: datetime | None = None
    now_fn: Callable[[], datetime] = lambda: datetime.now(BJ)
    sleep_fn: Callable[[float], None] = time.sleep
    log: Callable[[str], None] = lambda s: print(s, flush=True)
    max_sleep_s: float = 1800.0
    stop_fn: Callable[[], bool] = lambda: False         # 优雅停止：STOP 文件或 SIGTERM；只在两案之间检查，在途的一案跑完再退

    def __post_init__(self):
        self.state = {a.name: ArmState(a) for a in self.arms}
        for a in self.arms:
            p = self.out / f"t054_{a.name}_{SET_NAME}" / "results.jsonl"
            if p.exists():
                for x in p.read_text(encoding="utf-8").splitlines():
                    if x.strip():
                        rec = json.loads(x)
                        st = self.state[a.name]
                        st.done.add(rec["case_id"])
                        st.costs.append(rec.get("cost_usd", 0.0) if a.unit == "usd" else rec.get("tokens", 0))

    def _next(self, st: ArmState) -> dict | None:
        return next((c for c in self.cases if c["case_id"] not in st.done), None)

    def _due(self, st: ArmState, now: datetime) -> float:
        """还要等多少秒才轮到这个臂（0 = 现在就能跑）。"""
        if self.mode == "pilot":
            return 0.0
        used = self.used_fn(st.arm)
        allowed = target(st.arm, self.start, now) + 2 * st.est()      # 允许超前两案
        if used <= allowed:
            return 0.0
        end = datetime.fromisoformat(st.arm.deadline)
        span = (end - self.start).total_seconds()
        t_ok = self.start + timedelta(seconds=span * min(1.0, (used - 2 * st.est()) / st.arm.soft_cap))
        return max(1.0, (t_ok - now).total_seconds())

    def save_state(self) -> None:
        """各臂进度（健康检查读）：完成数、是否已停与原因。只有进度，没有指标。"""
        self.out.mkdir(parents=True, exist_ok=True)
        st = {"updated": datetime.now(BJ).isoformat(timespec="seconds"), "mode": self.mode,
              "arms": {k: {"done": len(s.done), "ran": s.ran, "stopped": s.stopped} for k, s in self.state.items()}}
        tmp = self.out / ".runner_state.json.tmp"
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.out / "runner_state.json")

    def _write(self, arm: Arm, rec: dict) -> None:
        d = self.out / f"t054_{arm.name}_{SET_NAME}"
        d.mkdir(parents=True, exist_ok=True)
        with (d / "results.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str) + "\n")
            f.flush()

    def step(self, st: ArmState) -> None:
        """跑这个臂的下一案（调用前已判定该跑）。"""
        from quantmind.line_a.harness.llm import BudgetExceededError, TLSInterceptionError
        a = st.arm
        if a.max_cases is not None and len(st.done) >= a.max_cases:      # 已完成（含试跑）达到上限就停
            st.stopped = f"案例数上限 {a.max_cases}（预登记区间上界）"
            return
        c = self._next(st)
        if c is None:
            st.stopped = "案例池跑完"
            return
        used = self.used_fn(a)
        if used + st.est() > a.soft_cap:
            st.stopped = f"软上限：已用 {used:.4f} + 下一案估计 {st.est():.4f} > {a.soft_cap}"
            return
        try:
            rec = self.run_case_fn(a, c)
        except BudgetExceededError as e:
            st.stopped = f"硬预算拒绝：{e}"
            return
        except TLSInterceptionError as e:
            for s in self.state.values():
                s.stopped = s.stopped or f"证书校验失败，全部停止：{e}"
            return
        except SnapshotError as e:
            for s in self.state.values():
                s.stopped = s.stopped or f"lake_pit 快照不对，全部停止：{e}"
            return
        self._write(a, rec)
        st.done.add(c["case_id"])
        st.ran += 1
        st.costs.append(rec.get("cost_usd", 0.0) if a.unit == "usd" else rec.get("tokens", 0))
        st.consec_errors = st.consec_errors + 1 if str(rec.get("status", "")).startswith("error") else 0
        # 逐案日志只有费用、tokens、耗时（U16 Judge N6：不打印 recall / status 等指标）
        self.log(json.dumps({"arm": a.name, "case_id": c["case_id"], "cost_usd": rec.get("cost_usd"), "tokens": rec.get("tokens"),
                             "secs": rec.get("secs"), "used_after": round(self.used_fn(a), 6)}, ensure_ascii=False))
        if st.consec_errors >= MAX_CONSEC_ERRORS:
            st.stopped = f"连续 {MAX_CONSEC_ERRORS} 案出错"

    def run(self) -> dict:
        if self.mode == "full" and self.start is None:
            raise ValueError("full 模式要有节奏起点 start")
        while True:
            live = [s for s in self.state.values() if not s.stopped]
            if live and self.stop_fn():
                for s in live:
                    s.stopped = "收到停止请求（两案之间退出，没有在途调用）"
                live = []
            now = self.now_fn()
            for s in live:
                if self.mode == "pilot" and len(s.done) >= self.pilot_cases:   # 试跑 = 固定顺序里的前 N 案（重跑不再多跑）
                    s.stopped = f"试跑 {self.pilot_cases} 案完成"
                elif self.mode == "full" and now >= datetime.fromisoformat(s.arm.deadline):
                    s.stopped = "到节奏截止时间"
            live = [s for s in self.state.values() if not s.stopped]
            if not live:
                break
            waits = {s.arm.name: self._due(s, now) for s in live}
            ran = False
            for s in live:
                if self.stop_fn():
                    break                                           # 下一轮开头统一标记停止
                if waits[s.arm.name] == 0.0 and not s.stopped:
                    self.step(s)
                    self.save_state()
                    ran = True
            if not ran and not self.stop_fn():
                w = min(min(waits.values()), self.max_sleep_s)
                self.log(f"节奏：各臂都超前，等 {w:.0f} 秒（{', '.join(f'{k} {v:.0f}s' for k, v in waits.items())}）")
                self.sleep_fn(w)
        self.save_state()
        return {k: {"stopped": s.stopped, "ran": s.ran, "done": len(s.done)} for k, s in self.state.items()}


# ============================================================================ 真实运行
def u12_completed(path: Path = CHECKPOINT) -> bool:
    d = json.loads(path.read_text(encoding="utf-8"))
    for e in d.get("epics", []):
        for ph in e.get("phases", []):
            for t in ph.get("tasks", []):
                if t.get("id") == "U12":
                    return t.get("status") == "completed"
    return False


def real_parts(lake: Path, out: Path, *, ledger_dir: Path | None = None, key_fn_for: Callable[[str], Any] | None = None):
    """真实运行用的 used_fn / run_case_fn（读密钥、联网）。ledger_dir / key_fn_for 只给离线演练用（临时账本、假密钥）。"""
    import yaml

    from quantmind.line_a.harness import slices
    from quantmind.line_a.harness.evalset import gold_facts_a1
    from quantmind.line_a.harness.llm import ExternalLLM, ProviderBudget
    from quantmind.line_a.harness.tools_more import ResearchTools
    from quantmind.v2 import llm_keys
    cfg = yaml.safe_load((REPO / "configs/v2/llm_budget.yaml").read_text(encoding="utf-8"))
    if ledger_dir is not None:
        cfg["ledger_dir"] = str(ledger_dir)
    key_fn_for = key_fn_for or llm_keys.key_fn

    def guard() -> ProviderBudget:
        return ProviderBudget(cfg)

    def used(arm: Arm) -> float:
        g = guard()
        return g.claude_spent() if arm.provider == "claude" else float(g.glm_used(arm.model))

    def run_case(arm: Arm, c: dict) -> dict:
        d = out / f"t054_{arm.name}_{SET_NAME}"
        llm = ExternalLLM(model=arm.model, provider=arm.provider, effort=arm.effort,
                          ledger=Path(cfg["ledger_dir"]) / f"u16_{arm.name}.jsonl", cache_dir=d / "_llm_cache",
                          key_fn=key_fn_for(arm.key_env), guard=guard(), timeout_s=900.0, max_retries=4)
        pit = pinned_lake_pit()                     # 每案核对：仍是登记的 10-22 快照（找不到抛 SnapshotError，全部停）
        pit_state = snapshot_state(pit)
        if pit_state["manifest_sha256"] != LAKE_PIT_MANIFEST_SHA256:   # 核对 sha 与取状态之间切了指针：开始时就已不是登记的那份
            raise SnapshotMovedError(f"{c['case_id']}：开始时 lake_pit 已不是登记的 {LAKE_PIT_SNAPSHOT}（{pit_state}）")
        before = used(arm)
        t0 = time.time()
        raw: dict = {}
        try:
            r = slices.run_slice(llm, ResearchTools(lake, c["as_of"], pit_versions=True, lake_pit=pit), c["ticker"], "A1",
                                 d / "runs", single=True, v3=True, structured_a1=True, aids=frozenset(), raw_out=raw)
        except Exception as e:  # noqa: BLE001  其他错误（含私密标记命中：没有发出）记为该案出错，与 run_t054 相同
            from quantmind.line_a.harness.llm import BudgetExceededError, TLSInterceptionError
            if isinstance(e, BudgetExceededError | TLSInterceptionError):
                raise
            r = {"output": None, "checks": [], "status": f"error: {type(e).__name__}", "cost_rmb": 0.0,
                 "errors": [str(e)[:300]], "steps": []}
        moved = snapshot_state(pit)
        if moved != pit_state:                      # 案中途切过指针：这一案作废（不写、不记完成），全部停
            raise SnapshotMovedError(f"{c['case_id']}：lake_pit 在本案进行中变了 {pit_state} → {moved}")
        rec = case_record(c, r, time.time() - t0, gold_facts_a1(lake, c["ticker"], c["as_of"]))
        delta = used(arm) - before
        from quantmind.line_a.harness.llm import _sha, canonical
        rec.update({"arm": arm.name, "provider": arm.provider, "model": arm.model, "pit_versions": True,
                    "lake_pit": LAKE_PIT_SNAPSHOT,
                    # 证据包指纹（预登记变更 (c)：配对只用两臂证据完全相同的案例）
                    "evidence_sha256": _sha(canonical(r.get("evidence") or {})) if r.get("evidence") is not None else None,
                    "cost_usd": round(delta, 6) if arm.unit == "usd" else 0.0, "tokens": int(delta) if arm.unit == "tokens" else 0,
                    "n_withheld": sum(len(v.get("withheld", [])) for v in raw.values() if isinstance(v, dict))})
        return rec
    return used, run_case


def _single_instance(out: Path):
    import fcntl
    out.mkdir(parents=True, exist_ok=True)
    fh = open(out / ".runner.lock", "w")  # noqa: SIM115  进程结束时自动释放
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("另一个 t054_ext run 正在运行（同一输出目录），退出") from None
    return fh


PILOT_MAX = 5                    # 试跑每臂最多几案不用确认说明（U16 Judge N2：防止用 pilot 绕过 approval 与节奏）
STOP_FILE = "STOP"               # 输出目录下有这个文件就在两案之间停（t054_ext_batch.sh stop 写它）


def progress(out: Path | None = None) -> dict:
    """只读进度（不含任何指标）：各臂完成数、出错数、费用 / tokens 合计，加 runner_state.json。"""
    out = out or OUT
    arms = {}
    for arm in ARMS.values():
        p = out / f"t054_{arm.name}_{SET_NAME}" / "results.jsonl"
        rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []
        arms[arm.name] = {"done": len(rows), "n_error": sum(is_error(r) for r in rows),
                          "cost_usd": round(sum(r.get("cost_usd", 0.0) for r in rows), 6), "tokens": sum(r.get("tokens", 0) for r in rows),
                          "max_cases": arm.max_cases}
    st = out / "runner_state.json"
    return {"arms": arms, "runner_state": json.loads(st.read_text(encoding="utf-8")) if st.exists() else None,
            "stop_file": (out / STOP_FILE).exists()}


def _code_version() -> dict:
    import hashlib
    import subprocess
    try:
        head = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        head = ""
    return {"git": head, **{p: hashlib.sha256((REPO / p).read_bytes()).hexdigest()[:16]
                            for p in ("scripts/v2/t054_ext.py", "quantmind/line_a/harness/llm.py", "configs/v2/llm_budget.yaml")}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan")
    r = sub.add_parser("run")
    r.add_argument("--arms", default="RC,RG,RGX")
    r.add_argument("--mode", choices=["pilot", "full"], default="pilot")
    r.add_argument("--pilot-cases", type=int, default=2)
    r.add_argument("--approval", default="")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.cmd == "plan":
        print(json.dumps(build_plan(), ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "status":                       # 只有进度和费用，不打印召回等指标（批跑期间不看指标）
        print(json.dumps(progress(), ensure_ascii=False, indent=1))
        return 0
    cases = load_cases()
    arms = [ARMS[x] for x in a.arms.split(",") if x]
    if not u12_completed():
        raise SystemExit("状态机里 U12 还没有 completed：U12 通过验收之前不做任何真实调用")
    if a.mode == "full" and not a.approval.strip():
        raise SystemExit("full 模式要 --approval（主控确认试跑费用后才放量）")
    if a.mode == "pilot" and not 1 <= a.pilot_cases <= PILOT_MAX and not a.approval.strip():
        raise SystemExit(f"试跑每臂 1–{PILOT_MAX} 案；超过 {PILOT_MAX} 要 --approval")
    if (OUT / STOP_FILE).exists():
        raise SystemExit(f"{OUT / STOP_FILE} 存在（上次的停止请求）：确认后删掉再起（t054_ext_batch.sh 启动时会删）")
    lock = _single_instance(OUT)
    import signal
    stop_flag = {"v": False}

    def on_term(signum, frame):                 # systemctl stop / kill：两案之间退出，在途的一案跑完（不留最坏占额）
        stop_flag["v"] = True
        print(f"收到信号 {signum}：当前这一案跑完后退出", flush=True)
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    def stop_requested() -> bool:
        return stop_flag["v"] or (OUT / STOP_FILE).exists()

    def sleep_interruptibly(s: float) -> None:
        end = time.time() + s
        while time.time() < end and not stop_requested():
            time.sleep(min(5.0, max(0.0, end - time.time())))
    manifest = OUT / "runs_manifest.jsonl"
    start = None
    if a.mode == "full":
        pace = OUT / "pacing.json"
        if pace.exists():
            start = datetime.fromisoformat(json.loads(pace.read_text(encoding="utf-8"))["start"])
        else:
            start = datetime.now(BJ)
            pace.write_text(json.dumps({"start": start.isoformat(timespec="seconds"), "approval": a.approval}, ensure_ascii=False),
                            encoding="utf-8")
    with manifest.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"utc": datetime.now(UTC).isoformat(timespec="seconds"), "mode": a.mode, "arms": a.arms,
                            "pilot_cases": a.pilot_cases, "approval": a.approval, "start": start and start.isoformat(),
                            "code": _code_version()}, ensure_ascii=False) + "\n")
    used, run_case = real_parts(LAKE, OUT)
    res = Runner(arms, cases, OUT, used, run_case, mode=a.mode, pilot_cases=a.pilot_cases, start=start,
                 stop_fn=stop_requested, sleep_fn=sleep_interruptibly).run()
    for arm in arms:
        p = OUT / f"t054_{arm.name}_{SET_NAME}" / "results.jsonl"
        rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []
        (p.parent / "summary.json").write_text(json.dumps(summarize(rows, arm), ensure_ascii=False, indent=1), encoding="utf-8")
    print("RESULT", json.dumps(res, ensure_ascii=False), flush=True)
    lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
