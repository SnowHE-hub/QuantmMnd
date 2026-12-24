"""用自己的 PIT 数据湖生成 v1 需要的非价格数据表（T-064），替换它原来取自公开仓库的那一套。

为什么要换：v1 的估值与资金流只到 2026-06-12；财务数据 2023-05 之后只剩约 1,850 只股票，数值还是最新版本而非当时版本。

输出（列名与 v1 的 ``alt/`` 目录相同；键 = ``code`` 6 位字符串 + ``avail_date`` 整数 YYYYMMDD，即该日收盘后可用）：

| 文件 | 来源 | 可用日 |
|---|---|---|
| ``daily_basic.parquet`` | ``lake/daily_basic.parquet`` | 当日收盘后；会计类字段再滞后一个交易日，除以当日市值 |
| ``moneyflow.parquet``   | ``lake/events/moneyflow_*.parquet`` 最新一份 | 当日收盘后 |
| ``fundamental.parquet`` | ``lake_pit/{income,balancesheet,cashflow}.parquet``（毛利率另用 ``fina_indicator``） | ``f_ann_date`` 之后第一个交易日 |
| ``st_flag.parquet``     | ``lake/events/namechange_full_*`` 与 ``namechange_2*`` | 名称生效区间内的每个交易日 |

不能用 ``lake/income`` 等表：它们把更正后的数值挂在原始公告日下（docs/v2/data_availability.md §5.6）。

财务指标的定义写在 ``FUND_DEFS``。v1 原来那份表的生成脚本拿不到，名称相同、口径可能有出入，所以必须先跑 ``--compare-with``
看重叠时段的逐列秩相关，再决定能不能直接替换。

用法（在有数据湖的机器上）：
  PYTHONPATH=. python -m quantmind.research.a1min.lake_nonprice --data-root ~/projects/quantmind/data --out <新目录> \
      [--compare-with <v1 的 alt 目录>]
"""
from __future__ import annotations

import argparse
import json
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

#: 财务指标定义。YTD = 报表累计值；单季 = 本期 YTD − 上季 YTD（一季度即 YTD）；TTM = 本期 YTD + 上年全年 − 上年同期 YTD
FUND_DEFS: dict[str, str] = {
    "rev_q_yoy": "单季营收 / 上年同季 − 1（上年同季 > 0）",
    "ni_q_yoy": "（单季归母净利 − 上年同季）/ |上年同季|",
    "sue_like": "（单季归母净利 − 上年同季）/ 之前 8 个季度同一差值的标准差（至少 4 个）",
    "roe_ttm": "归母净利 TTM / 期末归母权益（权益 > 0）",
    "roa_ttm": "归母净利 TTM / 期末总资产",
    "gm_ttm": "毛利 TTM / 营收 TTM；毛利 YTD = 营收 − 营业成本，缺成本时用 fina_indicator 的毛利率 × 营收",
    "gpa_ttm": "毛利 TTM / 期末总资产",
    "rd_ttm_a": "研发费用 TTM / 期末总资产（湖里没有 rd_exp 时为空）",
    "ncfo_ttm_a": "经营现金流净额 TTM / 期末总资产",
    "accrual_ttm": "（归母净利 TTM − 经营现金流净额 TTM）/ 期末总资产",
    "capex_ttm_a": "购建长期资产支付的现金 TTM / 期末总资产",
    "lev": "总负债 / 总资产",
    "asset_growth": "总资产 / 上年同期 − 1",
    "goodwill_a": "商誉 / 总资产（湖里没有 goodwill 时为空）",
    "cash_a": "货币资金 / 总资产（湖里没有 money_cap 时为空）",
}
INCOME = ("revenue", "n_income_attr_p", "oper_cost", "rd_exp")
BALANCE = ("total_assets", "total_liab", "total_hldr_eqy_exc_min_int", "goodwill", "money_cap")
CASHFLOW = ("n_cashflow_act", "c_pay_acq_const_fiolta")
SUE_LAGS = 8


# ---------------------------------------------------------------- 通用
def to_ymd(s: pd.Series) -> pd.Series:
    """字符串 / 整数 / 时间戳日期 → 整数 YYYYMMDD；缺失或非法为 0。"""
    if pd.api.types.is_datetime64_any_dtype(s):
        return s.dt.strftime("%Y%m%d").fillna("0").astype("int64")
    x = s.astype("string").str.replace("-", "", regex=False).str.slice(0, 8)
    return pd.to_numeric(x, errors="coerce").fillna(0).astype("int64")


def code6(ts_code: pd.Series) -> pd.Series:
    return ts_code.astype("string").str.slice(0, 6).astype(str)


def next_trading_day(ymd, calendar: np.ndarray) -> np.ndarray:
    """严格晚于 ``ymd`` 的第一个交易日；没有日期、或日历不够长时为 0（调用方丢弃，绝不提前可用）。"""
    ymd = np.asarray(ymd, "int64")
    i = np.searchsorted(calendar, ymd, side="right")
    return np.where((ymd > 0) & (i < len(calendar)), calendar[np.minimum(i, len(calendar) - 1)], 0)


# ---------------------------------------------------------------- 日指标与资金流
def daily_basic_table(d: pd.DataFrame) -> pd.DataFrame:
    """估值：把市值除以倍数还原成会计数，取该股票上一条记录的值，再除以当日市值。

    Tushare 的 TTM 数约七成在公告日当天就更新，早于"公告次日可用"，所以要滞后一条。
    ``ep_ttm`` 为空且 ``is_loss_ttm`` = 1 表示亏损；``dp_ttm`` 为空表示近一年没有分红。"""
    d = d.assign(avail_date=to_ymd(d["trade_date"]), code=code6(d["ts_code"]))
    d = d.sort_values(["code", "avail_date"]).drop_duplicates(["code", "avail_date"], keep="last")
    mv = d["total_mv"].where(d["total_mv"] > 0)
    acc = pd.DataFrame({"ep_ttm": mv / d["pe_ttm"].where(d["pe_ttm"] > 0), "bp": mv / d["pb"].where(d["pb"] != 0),
                        "sp_ttm": mv / d["ps_ttm"].where(d["ps_ttm"] > 0), "dp_ttm": mv * d["dv_ttm"].where(d["dv_ttm"] > 0) / 100,
                        "is_loss_ttm": d["pe_ttm"].isna().astype("float64")})
    lag = acc.groupby(d["code"].to_numpy()).shift(1)
    out = d[["code", "avail_date", "total_mv", "circ_mv", "total_share", "float_share", "free_share", "turnover_rate",
             "turnover_rate_f", "volume_ratio"]].copy()
    for c in ("ep_ttm", "bp", "sp_ttm", "dp_ttm"):
        out[c] = lag[c] / mv
    out["is_loss_ttm"] = lag["is_loss_ttm"]
    return out.reset_index(drop=True)


def moneyflow_table(m: pd.DataFrame) -> pd.DataFrame:
    """各档净流入占成交额、各档成交占比。每笔成交都有买卖两边，四档买入合计 = 四档卖出合计 = 成交额（万元）。"""
    size = ("sm", "md", "lg", "elg")
    buy, sell = (m[[f"{s}_{k}_amount" for k in size]].to_numpy("float64") for s in ("buy", "sell"))
    both = np.nansum(buy, axis=1) + np.nansum(sell, axis=1)
    amt = np.where(both > 0, both / 2, np.nan)
    out = pd.DataFrame({"code": code6(m["ts_code"]).to_numpy(), "avail_date": to_ymd(m["trade_date"]).to_numpy()})
    for i, k in enumerate(size):
        out[f"net_{k}_r"] = (buy[:, i] - sell[:, i]) / amt
        out[f"shr_{k}"] = (buy[:, i] + sell[:, i]) / (2 * amt)
    out["net_mf_r"] = m["net_mf_amount"].to_numpy("float64") / amt
    out["mf_amount"] = amt
    return out.drop_duplicates(["code", "avail_date"], keep="last").reset_index(drop=True)


# ---------------------------------------------------------------- 财务（按版本、按时点）
def statement_versions(t: pd.DataFrame, cols: tuple[str, ...], calendar: np.ndarray) -> pd.DataFrame:
    """一张报表的全部版本 → (code, qi, avail, 数值)。qi = 年 × 4 + 季度 − 1。

    可用日按 ``f_ann_date``（缺失用 ``ann_date``）。同一期同一可用日有多行时取 ``update_flag`` 最小的（原始版本）：
    更正版若沿用原公告日，无法知道是哪天改的，用原始版本不会前视。"""
    end = to_ymd(t["end_date"])
    md, ann = end % 10000, to_ymd(t["f_ann_date"])
    ann = ann.where(ann > 0, to_ymd(t["ann_date"]))
    v = pd.DataFrame({"code": code6(t["ts_code"]), "qi": end // 10000 * 4 + md.map({331: 0, 630: 1, 930: 2, 1231: 3}),
                      "avail": next_trading_day(ann, calendar), "ann": ann,
                      "flag": pd.to_numeric(t["update_flag"], errors="coerce").fillna(9) if "update_flag" in t else 9})
    for c in cols:
        v[c] = pd.to_numeric(t[c], errors="coerce").astype("float64") if c in t else np.nan
    v = v[v["qi"].notna() & (v["avail"] > 0) & (v["ann"] >= end)]           # 公告日早于报告期末的是坏行
    v = v.sort_values(["code", "qi", "avail", "ann", "flag"], ascending=[True, True, True, False, True], kind="mergesort")
    v = v.drop_duplicates(["code", "qi", "avail"], keep="first").drop(columns=["ann", "flag"])
    return v.astype({"qi": "int64", "avail": "int64"}).reset_index(drop=True)


def _asof(events: pd.DataFrame, table: pd.DataFrame, lag: np.ndarray | int, cols: list[str]) -> pd.DataFrame:
    """每个事件在其可用日能看到的、第 qi − lag 期的最新版本。"""
    left = pd.DataFrame({"code": events["code"], "avail": events["avail"], "qi": events["qi"] - lag, "_i": np.arange(len(events))})
    r = pd.merge_asof(left.sort_values("avail", kind="mergesort"), table[["code", "qi", "avail", *cols]].sort_values("avail", kind="mergesort"),
                      on="avail", by=["code", "qi"], direction="backward")
    return r.sort_values("_i")[cols].reset_index(drop=True)


def fundamental_table(income: pd.DataFrame, balance: pd.DataFrame, cashflow: pd.DataFrame, calendar: np.ndarray,
                      fina: pd.DataFrame | None = None) -> pd.DataFrame:
    """每当任何一张报表出新版本，就用当时已公布的最新版本重算最新报告期的全部指标；数值有变化才出一行。

    所以同一报告期可以有多行（更正之后再出一行），``stale`` 恒为 0；按 code 向后取最近一行就是时点正确的值。"""
    inc = statement_versions(income, INCOME, calendar)
    bal = statement_versions(balance, BALANCE, calendar)
    cfs = statement_versions(cashflow, CASHFLOW, calendar)
    if fina is not None and "grossprofit_margin" in fina:
        f = statement_versions(fina.assign(f_ann_date=fina["ann_date"]), ("grossprofit_margin",), calendar)
        inc = inc.sort_values("avail", kind="mergesort")
        inc = pd.merge_asof(inc, f.sort_values("avail", kind="mergesort"), on="avail", by=["code", "qi"], direction="backward")
        gp = inc["revenue"] * inc["grossprofit_margin"] / 100
        inc["gross"] = (inc["revenue"] - inc["oper_cost"]).fillna(gp)
    else:
        inc["gross"] = inc["revenue"] - inc["oper_cost"]
    ev = pd.concat([x[["code", "avail"]] for x in (inc, bal, cfs)]).drop_duplicates().sort_values(["code", "avail"])
    newest = inc.groupby(["code", "avail"])["qi"].max().groupby(level=0).cummax().rename("qi").reset_index()
    ev = pd.merge_asof(ev.sort_values("avail", kind="mergesort"), newest.sort_values("avail", kind="mergesort"), on="avail", by="code")
    ev = ev.dropna(subset=["qi"]).astype({"qi": "int64"}).sort_values(["code", "avail"]).reset_index(drop=True)

    flow = ["revenue", "n_income_attr_p", "gross", "rd_exp"]
    n = SUE_LAGS + 5                                                       # 单季差值回看 8 期，每期要再往前 4 季和一个 YTD
    ytd = [_asof(ev, inc, k, flow) for k in range(n + 1)]
    q0 = ev["qi"].to_numpy() % 4                                           # 0 = 一季报
    single = {c: [ytd[k][c].to_numpy() - np.where((q0 - k) % 4 == 0, 0.0, ytd[k + 1][c].to_numpy()) for k in range(n)]
              for c in ("revenue", "n_income_attr_p")}

    def ttm(table: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
        now, year, same = _asof(ev, table, 0, cols), _asof(ev, table, q0 + 1, cols), _asof(ev, table, 4, cols)
        full = pd.Series(q0 == 3)
        return (now + year - same).where(~full, now, axis=0)

    ti, tc = ttm(inc, flow), ttm(cfs, list(CASHFLOW))
    b0, b4 = _asof(ev, bal, 0, list(BALANCE)), _asof(ev, bal, 4, ["total_assets"])
    a0 = b0["total_assets"].where(b0["total_assets"] > 0)
    rev, ni = single["revenue"], single["n_income_attr_p"]
    diff = np.column_stack([ni[j] - ni[j + 4] for j in range(1, SUE_LAGS + 1)])
    cnt = np.isfinite(diff).sum(axis=1)
    mean = np.where(cnt > 0, np.nansum(diff, axis=1) / np.maximum(cnt, 1), np.nan)
    var = np.nansum((diff - mean[:, None]) ** 2, axis=1) / np.maximum(cnt - 1, 1)
    sd = np.where((cnt >= 4) & (var > 0), np.sqrt(var), np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = pd.DataFrame({
            "code": ev["code"], "avail_date": ev["avail"], "stale": 0,
            "report_date": ev["qi"] // 4 * 10000 + pd.Series(q0).map({0: 331, 1: 630, 2: 930, 3: 1231}),
            "rev_q_yoy": np.where(rev[4] > 0, rev[0] / rev[4] - 1, np.nan),
            "ni_q_yoy": np.where(ni[4] != 0, (ni[0] - ni[4]) / np.abs(ni[4]), np.nan),
            "sue_like": (ni[0] - ni[4]) / sd,
            "roe_ttm": ti["n_income_attr_p"] / b0["total_hldr_eqy_exc_min_int"].where(b0["total_hldr_eqy_exc_min_int"] > 0),
            "roa_ttm": ti["n_income_attr_p"] / a0,
            "gm_ttm": ti["gross"] / ti["revenue"].where(ti["revenue"] > 0),
            "gpa_ttm": ti["gross"] / a0, "rd_ttm_a": ti["rd_exp"] / a0,
            "ncfo_ttm_a": tc["n_cashflow_act"] / a0, "accrual_ttm": (ti["n_income_attr_p"] - tc["n_cashflow_act"]) / a0,
            "capex_ttm_a": tc["c_pay_acq_const_fiolta"] / a0, "lev": b0["total_liab"] / a0,
            "asset_growth": a0 / b4["total_assets"].where(b4["total_assets"] > 0) - 1,
            "goodwill_a": b0["goodwill"] / a0, "cash_a": b0["money_cap"] / a0})
    out = out[["code", "avail_date", "report_date", "stale", *FUND_DEFS]]
    v = out[["report_date", *FUND_DEFS]].to_numpy("float64")
    same = np.r_[False, (out["code"].to_numpy()[1:] == out["code"].to_numpy()[:-1])
                 & np.all((v[1:] == v[:-1]) | (np.isnan(v[1:]) & np.isnan(v[:-1])), axis=1)] if len(out) else []
    return out[~np.asarray(same, bool)].reset_index(drop=True)


# ---------------------------------------------------------------- ST
def st_flag_table(names: pd.DataFrame, calendar: np.ndarray) -> pd.DataFrame:
    """名称变更记录 → 每个 ST 交易日一行。``is_st``：简称含 ST（含 *ST）；``is_star_st``：*ST。"""
    n = names[names["name"].astype(str).str.contains("ST", regex=False)].drop_duplicates()
    code, star = code6(n["ts_code"]).to_numpy(), n["name"].astype(str).str.contains("*ST", regex=False).to_numpy()
    lo, hi = to_ymd(n["start_date"]).to_numpy(), to_ymd(n["end_date"]).to_numpy()
    rows = []
    for c, s, a, b in zip(code, star, lo, hi, strict=True):
        if a > 0:
            days = calendar[(calendar >= a) & (calendar <= (b if b > 0 else 99999999))]
            rows.append(pd.DataFrame({"code": c, "avail_date": days, "is_st": 1, "is_star_st": int(s)}))
    if not rows:
        return pd.DataFrame(columns=["code", "avail_date", "is_st", "is_star_st"])
    return pd.concat(rows).groupby(["code", "avail_date"], as_index=False).max()


# ---------------------------------------------------------------- 与 v1 原表对照
def compare(old: pd.DataFrame, new: pd.DataFrame, cols: list[str], *, asof: bool = False) -> pd.DataFrame:
    """重叠的 (code, avail_date) 上逐列比较：秩相关、相对误差 < 1% 的占比、各自的非空率。

    v1 用的是当日截面分位，所以秩相关最要紧。``asof``：按事件存的表（财务）先按 code 向后对齐，再比较。"""
    old, new = (x[["code", "avail_date", *cols]].sort_values("avail_date", kind="mergesort") for x in (old, new))
    if asof:
        j = pd.merge_asof(old, new, on="avail_date", by="code", suffixes=("_o", "_n"))
    else:
        j = old.merge(new, on=["code", "avail_date"], suffixes=("_o", "_n"))
    rows = []
    for c in cols:
        a, b = j[f"{c}_o"].astype("float64"), j[f"{c}_n"].astype("float64")
        k = a.notna() & b.notna()
        rows.append({"column": c, "n_both": int(k.sum()), "notna_old": float(a.notna().mean()), "notna_new": float(b.notna().mean()),
                     "rank_corr": float(a[k].rank().corr(b[k].rank())) if k.sum() > 2 else np.nan,
                     "within_1pct": float(((a - b).abs() <= 0.01 * a.abs())[k].mean()) if k.any() else np.nan})
    return pd.DataFrame(rows).set_index("column")


# ---------------------------------------------------------------- 读湖、按年分块、写出
def latest(lake: Path, name: str) -> Path:
    f = sorted((lake / "events").glob(f"{name}_2*.parquet"))
    if not f:
        raise FileNotFoundError(f"{lake}/events/{name}_2*.parquet")
    return f[-1]


def by_year(path: Path, cols: list[str], col: str = "trade_date") -> Iterator[pd.DataFrame]:
    d = ds.dataset(str(path), format="parquet")
    kind = str(d.schema.field(col).type)

    def val(y: int):
        if kind.startswith(("timestamp", "date")):
            return pd.Timestamp(y, 1, 1)
        return y * 10000 if kind.startswith("int") else f"{y}0000"

    for y in range(2010, 2031):
        t = d.to_table(columns=cols, filter=(ds.field(col) >= val(y)) & (ds.field(col) < val(y + 1))).to_pandas()
        if len(t):
            yield t


def write_chunks(chunks: Iterator[pd.DataFrame], path: Path) -> int:
    w, n = None, 0
    for c in chunks:
        t = pa.Table.from_pandas(c, preserve_index=False)
        w = w or pq.ParquetWriter(path, t.schema, compression="zstd")
        w.write_table(t.cast(w.schema))
        n += len(c)
    if w:
        w.close()
    return n


DB_COLS = ["ts_code", "trade_date", "turnover_rate", "turnover_rate_f", "volume_ratio", "pe_ttm", "pb", "ps_ttm", "dv_ttm",
           "total_share", "float_share", "free_share", "total_mv", "circ_mv"]
MF_COLS = ["ts_code", "trade_date", *[f"{s}_{k}_amount" for s in ("buy", "sell") for k in ("sm", "md", "lg", "elg")], "net_mf_amount"]


def daily_basic_chunks(path: Path) -> Iterator[pd.DataFrame]:
    """按年处理；每块带上每只股票上一年的最后一条，滞后才接得上。"""
    carry = None
    for t in by_year(path, DB_COLS):
        first = to_ymd(t["trade_date"]).min()
        x = t if carry is None else pd.concat([carry, t], ignore_index=True)
        out = daily_basic_table(x)
        yield out[out["avail_date"] >= first].reset_index(drop=True)
        carry = x.assign(_d=to_ymd(x["trade_date"])).sort_values("_d").drop_duplicates("ts_code", keep="last").drop(columns="_d")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-root", type=Path, required=True, help="含 lake/ 与 lake_pit/ 的 data 目录（只读）")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--compare-with", type=Path)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    if any(a.out.iterdir()):
        raise SystemExit(f"{a.out} 不是空目录，不覆盖")
    lake, pit = a.data_root / "lake", a.data_root / "lake_pit"
    cal = pd.read_parquet(lake / "trade_cal_sse.parquet", columns=["cal_date", "is_open"])
    cal = np.unique(to_ymd(cal.loc[cal["is_open"].astype(str) == "1", "cal_date"]))
    n = {"daily_basic": write_chunks(daily_basic_chunks(lake / "daily_basic.parquet"), a.out / "daily_basic.parquet"),
         "moneyflow": write_chunks((moneyflow_table(t) for t in by_year(latest(lake, "moneyflow"), MF_COLS)), a.out / "moneyflow.parquet")}
    st = [pd.read_parquet(p, columns=["ts_code", "name", "start_date", "end_date"])
          for p in (latest(lake, "namechange_full"), latest(lake, "namechange"))]
    tables = {"fundamental": fundamental_table(*(pd.read_parquet(pit / f"{t}.parquet") for t in ("income", "balancesheet", "cashflow")),
                                               cal, pd.read_parquet(pit / "fina_indicator.parquet")),
              "st_flag": st_flag_table(pd.concat(st), cal)}
    for k, t in tables.items():
        t.to_parquet(a.out / f"{k}.parquet", index=False)
        n[k] = len(t)
    empty = [c for c in FUND_DEFS if tables["fundamental"][c].isna().all()]
    print(json.dumps({"rows": n, "fundamental_columns_all_empty": empty}, ensure_ascii=False))
    if a.compare_with:
        spec = {"daily_basic": (["total_mv", "circ_mv", "turnover_rate", "ep_ttm", "bp", "sp_ttm", "dp_ttm"], False),
                "moneyflow": (["net_sm_r", "net_md_r", "net_lg_r", "net_elg_r", "net_mf_r", "shr_sm", "shr_lg", "shr_elg"], False),
                "fundamental": ([c for c in FUND_DEFS if c not in empty], True)}
        for k, (cols, asof) in spec.items():
            days = np.unique(pd.read_parquet(a.compare_with / f"{k}.parquet", columns=["avail_date"])["avail_date"])
            keep = None if asof else [("avail_date", "in", days[days >= 20190101][::10].tolist())]         # 日表抽十分之一的交易日，省内存
            r = compare(*(pd.read_parquet(p / f"{k}.parquet", columns=["code", "avail_date", *cols], filters=keep)
                          for p in (a.compare_with, a.out)), cols, asof=asof)
            r.to_csv(a.out / f"compare_{k}.csv")
            print(f"\n{k}：与 v1 原表对照\n{r.round(4).to_string()}")


if __name__ == "__main__":
    main()


__all__ = ["FUND_DEFS", "code6", "compare", "daily_basic_table", "fundamental_table", "moneyflow_table", "next_trading_day",
           "st_flag_table", "statement_versions", "to_ymd"]
