"""T-064：分钟线实测滑点（合成分钟线，手算核对）。"""
from __future__ import annotations

import io
import json
import sys
import tarfile

import numpy as np
import pandas as pd
import pytest

from quantmind.research.a1min import slippage as sl

HHMM = [931 + i for i in range(29)] + [1000 + i for i in range(60)] + [1100 + i for i in range(31)] + [1301 + i for i in range(59)] + [1400 + i for i in range(60)] + [1500]


def bars(date: int, code: str, price: np.ndarray, *, lots: bool = False, vol: float = 1000.0) -> pd.DataFrame:
    p = np.asarray(price, float)
    return pd.DataFrame({"code": code, "stime": [date * 10**9 + t * 100_000 for t in HHMM], "open": np.r_[p[0], p[:-1]], "high": p * 1.001,
                         "low": p * 0.999, "close": p, "volume": vol / (100 if lots else 1), "amount": p * vol})


def test_minutes_skip_the_lunch_break():
    t = np.array([20240102_0930_00_000, 20240102_0931_00_000, 20240102_1130_00_000, 20240102_1301_00_000, 20240102_1500_00_000])
    assert sl.minutes_since_open(t).tolist() == [0, 1, 120, 121, 240]
    assert len(HHMM) == 240


@pytest.mark.parametrize("lots", [False, True])
def test_window_vwap_and_units(lots):
    p = np.r_[np.full(5, 10.0), np.full(10, 10.2), np.full(225, 10.5)]
    r = sl.day_metrics(bars(20240102, "600000", p, lots=lots)).loc["600000"]
    assert r["unit_ok"] and r["open"] == 10.0 and r["vwap_5"] == pytest.approx(10.0)
    assert r["vwap_15"] == pytest.approx((5 * 10 + 10 * 10.2) / 15)
    assert r["amount_15"] == pytest.approx((5 * 10 + 10 * 10.2) * 1000)


def test_cost_sign_and_participation():
    day = sl.day_metrics(bars(20240102, "600000", np.r_[np.full(1, 10.0), np.full(239, 10.1)]))
    o = pd.DataFrame({"date": 20240102, "code": ["600000"] * 2, "side": ["buy", "sell"], "tier_bp": 5.0, "weight": 0.01})
    j = sl.match(o, day)
    want = ((10.0 + 4 * 10.1) / 5 / 10 - 1) * 1e4
    assert j["cost_bp_5"].tolist() == pytest.approx([want, -want])                    # 上涨对买单不利、对卖单有利，买卖相加抵消
    assert j.loc[0, "part_5_1e+06"] == pytest.approx(1e4 / ((10.0 + 4 * 10.1) * 1000)) and j.loc[0, "half_tick_bp"] == pytest.approx(5)


def test_effective_spread_recovers_a_known_spread():
    rng = np.random.default_rng(0)
    n, s = 40_000, 20e-4
    mid = np.cumsum(rng.normal(0, 1e-4, (n, 30)).ravel()).reshape(n, 30)                # 每分钟 30 笔，买卖价各偏半个价差
    trade = mid + s / 2 * rng.choice([-1, 1], (n, 30))
    b = pd.DataFrame({"code": "600000", "close": np.exp(trade[:, -1]), "high": np.exp(trade.max(1)), "low": np.exp(trade.min(1))})
    assert sl.effective_spread(b).loc["600000"] == pytest.approx(20, rel=0.1)


def test_round_trip_cancels_the_market_move():
    """两只股票同涨 1%：买单吃亏、卖单占便宜，相加后只剩人为加上的 8 bp 单边成本。"""
    rows = []
    for d in (20240102, 20240104, 20240108):
        for side, extra in (("buy", 108.0), ("sell", -92.0)):
            rows.append({"date": d, "side": side, "tier_bp": 15.0, "weight": 0.01, **{f"cost_bp_{w}": extra for w in sl.WINDOWS}})
    r = sl.round_trip(pd.DataFrame(rows))
    assert (r["measured_oneway_bp"] == 8).all() and (r["n_days"] == 3).all() and (r["se_bp"] == 0).all()


def write_tar(path, days: dict[int, pd.DataFrame]) -> None:
    with tarfile.open(path, "w") as tar:
        for d, b in days.items():
            buf = io.BytesIO()
            b.to_parquet(buf)
            info = tarfile.TarInfo(f"{str(d)[:4]}/{d}.parquet")
            info.size = buf.getbuffer().nbytes
            buf.seek(0)
            tar.addfile(info, buf)


def test_iter_days_filters_and_stops_early(tmp_path):
    days = {d: pd.concat([bars(d, c, np.full(240, 10.0)) for c in ("600000", "000001")]) for d in (20240102, 20240103, 20240104)}
    write_tar(tmp_path / "2024.tar", days)
    raw = (tmp_path / "2024.tar").read_bytes()
    (tmp_path / "2024.tar").write_bytes(raw[: raw.index(b"2024/20240104")] + b"x" * 512)                # 之后的内容损坏也不影响
    got = list(sl.iter_days(tmp_path, 2024, {20240103: {"000001"}}))
    assert [d for d, _ in got] == [20240103] and set(got[0][1]["code"]) == {"000001"}


def test_command_line_end_to_end(tmp_path, monkeypatch):
    p = np.linspace(10, 10.4, 240)
    days = {d: pd.concat([bars(d, c, p * k) for c, k in (("600000", 1.0), ("000001", 2.0), ("300001", 3.0))]) for d in (20240102, 20240103, 20240104)}
    days[20240103]["stime"] = days[20240103]["stime"].astype(str)                       # 有的文件 stime 是字符串
    write_tar(tmp_path / "2024.tar", days)
    o = pd.DataFrame({"date": [20240102, 20240102, 20240103, 20240103, 20240103], "code": ["600000", "000001", "600000", "000001", "688999"],
                      "side": ["buy", "sell", "sell", "buy", "buy"], "tier_bp": 5.0, "weight": 0.003})
    o.to_parquet(tmp_path / "o.parquet")

    def run(out):
        monkeypatch.setattr(sys, "argv", ["x", "--orders", str(tmp_path / "o.parquet"), "--minutes", str(tmp_path), "--out", str(tmp_path / out)])
        sl.main()

    run("r")
    r = json.loads((tmp_path / "r/slippage.json").read_text())
    assert (r["orders"], r["used"], r["no_minute_data"]) == (5, 4, 1)
    assert all(abs(x["measured_oneway_bp"]) < 1e-6 for x in r["round_trip"])             # 两只走势相同，买卖抵消
    with pytest.raises(SystemExit):
        run("r")
    o.assign(date=20250701).to_parquet(tmp_path / "o.parquet")
    with pytest.raises(SystemExit, match="留出期"):
        run("r2")
