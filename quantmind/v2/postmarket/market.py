"""quantmind.v2.postmarket.market — 市场回顾（公开数据，as_of 收盘及以前）.

- 指数：数据湖 index_daily ∪ index_daily_extra 的收盘，当日与近 N 个交易日涨跌（证据 tushare:index_daily:<代码>:<日期>）；
- 广度：当天每日运行的 m_market（上涨家数占比、站上 MA20 / MA60 占比、20 日新高新低；证据 market:<日期>），
  没有运行日就写"—"和原因（不重算，避免和当天展示的不一致）；
- 涨跌停：当天 F1 的收盘涨停 / 跌停家数（证据 f1:<日期>）；
- 态势：Alpha 的 regime_day（证据 calc:regime:<文件>:<日期>）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd


def index_moves(closes: dict[str, pd.Series], names: dict[str, str], d, lookback: int) -> list[dict]:
    """closes：指数代码 → 收盘序列（index = 交易日）。只用 d 及以前的数据。"""
    d = pd.Timestamp(d)
    out = []
    for code, name in names.items():
        s = closes.get(code)
        s = None if s is None else s[s.index <= d].dropna()
        if s is None or s.empty or s.index[-1] != d:
            out.append({"code": code, "name": name, "close": None, "ret_1d": None, f"ret_{lookback}d": None,
                        "reason": "当天没有这个指数的收盘" if s is not None and len(s) else "数据湖里没有这个指数"})
            continue
        r1 = float(s.iloc[-1] / s.iloc[-2] - 1) * 100 if len(s) > 1 else None
        rn = float(s.iloc[-1] / s.iloc[-1 - lookback] - 1) * 100 if len(s) > lookback else None
        out.append({"code": code, "name": name, "close": float(s.iloc[-1]), "ret_1d": r1, f"ret_{lookback}d": rn,
                    "unit": "%", "evidence_id": f"tushare:index_daily:{code}:{d.strftime('%Y%m%d')}"})
    return out


def breadth(m: dict | None, d) -> dict:
    if not m:
        return {"status": "missing", "reason": "当天没有每日运行的 m_market 产物"}
    b = m.get("breadth") or {}
    if b.get("status"):
        return {"status": "missing", "reason": f"m_market 广度：{b.get('status')}"}
    return {"status": "ok", "evidence_id": f"market:{pd.Timestamp(d).date()}", "n": b.get("n"),
            "up_share_pct": None if b.get("up_share") is None else b["up_share"] * 100,
            "above_ma20_share_pct": None if b.get("above_ma20_share") is None else b["above_ma20_share"] * 100,
            "above_ma60_share_pct": None if b.get("above_ma60_share") is None else b["above_ma60_share"] * 100,
            "new_high_20d": b.get("new_high_20d"), "new_low_20d": b.get("new_low_20d"),
            "margin_chg_5d_pct": None if (m.get("margin") or {}).get("chg_5d") is None else m["margin"]["chg_5d"] * 100}


def limits(f1: pd.DataFrame | None, d) -> dict:
    if f1 is None:
        return {"status": "missing", "reason": "当天没有每日运行的 F1 产物"}
    return {"status": "ok", "evidence_id": f"f1:{pd.Timestamp(d).date()}",
            "limit_up_close": int(f1["limit_up_close"].astype(bool).sum()),
            "limit_down_close": int(f1["limit_down_close"].astype(bool).sum()),
            "suspended": int(f1["suspended"].astype(bool).sum()), "n": int(len(f1))}


# ---------------------------------------------------------------------------- 默认数据源
def lake_index_closes(codes) -> dict[str, pd.Series]:
    from quantmind.v2.holdings.prices import _lake_index
    return {c: s for c in codes if (s := _lake_index(c)) is not None}


def run_m_market(d) -> dict | None:
    from quantmind.v2.exits.providers import day_outputs
    o = day_outputs(d) or {}
    return json.loads(Path(o["m"]).read_text(encoding="utf-8")) if "m" in o else None


def run_f1(d) -> pd.DataFrame | None:
    from quantmind.v2.exits.providers import day_outputs
    o = day_outputs(d) or {}
    return pd.read_parquet(o["f1"], columns=["limit_up_close", "limit_down_close", "suspended"]) if "f1" in o else None


def regime(d) -> dict:
    from quantmind.v2.assistant.tools import default_regime
    x = default_regime(str(pd.Timestamp(d).date()))
    return x.get("record") or {"status": "missing", "reason": x.get("error")}
