"""ENS 前瞻评估（预登记 docs/v2/prereg/M1_ens_forward_verdict.md 的计算部分）.

只读：F3、F2、价格面板、股票基础表、影子账本。不写任何产物。

到期闸门是这里最重要的约束：标签未到期的 as_of 不读价格、不算收益。
`due()` 由交易日历算到期日，`panel_end()` 由价格面板文件名取最后一根 bar；只有 due ≤ panel_end 的 as_of 才进入计算，
读价格时也只取到 max(due) 为止，所以调用方拿不到未到期的标签。
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.v2.forward.verdict import apply_veto, classify_look, d_t_conclusion, load_constants

DEFAULT_ROOT = Path("/home/lenovo/projects/quantmind")
MIN_NAMES = 30                                # 与 T-030 相同：当日有效股票少于 30 记缺失


# ------------------------------------------------------------------ 日历
def load_calendar(root: Path) -> pd.DatetimeIndex:
    c = pd.read_parquet(root / "data/lake/trade_cal_sse_future.parquet", columns=["cal_date"])["cal_date"]
    return pd.DatetimeIndex(pd.to_datetime(c.astype(str))).sort_values().unique()


def forward_grid(cal: pd.DatetimeIndex, first: str, step: int = 5) -> list[pd.Timestamp]:
    """冻结周频网格的延伸：与 f8_books.extended_grid 同相位（每 5 个交易日一点），首点是冻结之后第一个网格日。"""
    i = cal.get_loc(pd.Timestamp(first))
    return [pd.Timestamp(d) for d in cal[i::step]]


def due(as_of: pd.Timestamp, h: int, cal: pd.DatetimeIndex) -> pd.Timestamp | None:
    """as_of 之后第 h 个交易日：这一天收盘后标签到期。日历不够长时返回 None。"""
    i = cal.get_loc(pd.Timestamp(as_of)) + h
    return pd.Timestamp(cal[i]) if i < len(cal) else None


def schedule(c: dict, cal: pd.DatetimeIndex) -> dict[int, pd.Timestamp | None]:
    """每个看点（K 段）的最后一个标签到期日。"""
    g = forward_grid(cal, c["first_as_of"])
    out: dict[int, pd.Timestamp | None] = {}
    for k in c["looks"]:
        i = k * c["segment_weeks"] - 1
        out[k] = due(g[i], c["h_td"], cal) if i < len(g) else None
    return out


# ------------------------------------------------------------------ 读取
def panel_path(root: Path) -> Path | None:
    fs = sorted((root / "data/raw").glob("alpha_prices_panel_v6_2*.parquet"))
    return fs[-1] if fs else None


def panel_end(root: Path) -> pd.Timestamp | None:
    p = panel_path(root)
    m = re.search(r"_(\d{8})\.parquet$", p.name) if p else None
    return pd.Timestamp(m.group(1)) if m else None


def _day_outputs(root: Path, d: pd.Timestamp) -> dict | None:
    runs = sorted((root / "data/line_a_v2/runs" / str(d.date())).glob("day_*.json"), key=lambda p: p.stat().st_mtime)
    return json.loads(runs[-1].read_text(encoding="utf-8"))["outputs"] if runs else None


def read_day(root: Path, d: pd.Timestamp, ens_key: str, ridge_key: str) -> pd.DataFrame | None:
    """as_of 当天的 ENS、Ridge 分数与 top1500 标记；缺任何一个文件返回 None（记缺失，不补）。"""
    o = _day_outputs(root, d)
    if not o or ens_key not in o or ridge_key not in o or "f2" not in o:
        return None
    e = pd.read_parquet(o[ens_key], columns=["ticker", "ENS"]).set_index("ticker")["ENS"]
    r = pd.read_parquet(o[ridge_key], columns=["ticker", "score"]).set_index("ticker")["score"]
    f2 = pd.read_parquet(o["f2"], columns=["top1500"])["top1500"].astype(bool)
    return pd.DataFrame({"e": e, "r": r, "top1500": f2.reindex(e.index).fillna(False).astype(bool)})


def forward_labels(root: Path, as_ofs: list[pd.Timestamp], h: int, cal: pd.DatetimeIndex) -> dict[pd.Timestamp, pd.Series]:
    """T-030 同一标签函数：信号日收盘 → 第 h 个交易日收盘（复权），退市按最后可交易价，停牌未退市记缺失。
    调用方必须已确认这些 as_of 全部到期；这里再查一次，未到期直接报错。"""
    import pyarrow.dataset as pds

    import scripts.survivorship.p2_build_v6 as p2
    if not as_ofs:
        return {}
    end, stop = panel_end(root), max(due(d, h, cal) for d in as_ofs)
    if end is None or stop > end:
        raise ValueError(f"标签未到期：需要到 {stop}，价格面板到 {end}")
    t = pds.dataset(panel_path(root)).to_table(
        columns=["ts_code", "trade_date", "adj_close"],
        filter=(pds.field("trade_date") >= min(as_ofs)) & (pds.field("trade_date") <= stop)).to_pandas()
    t["trade_date"] = pd.to_datetime(t["trade_date"]).dt.normalize()
    adj = (t.dropna(subset=["adj_close"]).drop_duplicates(["trade_date", "ts_code"], keep="last")
           .pivot(index="trade_date", columns="ts_code", values="adj_close").sort_index())
    fs = sorted((root / "data/lake").glob("stock_basic_full_merged_2*.parquet"))
    sb = pd.read_parquet(fs[-1], columns=["ts_code", "list_status", "delist_date"]).drop_duplicates("ts_code", keep="last")
    sb = sb.set_index("ts_code")
    has = pd.Series(False, index=adj.columns)
    com = has.index.intersection(sb.index)
    has.loc[com] = ((sb.loc[com, "list_status"] == "D") & sb.loc[com, "delist_date"].notna()).to_numpy()
    last, ff = adj.apply(lambda s: s.last_valid_index()), adj.ffill()
    col = f"forward_return_{h}d"
    return {d: p2.compute_forward_returns_delist_aware(adj, ff, d, (h,), last, has)[col] for d in as_ofs}


def week_stats(day: pd.DataFrame, y: pd.Series) -> dict | None:
    """一个 as_of 的统计：池内、ENS 与 Ridge 都有分数、标签非缺失的股票（T-030 主比较同一行定义）。"""
    df = day[day["top1500"]].assign(y=y).dropna(subset=["e", "r", "y"])
    if len(df) < MIN_NAMES:
        return None
    ie = float(df["e"].rank().corr(df["y"].rank()))
    ir = float(df["r"].rank().corr(df["y"].rank()))
    q, pool = df["e"].rank(pct=True), df["y"].mean()
    return {"n": len(df), "ic_ens": ie, "ic_ridge": ir, "d": ie - ir,
            "top10_minus_pool": float(df.loc[q > 0.9, "y"].mean() - pool),
            "bottom10_minus_pool": float(df.loc[q <= 0.1, "y"].mean() - pool)}


# ------------------------------------------------------------------ 段
def build_segments(weeks: list[dict], size: int, min_valid: int) -> list[dict]:
    """weeks：按 as_of 排好的全部周频点（含缺失项 stats=None），只传到期的。
    连续 size 个周频点组成一段；段里全部到期才算完成；有效周数少于 min_valid 的段作废（不计入 K，不补数）。"""
    out = []
    for i in range(0, len(weeks) - size + 1, size):
        seg = weeks[i:i + size]
        ok = [w["stats"] for w in seg if w["stats"] is not None]
        rec = {"first_as_of": str(seg[0]["as_of"].date()), "last_as_of": str(seg[-1]["as_of"].date()), "n_valid": len(ok),
               "void": len(ok) < min_valid}
        if not rec["void"]:
            rec |= {k: float(np.mean([s[k] for s in ok])) for k in ("ic_ens", "ic_ridge", "d", "top10_minus_pool", "bottom10_minus_pool")}
        out.append(rec)
    return out


def nav_segments(root: Path, book: str) -> dict:
    """影子账本的逐调仓段净超额：相对等权池，同时报沪深 300 和现金（0）。只取已走完的段。"""
    d = root / "data/line_a_v2/ledger" / f"shadow_{book}"
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    nav = pd.read_parquet(d / "daily.parquet", columns=["date", "nav", "bench_pool_ew", "bench_hs300"])
    nav["date"] = pd.to_datetime(nav["date"])
    nav = nav.set_index("date").sort_index()
    reb = [pd.Timestamp(x) for x in meta.get("rebalance_dates", [])]
    rows = []
    for a, b in zip(reb[:-1], reb[1:], strict=True):
        if a not in nav.index or b not in nav.index:
            continue
        r = nav.at[b, "nav"] / nav.at[a, "nav"]
        p = (1 + nav.at[b, "bench_pool_ew"]) / (1 + nav.at[a, "bench_pool_ew"])
        h = (1 + nav.at[b, "bench_hs300"]) / (1 + nav.at[a, "bench_hs300"]) - 1
        rows.append({"start": str(a.date()), "end": str(b.date()), "ret_net": float(r - 1), "ret_pool": float(p - 1),
                     "excess_net": float(r - p), "ret_hs300": float(h), "ret_cash": 0.0})
    return {"book": book, "as_of": meta.get("as_of"), "rebalance_dates": [str(x.date()) for x in reb], "segments": rows}


# ------------------------------------------------------------------ 总评
def evaluate(root: Path = DEFAULT_ROOT, name: str = "ENS20", con: dict | None = None) -> dict:
    con = con or load_constants()
    c = con["objects"][name]
    cal = load_calendar(root)
    end = panel_end(root)
    grid = forward_grid(cal, c["first_as_of"])
    h = c["h_td"]
    matured = [d for d in grid if (x := due(d, h, cal)) is not None and end is not None and x <= end]
    res: dict = {"object": name, "horizon": c["horizon"], "panel_end": str(end.date()) if end is not None else None,
                 "first_as_of": c["first_as_of"], "n_weeks_matured": len(matured), "look_dates": {}, "verdicts": []}
    for k, v in schedule(c, cal).items():
        res["look_dates"][str(k)] = str(v.date()) if v is not None else "日历未覆盖"
    nxt = next((d for d in grid if d not in matured), None)
    res["next_due"] = str(due(nxt, h, cal).date()) if nxt is not None and due(nxt, h, cal) is not None else None
    weeks: list[dict] = []
    if matured:
        labels = forward_labels(root, matured, h, cal)
        for d in matured:
            day = read_day(root, d, c["ens_key"], c["ridge_key"])
            weeks.append({"as_of": d, "stats": None if day is None else week_stats(day, labels[d])})
    res["missing_as_of"] = [str(w["as_of"].date()) for w in weeks if w["stats"] is None]
    segs = build_segments(weeks, c["segment_weeks"], c["min_valid_weeks"])
    good = [s for s in segs if not s["void"]]
    res |= {"segments": segs, "K": len(good), "n_void_segments": len(segs) - len(good)}
    if good:
        ic = np.array([s["ic_ens"] for s in good])
        res["ic_mean"] = float(ic.mean())
        res["ic_sd_segment"] = float(ic.std(ddof=1)) if len(ic) > 1 else None
        res["d_mean"] = float(np.mean([s["d"] for s in good]))
        res["top10_minus_pool"] = float(np.mean([s["top10_minus_pool"] for s in good]))
        res["bottom10_minus_pool"] = float(np.mean([s["bottom10_minus_pool"] for s in good]))
    nav = nav_segments(root, c["book"])
    ex = [x["excess_net"] for x in nav["segments"]]
    res["nav"] = nav | {"K_nav": len(ex), "cum_excess_net": float(np.sum(ex)) if ex else None,
                        "cum_ret_hs300": float(np.prod([1 + x["ret_hs300"] for x in nav["segments"]]) - 1) if ex else None}
    for k in c["looks"]:                                # 看点只用前 K 个有效段，之后到期的段不回头改写
        if len(good) < k:
            break
        x = np.array([s["ic_ens"] for s in good[:k]])
        dd = np.array([s["d"] for s in good[:k]])
        m, sd = float(x.mean()), float(x.std(ddof=1))
        base = classify_look(m, sd, k, c)
        read_at = due(pd.Timestamp(good[k - 1]["last_as_of"]), h, cal)
        done = [g for g in nav["segments"] if pd.Timestamp(g["end"]) <= read_at]
        cum = float(np.sum([g["excess_net"] for g in done])) if done else None
        tier, vetoed = apply_veto(base, cum, len(done), c)
        res["verdicts"].append({"K": k, "final": k == max(c["looks"]), "ic_mean": m, "ic_sd_segment": sd, "ic_tier": base,
                                "tier": tier, "veto": vetoed, "K_nav": len(done), "cum_excess_net": cum,
                                "d_mean": float(dd.mean()),
                                "d_conclusion": d_t_conclusion(float(dd.mean()), float(dd.std(ddof=1)), k, c, ic_tier=base)})
    return res


def fmt_pct(x: float | None) -> str:
    return "—" if x is None or not math.isfinite(x) else f"{x * 100:+.2f}%"


def status_lines(res: dict) -> list[str]:
    """健康检查用。没有到期的段就只写“未到期”和日期；有到期的段才写数，并写清段数。"""
    n = res["object"]
    looks = "、".join(f"K={k}（约 {v}）" for k, v in res["look_dates"].items())
    L = []
    if res["K"] == 0:
        L.append(f"   {n}：{res['horizon']} 标签 0 段到期（已到期周频点 {res['n_weeks_matured']} 个，够一段才显示）；"
                 f"下一个标签到期 {res['next_due'] or '—'}；价格到 {res['panel_end'] or '—'}")
    else:
        L.append(f"   {n}：{res['horizon']} 前瞻 RankIC 段均值 {res['ic_mean']:+.3f}（{res['K']} 段；段内周频点重叠，独立期数约等于段数；"
                 f"作废 {res['n_void_segments']} 段；缺失 as_of {len(res['missing_as_of'])} 个）；"
                 f"分层 头 10% {fmt_pct(res['top10_minus_pool'])} / 尾 10% {fmt_pct(res['bottom10_minus_pool'])}（毛，相对池）")
    nv = res["nav"]
    if nv["K_nav"] == 0:
        L.append(f"   {n}：净超额 0 段走完（调仓段 {nv['rebalance_dates'][-1] if nv['rebalance_dates'] else '—'} 起未到期），不显示")
    else:
        L.append(f"   {n}：净超额（对等权池，累计 {nv['K_nav']} 段）{fmt_pct(nv['cum_excess_net'])}；"
                 f"同期沪深 300 {fmt_pct(nv['cum_ret_hs300'])}，现金 +0.00%")
    if res["verdicts"]:
        v = res["verdicts"][-1]
        L.append(f"   {n}：看点 K={v['K']} 判定 {v['tier']}（IC 档 {v['ic_tier']}，否决 {'是' if v['veto'] else '否'}；{v['d_conclusion']}）")
    else:
        L.append(f"   {n}：未到看点，不判定。看点 {looks}")
    return L
