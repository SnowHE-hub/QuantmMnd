"""quantmind.v2.exits.expected — 评分百分位 → 历史 h 日超额收益的映射（换股规则 R7 估计预期增益与不确定性用）.

口径（这是历史估计，不是承诺）：
- 分数：≤ 2026-10-09（研究期冻结日）用 T-030 各折样本外预测（xgb / cat / tabm / seqfusion 四族当日 gauss-rank 平均，
  与 T-052 模拟盘的 ENS20 相同）；之后用每日运行的 f3_ens_20d（冻结模型包）。百分位 = 当日全部有分数股票里的排名（0–100）。
- 收益：与 api_analytics.forward 相同——T 日收盘出分数 → T+1 开盘（复权）买入 → 第 h 个交易日收盘（复权）卖出；
  入场日没有开盘价或成交量为 0（停牌）、开盘即涨停（按板块涨跌幅，不区分 ST）的不计；持有期内停牌沿用最后收盘。
- 超额 = 个股收益 − 同期所有可计股票的等权平均。
- 样本日每 step_td（= h）个交易日取一个，持有期互不重叠；每期每个十分位一个均值，标准误 = 期间标准差 / √期数。
- 时点：决策日 as_of 只用"出场日 ≤ as_of"的样本期（ExpectedMap 里过滤）。
已知偏差（如实写进每次估计的 caveats）：ENS 是看过这段样本外结果之后选定的（模型选择偏差）；冻结之后 5 个运行日的
前瞻 IC 平均 −0.02（总体规划第 1 节）。所以 R7 用"候选 − 持仓"差值的单侧下界，再扣双边成本、过门槛。
产物：data/line_a_v2/v2/exits/expected_map_<key>.parquet + .json（只写这个新目录，不覆盖已有文件）。
用法：PYTHONPATH=. python -m quantmind.v2.exits.expected build
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("/home/lenovo/projects/quantmind")
PREDS = ROOT / "data/gpu_v1/preds"
RUNS = ROOT / "data/line_a_v2/runs"
OUT_DIR = ROOT / "data/line_a_v2/v2/exits"
FAMILIES = ("xgb", "cat", "tabm", "seqfusion")          # = T-030 eval_primary.ENS_MEMBERS
FREEZE = pd.Timestamp("2026-10-09")                     # = quantmind.line_a.f8_books.FREEZE（研究期冻结日）
CAVEATS = ["历史估计，不是承诺", "ENS 是看过这段样本外结果之后选定的（模型选择偏差）",
           "冻结之后的前瞻 IC 未检测到为正（总体规划第 1 节）", "开盘涨停判断不区分 ST（按板块涨跌幅）"]


def pct_bin(pct: float, n_bins: int) -> int:
    """百分位（0–100]→ 十分位编号 0…n−1（0 = 最差）。"""
    return int(min(max(math.ceil(float(pct) / (100.0 / n_bins)) - 1, 0), n_bins - 1))


# ---------------------------------------------------------------------------- 读分数
def oos_dates(preds: Path = PREDS) -> list[pd.Timestamp]:
    import pyarrow.dataset as pds
    files = sorted((preds / f"{FAMILIES[0]}_20d").glob("fold_*.parquet"))
    if not files:
        return []
    s = pds.dataset([str(f) for f in files]).to_table(columns=["as_of"]).column("as_of").to_pandas()
    return sorted(pd.to_datetime(s).dt.normalize().unique())


def oos_ens(dates, preds: Path = PREDS) -> pd.DataFrame:
    """T-030 样本外四族排名平均（与 T-052 的 ENS20 相同），只读给定日期。返回 as_of / ticker / score。"""
    import pyarrow.dataset as pds

    from quantmind.research.gpu.ensemble import rank_average_frames
    want = [pd.Timestamp(d) for d in dates]
    frames = {}
    for fam in FAMILIES:
        files = sorted((preds / f"{fam}_20d").glob("fold_*.parquet"))
        if not files:
            raise FileNotFoundError(f"{fam}_20d 样本外预测不存在")
        t = pds.dataset([str(f) for f in files]).to_table(columns=["as_of", "ticker", "score"],
                                                            filter=pds.field("as_of").isin(want)).to_pandas()
        t["as_of"] = pd.to_datetime(t["as_of"]).dt.normalize()
        frames[fam] = t.drop_duplicates(["as_of", "ticker"], keep="last").set_index(["as_of", "ticker"])["score"].sort_index()
    if not all(len(v) for v in frames.values()):
        return pd.DataFrame(columns=["as_of", "ticker", "score"])
    return rank_average_frames(frames).reset_index()


def run_ens(d: pd.Timestamp, runs: Path = RUNS) -> pd.DataFrame | None:
    fs = sorted((runs / str(pd.Timestamp(d).date())).glob("day_*.json"), key=lambda p: p.stat().st_mtime)
    if not fs:
        return None
    o = json.loads(fs[-1].read_text(encoding="utf-8"))["outputs"]
    if "ens_20d" not in o:
        return None
    s = pd.read_parquet(o["ens_20d"], columns=["ticker", "ENS"]).rename(columns={"ENS": "score"})
    return s.assign(as_of=pd.Timestamp(d))


# ---------------------------------------------------------------------------- 构建
def _window_prices(entry: pd.Timestamp, exit_: pd.Timestamp) -> pd.DataFrame:
    import pyarrow.dataset as pds

    from quantmind.line_a import api_analytics as aa
    f = (pds.field("trade_date") >= entry) & (pds.field("trade_date") <= exit_)
    return pds.dataset(aa._panel_file()).to_table(
        columns=["ts_code", "trade_date", "open", "close", "pre_close", "vol", "adj_factor"], filter=f).to_pandas()


def period_stats(scores: pd.Series, px: pd.DataFrame, entry: pd.Timestamp, exit_: pd.Timestamp, n_bins: int) -> pd.DataFrame:
    """一期：分数（index = ticker）+ 持有期行情长表 → 每个十分位的平均超额。纯计算（测试直接调用）。"""
    from quantmind.line_a.sim_account import limit_pct, limit_price
    p = px.copy()
    p["trade_date"] = pd.to_datetime(p["trade_date"]).dt.normalize()
    p = p.drop_duplicates(["trade_date", "ts_code"], keep="last")
    adjc = (p.assign(v=p["close"] * p["adj_factor"]).pivot(index="trade_date", columns="ts_code", values="v")
            .sort_index().ffill())
    e = p[p["trade_date"] == entry].set_index("ts_code")
    if adjc.empty or e.empty or exit_ not in adjc.index:
        return pd.DataFrame()
    pct = scores.rank(pct=True) * 100
    names = [t for t in scores.index if t in e.index and t in adjc.columns]
    e = e.loc[names]
    # 涨停价与 T-052 同一套规则（sim_account.limit_pct：板块 × 日期，创业板 2020-08-24 起 20%）；ST 状态没有按时点接入，按非 ST
    up = np.array([limit_price(float(pc), limit_pct(t, entry, False), True) if pc == pc else np.inf
                   for t, pc in zip(e.index, e["pre_close"], strict=True)])
    ok = (e["open"] > 0) & (e["vol"] > 0) & (e["open"].to_numpy() < up - 1e-9)
    names = list(e.index[ok.to_numpy()])
    ret = adjc.loc[exit_, names] / (e.loc[names, "open"] * e.loc[names, "adj_factor"]) - 1
    ret = ret.replace([np.inf, -np.inf], np.nan).dropna()
    if ret.empty:
        return pd.DataFrame()
    ex = ret - ret.mean()
    b = pct.loc[ex.index].map(lambda x: pct_bin(x, n_bins))
    g = pd.DataFrame({"excess": ex, "bin": b}).groupby("bin")["excess"]
    out = pd.DataFrame({"mean_excess": g.mean(), "median_excess": g.median(), "n": g.size()}).reset_index()
    out["n_total"] = int(len(ex))
    return out


def _key(params: dict) -> tuple[str, dict]:
    from quantmind.line_a import api_analytics as aa
    pf = Path(aa._panel_file())
    src = {"preds": {f: sorted((p.name, int(p.stat().st_mtime)) for p in (PREDS / f"{f}_20d").glob("fold_*.parquet"))
                     for f in FAMILIES},
           "panel": [pf.name, int(pf.stat().st_mtime)],
           "runs": sorted(p.name for p in RUNS.iterdir() if p.is_dir() and p.name[:2] == "20") if RUNS.exists() else []}
    h = hashlib.sha1(json.dumps({"params": params, "src": src}, sort_keys=True).encode()).hexdigest()[:12]
    return h, src


def build(cfg: dict, *, out_dir: Path = OUT_DIR, force: bool = False) -> Path:
    """用全部历史构建映射表（每期一行一个十分位）。决策时再按 as_of 过滤，所以表里有"未来"样本没关系。"""
    params = {k: cfg["expected"][k] for k in ("horizon_td", "step_td", "n_bins")}
    key, src = _key(params)
    out = out_dir / f"expected_map_{key}.parquet"
    if out.exists() and not force:
        return out
    from quantmind.v2.holdings.refdata import load_refdata
    cal = load_refdata().trading_days
    h, step, nb = int(params["horizon_td"]), int(params["step_td"]), int(params["n_bins"])
    od = oos_dates()
    rd = sorted(pd.Timestamp(p.name) for p in RUNS.iterdir() if p.is_dir() and p.name[:2] == "20") if RUNS.exists() else []
    first = od[0] if od else (rd[0] if rd else None)
    if first is None:
        raise FileNotFoundError("没有任何历史分数")
    from quantmind.line_a import api_analytics as aa
    last_bar = pd.Timestamp(pd.read_parquet(aa._panel_file(), columns=["trade_date"])["trade_date"].max()).normalize()
    grid = [d for d in cal[cal >= first] if d <= last_bar][::step]
    ods = set(od)
    have = ods | {d for d in rd if d > FREEZE}
    hist = oos_ens([d for d in grid if d <= FREEZE and d in ods])
    hist = dict(hist.groupby("as_of"))
    rows = []
    for d in grid:
        if d not in have:
            continue
        i = cal.searchsorted(d, side="right")
        if i + h - 1 >= len(cal) or cal[i + h - 1] > last_bar:
            continue
        entry, exit_ = cal[i], cal[i + h - 1]
        if d <= FREEZE and d in ods:
            s, source = hist.get(d), "t030_oos_ens4"
        else:
            s, source = run_ens(d), "daily_f3_ens_20d"
        if s is None or s.empty:
            continue
        st = period_stats(s.set_index("ticker")["score"], _window_prices(entry, exit_), entry, exit_, nb)
        if st.empty:
            continue
        rows.append(st.assign(as_of=d, entry_date=entry, exit_date=exit_, source=source))
        print(d.date(), source, int(st["n_total"].iloc[0]), flush=True)
    tab = pd.concat(rows, ignore_index=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    tab.to_parquet(out)
    meta = {"key": key, "built_at": datetime.now().isoformat(timespec="seconds"), "params": params, "sources": src,
            "n_periods": int(tab["as_of"].nunique()), "first": str(tab["as_of"].min().date()),
            "last": str(tab["as_of"].max().date()), "by_source": tab.groupby("source")["as_of"].nunique().to_dict(),
            "definition": "见 quantmind/v2/exits/expected.py 文件头（分数、收益、超额、样本期、时点）", "caveats": CAVEATS}
    out.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return out


def latest_map(out_dir: Path = OUT_DIR) -> tuple[pd.DataFrame, dict] | None:
    fs = sorted(out_dir.glob("expected_map_*.parquet"), key=lambda p: p.stat().st_mtime)
    if not fs:
        return None
    meta = json.loads(fs[-1].with_suffix(".json").read_text(encoding="utf-8"))
    return pd.read_parquet(fs[-1]), meta


# ---------------------------------------------------------------------------- 使用
class ExpectedMap:
    """按 as_of 过滤后的映射：estimate(持仓百分位, 候选百分位) → 两个十分位的历史平均超额、配对差值与标准误、单侧下界。"""

    def __init__(self, table: pd.DataFrame, meta: dict, as_of, *, z: float, min_dates: int, n_bins: int):
        self.as_of = pd.Timestamp(as_of).normalize()
        t = table[pd.to_datetime(table["exit_date"]) <= self.as_of]
        self.wide = t.pivot_table(index="as_of", columns="bin", values="mean_excess").sort_index()
        self.meta, self.z, self.min_dates, self.n_bins = meta, float(z), int(min_dates), int(n_bins)
        self.horizon = f"{meta['params']['horizon_td']}d"
        self.evidence_id = f"calc:expected_map:{meta['key']}:exit<={self.as_of.date()}"

    @classmethod
    def from_config(cls, as_of, cfg: dict, loaded: tuple[pd.DataFrame, dict] | None = None) -> ExpectedMap | None:
        got = loaded if loaded is not None else latest_map()
        if got is None:
            return None
        e = cfg["expected"]
        em = cls(got[0], got[1], as_of, z=e["z"], min_dates=e["min_dates"], n_bins=e["n_bins"])
        return em if len(em.wide) >= em.min_dates else None

    def estimate(self, pct_hold: float, pct_cand: float) -> dict | None:
        bh, bc = pct_bin(pct_hold, self.n_bins), pct_bin(pct_cand, self.n_bins)
        if bh not in self.wide.columns or bc not in self.wide.columns:
            return None
        x = self.wide[[bh, bc]].dropna() if bh != bc else self.wide[[bh]].dropna()
        n = len(x)
        if n < self.min_dates:
            return None
        d = (x[bc] - x[bh]) if bh != bc else pd.Series(0.0, index=x.index)
        se = float(d.std(ddof=1) / math.sqrt(n)) if n > 1 else float("nan")
        diff = float(d.mean())
        return {"horizon": self.horizon, "bin_hold": bh, "bin_cand": bc, "e_hold": float(x[bh].mean()),
                "e_cand": float(x[bc].mean()), "diff": diff, "diff_se": se, "diff_lower": diff - self.z * se, "z": self.z,
                "n_dates": n, "first": str(x.index.min().date()), "last": str(x.index.max().date()),
                "evidence_id": self.evidence_id, "label": "历史估计（不是承诺）", "caveats": CAVEATS}

    def table(self) -> dict:
        """每个十分位的历史平均超额与标准误（展示用）。"""
        m, s, n = self.wide.mean(), self.wide.std(ddof=1), self.wide.count()
        return {"as_of": str(self.as_of.date()), "horizon": self.horizon, "n_dates": int(len(self.wide)),
                "bins": [{"bin": int(b), "pct_range": [b * 100 / self.n_bins, (b + 1) * 100 / self.n_bins],
                          "mean_excess": float(m[b]), "se": float(s[b] / math.sqrt(n[b])) if n[b] > 1 else None, "n": int(n[b])}
                         for b in m.index], "evidence_id": self.evidence_id, "caveats": CAVEATS}


def main() -> None:
    from quantmind.v2.exits.config import load_config
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "show"])
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--as-of", default=None)
    a = ap.parse_args()
    cfg = load_config()
    if a.cmd == "build":
        print(build(cfg, force=a.force))
    else:
        em = ExpectedMap.from_config(a.as_of or pd.Timestamp.today(), cfg)
        print(json.dumps(em.table() if em else {"error": "没有映射或已到期样本不足"}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
