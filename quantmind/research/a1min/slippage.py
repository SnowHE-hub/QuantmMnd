"""用 1 分钟线实测：按开盘价成交的假设，离实际能成交的价格有多远（T-064）。

引擎假设所有订单按当日开盘价成交，再加 5 / 15 / 30 bp 滑点。这里拿引擎真实发出的订单（日期、股票、方向、滑点档），
去分钟线里看开盘后 5 / 15 / 30 / 60 分钟的成交均价，算出相对开盘价的偏离。

读数方法：
- ``cost_bp`` 为正 = 对我们不利（买得更贵、卖得更便宜）。买卖两边相加时，大盘在这段时间的涨跌会抵消，剩下的才是成本；
- ``half_tick_bp`` = 半个最小价差（0.005 元 / 股价），是买卖价差成本的下限，不是实测价差；
- ``spread_bp`` = 由 1 分钟最高、最低、收盘价估计的有效价差（Abdi–Ranaldo 估计量），是估计值；
- ``participation`` = 订单金额 / 该时段成交额，按假设的资金规模计算。本脚本**不**估计自己下单造成的冲击。

只依赖 numpy、pandas、pyarrow，可以单独拷到 Colab / Kaggle 运行。分钟线目录：``<root>/<年>.tar``，
内含 ``<YYYYMMDD>.parquet``，列 code、stime、open、high、low、close、volume、amount，价格不复权。

用法：python slippage.py --orders orders.parquet --minutes <含年度 tar 的目录> --out <新目录> [--years 2021,2022]
"""
from __future__ import annotations

import argparse
import io
import json
import tarfile
import time
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

WINDOWS = (5, 15, 30, 60)
AUM = (1e6, 1e7, 1e8)                       # 假设资金（元）
HOLDOUT_FROM = 20250701
COLS = ["code", "stime", "open", "high", "low", "close", "volume", "amount"]


def minutes_since_open(stime: np.ndarray) -> np.ndarray:
    """stime = YYYYMMDDHHMMSSmmm。返回该分钟线结束时距 09:30 的分钟数，午休不计；开盘那根为 0 或 1。"""
    hhmm = stime // 100_000 % 10_000
    m = hhmm // 100 * 60 + hhmm % 100
    return np.where(m <= 690, m - 570, m - 660)


def day_metrics(bars: pd.DataFrame) -> pd.DataFrame:
    """一天、若干股票的分钟线 → 每只股票一行：开盘价、各时段成交均价和成交额、有效价差估计。"""
    b = bars.sort_values(["code", "stime"], kind="mergesort")
    b = b[(b["volume"] > 0) & (b["amount"] > 0)]
    if b.empty:
        return pd.DataFrame()
    b = b.assign(m=minutes_since_open(b["stime"].to_numpy()))
    g = b.groupby("code", sort=True)
    out = pd.DataFrame({"open": g["open"].first(), "first_minute": g["m"].first(), "close": g["close"].last(),
                        "amount_day": g["amount"].sum(), "n_bars": g.size()})
    # 成交量单位可能是手或股：用全天均价与价格之比判断
    ratio = out["amount_day"] / g["volume"].sum() / out["close"]
    unit = np.where(ratio > 20, 100.0, np.where(ratio < 0.05, 0.01, 1.0))
    out["unit_ok"] = np.isfinite(ratio) & ((ratio / unit).between(0.8, 1.25))
    unit = pd.Series(unit, index=out.index)
    for w in WINDOWS:
        x = b[b["m"] <= w].groupby("code")[["amount", "volume"]].sum()
        out[f"amount_{w}"] = x["amount"]
        out[f"vwap_{w}"] = x["amount"] / x["volume"] / unit
    first = b[b["m"] <= out["first_minute"].reindex(b["code"]).to_numpy()].groupby("code")["amount"].sum()
    out["first_bar_share"] = first / out["amount_day"]
    out["spread_bp"] = effective_spread(b)
    return out


def effective_spread(b: pd.DataFrame) -> pd.Series:
    """Abdi–Ranaldo：s² = 4·E[(c_t − η_t)(c_t − η_{t+1})]，η = 最高最低价对数的中点；均值为负时记 0。单位 bp。"""
    c, eta = np.log(b["close"].to_numpy()), (np.log(b["high"].to_numpy()) + np.log(b["low"].to_numpy())) / 2
    code = b["code"].to_numpy()
    same = code[1:] == code[:-1]
    x = pd.Series(((c[:-1] - eta[:-1]) * (c[:-1] - eta[1:]))[same], index=code[:-1][same])
    return np.sqrt((4 * x.groupby(level=0).mean()).clip(lower=0)) * 1e4


def match(orders: pd.DataFrame, day: pd.DataFrame) -> pd.DataFrame:
    """一天的订单配上当天的分钟线指标。``cost_bp_w``：买单 = 均价 / 开盘 − 1，卖单取反。"""
    j = orders.merge(day, left_on="code", right_index=True, how="left")
    sign = np.where(j["side"] == "buy", 1.0, -1.0)
    for w in WINDOWS:
        j[f"cost_bp_{w}"] = sign * (j[f"vwap_{w}"] / j["open"] - 1) * 1e4
        for a in AUM:
            j[f"part_{w}_{a:.0e}"] = j["weight"] * a / j[f"amount_{w}"]
    j["half_tick_bp"] = 0.005 / j["open"] * 1e4
    return j


def iter_days(folder: Path, year: int, wanted: dict[int, set[str]]) -> Iterator[tuple[int, pd.DataFrame]]:
    """按顺序流式读一个年度 tar，只取有订单的日子和股票；要的日子都读到就停。"""
    left = set(wanted)
    with tarfile.open(folder / f"{year}.tar", "r|") as tar:
        for f in tar:
            if not left:
                break
            stem = Path(f.name).name.split(".")[0]
            if not (f.isfile() and f.name.endswith(".parquet") and stem.isdigit() and int(stem) in wanted):
                continue
            t = pq.read_table(io.BytesIO(tar.extractfile(f).read()), columns=COLS)
            code = pc.utf8_slice_codeunits(pc.utf8_lpad(pc.cast(t["code"], pa.string()), 6, "0"), 0, 6)
            t = t.set_column(0, "code", code).filter(pc.is_in(code, value_set=pa.array(sorted(wanted[int(stem)]))))
            d = t.to_pandas()
            d["stime"] = d["stime"].astype("int64")
            left.discard(int(stem))
            yield int(stem), d


def summarise(j: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    """按组合权重加权的平均成本。``n`` 为订单数。"""
    def one(g: pd.DataFrame) -> pd.Series:
        w = g["weight"].to_numpy()
        r = {"n": len(g), "half_tick_bp": np.average(g["half_tick_bp"], weights=w),
             "spread_bp": np.average(g["spread_bp"].fillna(0), weights=w), "first_bar_share": np.average(g["first_bar_share"], weights=w)}
        for m in WINDOWS:
            r[f"cost_bp_{m}"] = np.average(g[f"cost_bp_{m}"], weights=w)
            r |= {f"part_{m}_{a:.0e}_p50": g[f"part_{m}_{a:.0e}"].median() for a in AUM}
        return pd.Series(r)
    return j.groupby(by, observed=True)[[c for c in j.columns if c not in by]].apply(one)


def round_trip(j: pd.DataFrame) -> pd.DataFrame:
    """每个滑点档：买单平均成本 + 卖单平均成本（大盘涨跌抵消），除以 2 得到单边，与引擎假设对照；标准误按交易日聚类。"""
    rows = []
    for tier, g in j.groupby("tier_bp"):
        for m in WINDOWS:
            d = {s: x.groupby("date").apply(lambda y, m=m: np.average(y[f"cost_bp_{m}"], weights=y["weight"]), include_groups=False)
                 for s, x in g.groupby("side")}
            if len(d) < 2:
                continue
            both = pd.concat(d, axis=1, join="inner").sum(axis=1) / 2
            rows.append({"tier_bp": tier, "minutes": m, "measured_oneway_bp": both.mean(),
                         "se_bp": both.std(ddof=1) / np.sqrt(len(both)) if len(both) > 1 else np.nan, "n_days": len(both)})
    return pd.DataFrame(rows, columns=["tier_bp", "minutes", "measured_oneway_bp", "se_bp", "n_days"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--orders", type=Path, required=True, help="列：date(int), code(6 位), side(buy/sell), tier_bp, weight(占组合净值)")
    ap.add_argument("--minutes", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--years", default="")
    a = ap.parse_args()
    o = pd.read_parquet(a.orders)
    if (o["date"] >= HOLDOUT_FROM).any():
        raise SystemExit("订单里有留出期（>= 2025-07-01）的日期，拒绝运行")
    a.out.mkdir(parents=True, exist_ok=True)
    if (a.out / "slippage.json").exists():
        raise SystemExit("slippage.json 已存在，不覆盖")
    years = [int(y) for y in a.years.split(",")] if a.years else sorted((o["date"] // 10000).unique())
    t0, parts = time.time(), []
    for y in years:
        by_day = {int(d): g for d, g in o[o["date"] // 10000 == y].groupby("date")}
        got = set()
        for d, bars in iter_days(a.minutes, y, {d: set(g["code"]) for d, g in by_day.items()}):
            parts.append(match(by_day[d], day_metrics(bars)))
            got.add(d)
        print(f"{y}: 订单日 {len(by_day)}，读到 {len(got)}，缺 {sorted(set(by_day) - got)[:5]}  {time.time() - t0:.0f}s", flush=True)
    j = pd.concat(parts, ignore_index=True)
    ok = j["unit_ok"].eq(True) & (j["first_minute"] <= 1) & j[[f"cost_bp_{w}" for w in WINDOWS]].notna().all(axis=1)
    j["year"] = j["date"] // 10000
    rt = round_trip(j[ok])
    rt.to_csv(a.out / "round_trip.csv", index=False)
    summarise(j[ok], ["side", "tier_bp"]).to_csv(a.out / "by_side_tier.csv")
    summarise(j[ok], ["year", "side"]).to_csv(a.out / "by_year_side.csv")
    info = {"orders": len(j), "used": int(ok.sum()), "no_minute_data": int(j["open"].isna().sum()), "windows": WINDOWS,
            "seconds": round(time.time() - t0), "round_trip": rt.round(3).to_dict("records")}
    (a.out / "slippage.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"订单 {info['orders']}，可用 {info['used']}，没有分钟线 {info['no_minute_data']}\n单边成本（bp，买卖平均）对照引擎假设：")
    print(rt.pivot(index="tier_bp", columns="minutes", values="measured_oneway_bp").round(1).to_string())


if __name__ == "__main__":
    main()


__all__ = ["day_metrics", "effective_spread", "iter_days", "match", "minutes_since_open", "round_trip", "summarise"]
