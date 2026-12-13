"""手机导出里图表用的序列数据（S1，设计见 docs/v2/prereg/S1_export_series.md）.

合成数据：在 test_mobile_export 的合成环境上再加纸面账本、指数、个股行情（临时目录）。个人目录的审计钩子照挂。
真实公开行情：只读 lake（日历、日线、复权因子、指数），要显式打开（QM_SERIES_REAL_LAKE=1），缺省不碰。
"""
from __future__ import annotations

import json
import math
import os
import re
import resource
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml
from test_mobile_export import (
    CANARY,
    FROZEN,
    LATER,
    NOW,
    PREV,
    D,
    all_bytes,
    doc,
    make_world,
    no_personal_dir,  # noqa: F401  个人目录的审计钩子：这个文件里的每个测试也都挂着
    paper_control,
)

from quantmind.v2.decision_ledger.chain import Chain
from quantmind.v2.decision_ledger.freeze import make_item
from quantmind.v2.decision_ledger.privacy import find_violation
from quantmind.v2.decision_ledger.timing import Calendar, iso
from quantmind.v2.forward import paper_control as pcm
from quantmind.v2.mobile_export import build, core, series
from quantmind.v2.mobile_export import sources as src
from quantmind.v2.mobile_export.__main__ import run_export

LONG = [str(d.date()) for d in pd.bdate_range("2023-01-02", "2027-04-30")]          # 比 test_mobile_export 的日历长：够 60 日窗口和 600 天的账本
LEDGER_DAYS = [d for d in LONG if "2026-10-28" <= d <= D]                           # 8 个交易日
NEXT = LONG[LONG.index(D) + 1]                                                      # 数据日的下一个交易日
POOL_EW = -0.0123                                                                   # 合成的池子等权收益（summarize 由调用方传入）
BASE = {"aum_1e5": 123400.0, "aum_1e6": 1234000.0, "aum_1e7": 12340000.0}           # 起始规模：只许做除数，不许出现在导出里
FACTORS = {"aum_1e5": [1.0, 0.99874, 1.01236, 0.9954, 0.9811, 0.99, 1.0045, 0.95],
           "aum_1e6": [1.0, 1.0, 0.98, 0.97, 0.99, 1.02, 1.01, 0.9],
           "aum_1e7": [1.0, 1.001, 1.002, 1.003, 1.004, 1.005, 1.006, 1.007]}
TRADES = {"aum_1e5": [("2026-10-29", "buy", 0.5), ("2026-11-04", "sell", 0.2)], "aum_1e6": [("2026-10-29", "buy", 0.8)], "aum_1e7": []}
MONEY_CANARY = ["123400", "1234000", "12340000", "123244", "61700", "27182818"]     # 起始规模、某天的净值、成交额、没读的现金列
WINDOW = LONG[LONG.index(D) - 59:LONG.index(D) + 1]
SPLIT = WINDOW[30]                                                                  # 600109.SH 这一天一拆二：收盘减半，复权因子翻倍
SUSPENDED = WINDOW[10:13]                                                           # 600000.SH 停牌三天


def _index_frame(days: list[str], dip: str | None = None) -> pd.DataFrame:
    close = [(4000.0 + 7.0 * i + 13.0 * math.sin(i)) * (0.9 if d == dip else 1.0) for i, d in enumerate(days)]
    # 开盘和收盘拉开差距，而且每天不一样（Judge J16）：开盘恒等于收盘减 3 时，拿开盘价当收盘价算出来的线四位小数内看不出差别
    opens = [c * (1 + 0.004 * math.cos(1.7 * i)) - 3.0 for i, c in enumerate(close)]
    return pd.DataFrame({"ts_code": "000300.SH", "trade_date": [d.replace("-", "") for d in days], "open": opens, "close": close})


def write_ledger(paths: src.Paths, days: list[str], factors: dict, trades: dict | None = None, dip: str | None = None) -> None:
    """合成的纸面账本、指数和与之对得上的 paper_control.json。金额金丝雀埋在净值、成交额和导出不读的现金列里。"""
    trades = TRADES if trades is None else trades
    idx_days = [d for d in LONG if days[0] <= d <= "2026-11-13"]                     # 指数比账本多几天：数据日之后的不许带出去
    other = pd.DataFrame({"ts_code": "000905.SH", "trade_date": [d.replace("-", "") for d in idx_days], "open": 1.0, "close": 987654.32})
    pd.concat([_index_frame(idx_days, dip), other]).to_parquet(paths.lake / "index_daily.parquet")
    idx = series.read_index(paths.lake)
    exec_cfg = yaml.safe_load(pcm.FORMAL.read_text(encoding="utf-8"))["execution"]
    rep = paper_control(D)
    for key, base in BASE.items():
        d = paths.data_root / "ledger" / f"formal_{key}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text(json.dumps({"aum": base, "as_of": days[-1], "account": "金丝雀账户甲"}, ensure_ascii=False), encoding="utf-8")
        eq = [base * f for f in factors[key]]
        pd.DataFrame({"date": pd.to_datetime(days), "equity": eq, "cash": 27182818.0, "market_value": 31415926.0}).to_parquet(d / "daily.parquet")
        tr = pd.DataFrame([{"date": pd.Timestamp(day), "side": side, "gross": base * frac, "ticker": "688999.SH", "shares": 31415926}
                           for day, side, frac in trades[key]], columns=["date", "side", "gross", "ticker", "shares"])
        tr.to_parquet(d / "trades.parquet")
        di = pd.DatetimeIndex(pd.to_datetime(days))
        ctl = pcm.replay(di, base, pcm.net_flows(tr), idx, exec_cfg)
        # 增补 G4：每档汇总由真实的 paper_control.summarize 算（和生产同一个函数），不逐个手填：account_minus_control、avg_exposure、
        # control_fees 才和合成账本对得上。aum 和夹具里的金额金丝雀照旧留着
        first = pd.Timestamp(trades[key][0][0]) if trades[key] else None
        rep["tiers"][key] |= pcm.summarize(pd.Series(eq, index=di), ctl, idx, base, first, exec_cfg, POOL_EW) | {
            "start": days[0], "end": days[-1], "n_days": len(days), "first_trade": trades[key][0][0] if trades[key] else None}
    p = paths.data_root / "v2/paper_control" / days[-1] / "paper_control.json"
    p.write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")


def max_dd(levels: list[float]) -> float:
    """最大回撤的独立算法（不用 pandas）：相对此前最高点，小数。"""
    out, peak = 0.0, -math.inf
    for x in levels:
        peak = max(peak, x)
        out = min(out, x / peak - 1)
    return out


def full_line(key: str, days: list[str], trades: list, idx: pd.DataFrame) -> list[float]:
    """满仓指数的独立手算：首笔成交日之前是 1；之后是 (1 − 费用占比) × 当天收盘 ÷ 首笔成交日开盘。费用 = 佣金（有最低）加 5 bp 滑点。"""
    cfg = yaml.safe_load(pcm.FORMAL.read_text(encoding="utf-8"))["execution"]
    base = BASE[key]
    fee = max(float(cfg["commission_rate"]) * base, float(cfg["min_commission"])) + 5.0 / 1e4 * base
    first = min(t[0] for t in trades)
    px0 = float(idx.at[pd.Timestamp(first), "open"])
    return [1.0 if d < first else (base - fee) / base * float(idx.at[pd.Timestamp(d), "close"]) / px0 for d in days]


def stock_rows() -> tuple[pd.DataFrame, pd.DataFrame]:
    """合成的个股日线和复权因子。窗口之前、数据日之后都有行；一只不在名单上的金丝雀代码。"""
    days = [d for d in LONG if "2026-06-01" <= d <= "2026-11-13"]
    px, af = [], []
    for t in ("600109.SH", "600000.SH", "000001.SZ", "688999.SH", "300001.SZ"):
        for i, d in enumerate(days):
            if t == "600000.SH" and d in SUSPENDED:
                continue
            if t == "000001.SZ" and d >= D:                       # 这只票的行情只到前一天
                continue
            close, factor = 10.0 + 0.03 * i + (0.5 if i % 7 == 0 else 0.0), 1.5
            if t == "600109.SH" and d >= SPLIT:
                close, factor = close / 2, 3.0
            if t == "300001.SZ":
                close = 987654.32
            px.append({"ts_code": t, "trade_date": pd.Timestamp(d), "close": close, "amount": 31415926.0})
            af.append({"ts_code": t, "trade_date": pd.Timestamp(d), "adj_factor": factor})
    return pd.DataFrame(px), pd.DataFrame(af)


def write_stocks(paths: src.Paths, row_group_size: int = 100) -> None:
    px, af = stock_rows()
    px.sort_values(["ts_code", "trade_date"]).to_parquet(paths.lake / "daily.parquet", row_group_size=row_group_size)       # 多个行组，按代码排，和 lake 一样
    af.sort_values(["ts_code", "trade_date"]).to_parquet(paths.lake / "adj_factor.parquet", row_group_size=row_group_size)


def add_history(paths: src.Paths) -> None:
    """往链上补几条更早的冻结事件：个股走势上的标记从这里来。"""
    cal = Calendar(LONG)
    ch = Chain(paths.ledger_dir, clock=lambda: FROZEN)

    def ev(d: str, section: str, items: list, status: str = "ok") -> dict:
        return {"kind": "freeze", "key": f"freeze:{d}:{section}", "decision_date": d, "section": section, "status": status,
                "next_session": cal.next_session(d), "result_visible_at": iso(cal.result_visible_at(d)), "items": items, "context": {},
                "source": {"kind": "file"}, "shown_to_user": True, "computed_at_freeze": False}
    ch.append(ev(PREV, "premarket", [make_item(PREV, "premarket", "600109.SH", "candidate", "buy", "none", name="国金证券", rationale="靠前")]))
    ch.append(ev(PREV, "paper_orders", [make_item(PREV, "paper_orders", "600109.SH", "buy", "buy", "buy", name="国金证券", rationale="买入")]))
    ch.append(ev(WINDOW[40], "veto", [make_item(WINDOW[40], "veto", "600109.SH", "veto", "sell", "none", rationale="否决命中")]))        # 否决段不算
    ch.append(ev(WINDOW[41], "premarket", [make_item(WINDOW[41], "premarket", "600109.SH", "candidate", "buy", "none", rationale="没冻结成")],
                 status="missing"))                                                                                                    # 不是 ok 的不算
    ch.append(ev(WINDOW[0], "brain", [make_item(WINDOW[0], "brain", "600109.SH", "caution", "risk", "none", rationale="留意")]))          # 窗口第一天：算
    ch.append(ev(LONG[LONG.index(D) - 60], "brain", [make_item(LONG[LONG.index(D) - 60], "brain", "600109.SH", "caution", "risk", "none",
                                                               rationale="窗口之外")]))                                               # 窗口之外：不算


@pytest.fixture
def world(tmp_path):
    paths = make_world(tmp_path)
    write_ledger(paths, LEDGER_DAYS, FACTORS)
    write_stocks(paths)
    add_history(paths)
    return paths


def export(paths, now=NOW, **kw):
    return run_export(paths, cal=Calendar(LONG), clock=lambda: now, **kw)


def text_blob(root: Path) -> bytes:
    """全部导出文件的字节，去掉哈希（16 位以上的十六进制串）：哈希是随机的，偶尔会碰巧含有金丝雀那几个数字。"""
    return b"".join(re.sub(rb"[0-9a-f]{16,}", b"#", b) for b in all_bytes(root).values())


PROGRAM_WORDS = ("写出", "序列", "整块", "这部分", "没有给出", "没有生成出来", "（", "Error", "Exception", "parquet", "json", "_", "/")


def assert_reads_like_a_sentence_for_the_user(note: str) -> None:
    """增补 C1：原因是写给用户看的：以“暂时不画”结尾，没有程序的词、异常类型名、路径、字段名，过得了隐私闸。"""
    assert isinstance(note, str) and note.endswith("暂时不画"), note
    for w in PROGRAM_WORDS:
        assert w not in note, (w, note)
    assert "导出" not in note.replace("导出前的数值检查", "").replace("导出前的隐私检查", ""), note
    assert find_violation({"note": note}) is None, note


def paper(paths) -> dict:
    return doc(paths, "judge/paper_summary.json")


def dd_pct(levels: list[float]) -> list[float]:
    """回撤的独立算法（不用 pandas）：相对此前最高点的百分比。"""
    out, peak = [], -math.inf
    for x in levels:
        peak = max(peak, x)
        out.append(round((x / peak - 1) * 100, 2) + 0.0)
    return out


# ---------------------------------------------------------------------------- 纸面净值
def test_paper_series_is_a_normalised_index_starting_at_one(world):
    res = export(world)
    assert res["blocked"] == [] and res["statuses"] == {"ok": 18, "missing": 2}          # 文件个数和状态与没有序列时一样
    pp = paper(world)
    assert pp["status"] == "ok" and pp["data"]["series_note"] == series.PAPER_NOTE
    s = pp["data"]["series"]
    assert s["dates"] == LEDGER_DAYS and s["start"] == "2026-10-28" and s["end"] == D
    assert (s["base"], s["n_days"], s["n_points"], s["sampled_every"], s["max_points"]) == (1.0, 8, 8, 1, 260)
    assert sorted(s["tiers"]) == ["paper_a", "paper_b", "paper_c"] == sorted(pp["data"]["tiers"])         # 化名，和汇总数同一套键
    a = s["tiers"]["paper_a"]
    assert a["account"] == [1.0, 0.9987, 1.0124, 0.9954, 0.9811, 0.99, 1.0045, 0.95]                   # 四位小数，起点 1.0000
    assert a["account_dd_pct"] == dd_pct(FACTORS["aum_1e5"]) == [0.0, -0.13, 0.0, -1.68, -3.09, -2.21, -0.78, -6.16]
    assert s["tiers"]["paper_b"]["account"] == [round(x, 4) for x in FACTORS["aum_1e6"]]
    assert s["tiers"]["paper_b"]["account_dd_pct"] == dd_pct(FACTORS["aum_1e6"])
    for t in s["tiers"].values():
        assert t["account"][0] == 1.0 and t["control"][0] == 1.0 and t["account_dd_pct"][0] == 0.0
        assert all(len(v) == 8 for v in t.values() if v is not None) and all(x <= 0 for x in t["account_dd_pct"] + t["control_dd_pct"])
        assert sorted(t) == ["account", "account_dd_pct", "control", "control_dd_pct", "full_index"]
        for v in t["account"] + t["control"]:
            assert v == round(v, 4)
        for v in t["account_dd_pct"] + t["control_dd_pct"]:
            assert v == round(v, 2)
    # 没有成交的那一档：对照账户一分钱没买，始终是 1.0000，回撤是 0
    assert s["tiers"]["paper_c"]["control"] == [1.0] * 8 and s["tiers"]["paper_c"]["control_dd_pct"] == [0.0] * 8
    # 最后一点和同一文件里的汇总数是同一个数
    for name, t in s["tiers"].items():
        summ = pp["data"]["tiers"][name]
        assert abs(t["account"][-1] - 1 - summ["account_ret"]) < 6e-5 and abs(t["control"][-1] - 1 - summ["control_ret"]) < 6e-5
    assert not re.search(r"-0\.0[,\]]", json.dumps(s))                                  # 不写 -0.0


def test_paper_control_line_is_the_mirror_account_from_the_shared_code(world):
    """对照 = forward/paper_control.replay 用同一份输入算出来的净值，除以起始规模。另外手算一档核对。"""
    export(world)
    s = paper(world)["data"]["series"]
    idx = series.read_index(world.lake)
    exec_cfg = yaml.safe_load(pcm.FORMAL.read_text(encoding="utf-8"))["execution"]
    for key, name in (("aum_1e5", "paper_a"), ("aum_1e6", "paper_b")):
        tr = pd.read_parquet(world.data_root / "ledger" / f"formal_{key}" / "trades.parquet")
        ctl = pcm.replay(pd.DatetimeIndex(pd.to_datetime(LEDGER_DAYS)), BASE[key], pcm.net_flows(tr), idx, exec_cfg)
        want = [round(float(x) / BASE[key], 4) for x in ctl["equity"]]
        assert s["tiers"][name]["control"] == want and s["tiers"][name]["control_dd_pct"] == dd_pct([float(x) / BASE[key] for x in ctl["equity"]])
        assert len(set(want)) > 3                                                         # 不是一条平线
    # 手算 paper_b：10-29 开盘把 80% 的钱换成指数（扣佣金和 5 bp 滑点），之后跟着指数收盘走
    base, rate, floor = BASE["aum_1e6"], float(exec_cfg["commission_rate"]), float(exec_cfg["min_commission"])
    value = 0.8 * base
    fee = max(rate * value, floor) + 5.0 / 1e4 * value
    units, cash = value / float(idx["open"].iloc[1]), base - value - fee
    hand = [1.0] + [round((cash + units * float(c)) / base, 4) for c in idx["close"].iloc[1:8]]
    assert s["tiers"]["paper_b"]["control"] == hand


def test_full_index_line_is_the_same_quantity_as_full_hs300_ret(world):
    """增补 A3：满仓指数线和旁边的 full_hs300_ret 是同一口径（首笔成交日开盘全部买入、扣费），最后一点就是那个数。"""
    export(world)
    pp = paper(world)["data"]
    s = pp["series"]
    assert "benchmark" not in s and "benchmark_name" not in s and s["full_index_name"] == series.FULL_INDEX_NAME and s["dates"][-1] == D
    idx = series.read_index(world.lake)
    for key, name in (("aum_1e5", "paper_a"), ("aum_1e6", "paper_b")):
        line = s["tiers"][name]["full_index"]
        assert line == [round(x, 4) for x in full_line(key, LEDGER_DAYS, TRADES[key], idx)] and line[0] == 1.0 and line[1] != 1.0
        assert abs(line[-1] - 1 - pp["tiers"][name]["full_hs300_ret"]) < 6e-5
        # Judge J16：线上每一天用的是当天收盘，不是当天开盘。两种算法在合成数据上至少有 4 天差到四位小数以上
        first = TRADES[key][0][0]
        scale = line[LEDGER_DAYS.index(first)] / float(idx.at[pd.Timestamp(first), "close"])
        by_open = [1.0 if d < first else round(scale * float(idx.at[pd.Timestamp(d), "open"]), 4) for d in LEDGER_DAYS]
        assert sum(a != b for a, b in zip(line, by_open, strict=True)) >= 4
    # 手算一个数：10-29 开盘买入，费用是万分之 2.5 的佣金加 5 bp 滑点；到 11-06 收盘
    frame = _index_frame([d for d in LONG if "2026-10-28" <= d <= "2026-11-13"])
    want = (1 - 0.00025 - 0.0005) * frame["close"].iloc[7] / frame["open"].iloc[1]
    assert s["tiers"]["paper_b"]["full_index"][-1] == round(want, 4)
    # 旧口径（从账本第一天收盘起算、不扣费）是另一个数
    assert abs(frame["close"].iloc[7] / frame["close"].iloc[0] - want) > 1e-4
    # 没有成交的那一档：汇总数是空，线也是空，不是一条 1.0 的平线
    assert s["tiers"]["paper_c"]["full_index"] is None and pp["tiers"]["paper_c"]["full_hs300_ret"] is None


def test_deepest_drawdown_on_the_chart_equals_the_summary_number(world):
    export(world)
    pp = paper(world)["data"]
    for name, t in pp["series"]["tiers"].items():
        assert abs(min(t["account_dd_pct"]) / 100 - pp["tiers"][name]["account_max_dd"]) < 6e-5
        assert abs(min(t["control_dd_pct"]) / 100 - pp["tiers"][name]["control_max_dd"]) < 6e-5
    assert pp["tiers"]["paper_a"]["account_max_dd"] == max_dd(FACTORS["aum_1e5"]) and pp["series"]["extra_points"] == 0


def test_no_money_figure_from_the_paper_ledger_leaves_the_process(world, tmp_path):
    export(world)
    export(world, now=LATER)
    # 哈希（16 位以上的十六进制串）先去掉：它们是随机的，偶尔会碰巧含有金丝雀那几个数字
    files = {name: re.sub(rb"[0-9a-f]{16,}", b"#", b) for name, b in all_bytes(world.out_root).items()}
    blob = b"".join(files.values())
    assert b'"series"' in blob and b'"prices"' in blob
    for c in MONEY_CANARY + CANARY:
        assert c.encode() not in blob, c
    for key in (b"aum", b"equity", b"gross", b"market_value", b'"cash"', b"formal_", b"1e5", b"index_daily", b"daily.parquet", b"000300", b"000905"):
        for name, b in files.items():
            if "/ops/" not in name:
                assert key not in b, (name, key)
    # 序列里每一个数都在比值的范围里：没有哪个数大到可能是金额
    s = paper(world)["data"]["series"]
    for t in s["tiers"].values():
        assert all(0.01 <= x <= 100 for x in t["account"] + t["control"]) and all(-100 <= x <= 0 for x in t["account_dd_pct"] + t["control_dd_pct"])


def test_range_guard_refuses_anything_that_is_not_a_ratio():
    assert series._nums([1.0, 0.99874], series.LEVEL, 4) == [1.0, 0.9987]
    for bad in ([123244.5], [100.01], [0.0], [float("nan")], [float("inf")], [-1.0]):
        with pytest.raises(series.Unavailable):
            series._nums(bad, series.LEVEL, 4)
    for bad in ([0.01], [-100.5], [5.0]):
        with pytest.raises(series.Unavailable):
            series._nums(bad, series.DRAWDOWN, 2)
    for bad in ([-100.0], [5000.1], [987654.32]):
        with pytest.raises(series.Unavailable):
            series._nums(bad, series.PCT, 2)
    assert series._nums([-0.004], series.DRAWDOWN, 2) == [0.0] and str(series._nums([-0.004], series.DRAWDOWN, 2)[0]) == "0.0"


@pytest.mark.parametrize("label", ["meta_base_wrong", "summary_account", "summary_control", "tier_dates", "ledger_older", "no_ledger", "no_index",
                                   "index_gap", "bad_trades", "daily_older", "summary_dd", "summary_control_dd", "summary_full",
                                   "summary_full_missing", "summary_full_extra", "key_newline", "first_day_trade", "first_day_level",
                                   "ledger_newer", "ledger_as_of_not_a_date", "daily_newer"])
def test_paper_series_is_withheld_with_a_reason_and_the_summary_is_untouched(world, label):
    led = world.data_root / "ledger"
    pcp = world.data_root / "v2/paper_control" / D / "paper_control.json"
    rep = json.loads(pcp.read_text(encoding="utf-8"))
    if label == "meta_base_wrong":                 # 起始规模写小了一千倍：比值成了一千左右，第一天的净值就不等于起始规模（增补 B2 的检查先拦下）
        (led / "formal_aum_1e5/meta.json").write_text(json.dumps({"aum": 123.4, "as_of": D}), encoding="utf-8")
    elif label == "summary_account":
        rep["tiers"]["aum_1e6"]["account_ret"] += 0.0002
    elif label == "summary_control":
        rep["tiers"]["aum_1e5"]["control_ret"] -= 0.0002
    elif label == "tier_dates":
        df = pd.read_parquet(led / "formal_aum_1e7/daily.parquet").iloc[1:]
        df.to_parquet(led / "formal_aum_1e7/daily.parquet")
    elif label == "ledger_older":
        (led / "formal_aum_1e6/meta.json").write_text(json.dumps({"aum": BASE["aum_1e6"], "as_of": PREV}), encoding="utf-8")
    elif label == "ledger_newer":                  # 增补 D3（Judge P3-J）：补导出旧的一天，账本已经走到了下一天
        (led / "formal_aum_1e6/meta.json").write_text(json.dumps({"aum": BASE["aum_1e6"], "as_of": NEXT}), encoding="utf-8")
    elif label == "ledger_as_of_not_a_date":
        (led / "formal_aum_1e6/meta.json").write_text(json.dumps({"aum": BASE["aum_1e6"], "as_of": 12345}), encoding="utf-8")
    elif label == "daily_newer":                   # meta 说是数据日，每日净值却多出了下一天
        df = pd.read_parquet(led / "formal_aum_1e5/daily.parquet")
        extra = df.iloc[[-1]].assign(date=pd.Timestamp(NEXT))
        pd.concat([df, extra], ignore_index=True).to_parquet(led / "formal_aum_1e5/daily.parquet")
    elif label == "no_ledger":
        (led / "formal_aum_1e7/meta.json").unlink()
    elif label == "no_index":
        (world.lake / "index_daily.parquet").unlink()
    elif label == "index_gap":
        x = pd.read_parquet(world.lake / "index_daily.parquet")
        x[x["trade_date"] != "20261103"].to_parquet(world.lake / "index_daily.parquet")
    elif label == "daily_older":                   # Judge J23：meta 说是数据日，日序列却停在前一天
        df = pd.read_parquet(led / "formal_aum_1e5/daily.parquet").iloc[:-1]
        df.to_parquet(led / "formal_aum_1e5/daily.parquet")
    elif label == "summary_dd":
        rep["tiers"]["aum_1e5"]["account_max_dd"] -= 0.0002
    elif label == "summary_control_dd":
        rep["tiers"]["aum_1e6"]["control_max_dd"] -= 0.0002
    elif label == "summary_full":
        rep["tiers"]["aum_1e6"]["full_hs300_ret"] += 0.0002
    elif label == "summary_full_missing":
        rep["tiers"]["aum_1e5"]["full_hs300_ret"] = None
    elif label == "summary_full_extra":            # 没有成交的那一档，汇总数却有满仓指数
        rep["tiers"]["aum_1e7"]["full_hs300_ret"] = 0.01
    elif label == "first_day_trade":               # 增补 B2：账本第一天就有成交。汇总数照样写成对得上的，只有这一条前提不成立
        write_ledger(world, LEDGER_DAYS, FACTORS, TRADES | {"aum_1e6": [("2026-10-28", "buy", 0.8)]})
        rep = json.loads(pcp.read_text(encoding="utf-8"))
    elif label == "first_day_level":               # 没有第一天的成交，但第一天的净值不是起始规模
        write_ledger(world, LEDGER_DAYS, FACTORS | {"aum_1e7": [0.999, 1.001, 1.002, 1.003, 1.004, 1.005, 1.006, 1.007]})
        rep = json.loads(pcp.read_text(encoding="utf-8"))
    elif label == "key_newline":                   # 档名末尾带换行：不认，不去拼路径
        rep["tiers"]["aum_1e7\n"] = rep["tiers"].pop("aum_1e7")
    elif label == "bad_trades":
        (led / "formal_aum_1e5/trades.parquet").write_bytes(b"not parquet 987654.32")
    pcp.write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
    res = export(world)
    pp = paper(world)
    assert res["blocked"] == [] and pp["status"] == "ok" and len(pp["data"]["tiers"]) == 3
    assert pp["data"]["series"] is None and pp["data"]["series_note"] and pp["data"]["series_note"] != series.PAPER_NOTE
    assert find_violation(pp) is None
    for bad in ("/", "parquet", "987654", "formal", "aum"):
        assert bad not in pp["data"]["series_note"], pp["data"]["series_note"]
    last, dd, full = ("净值图的最后一点和上面的收益数字对不上，为免误导，这张图暂时不画", "净值图的最大回撤和上面的回撤数字对不上，为免误导，这张图暂时不画",
                      "满仓沪深 300 这条线和上面的数字对不上，为免误导，这张图暂时不画")
    level = "纸面账户开账当天的净值不等于起始规模，净值图的起点定不到 1，这张图暂时不画"
    want = {"ledger_older": f"纸面账户的账本只更新到 {PREV}，还没有到 {D}，净值图暂时不画", "no_ledger": "没有找到纸面账户的账本，净值图暂时不画",
            "no_index": "电脑上没有指数行情的数据，净值图暂时不画", "tier_dates": "三档纸面账户的日期对不齐，净值图暂时不画",
            "ledger_newer": "纸面账户的账本日期和这次的数据日对不上，净值图暂时不画",
            "ledger_as_of_not_a_date": "纸面账户的账本日期和这次的数据日对不上，净值图暂时不画",
            "daily_newer": "纸面账户的每日净值和这次的数据日对不上，净值图暂时不画",
            "summary_account": last, "summary_control": last, "meta_base_wrong": level, "index_gap": series.PAPER_ERROR, "bad_trades": series.PAPER_ERROR,
            "daily_older": f"纸面账户的每日净值还没有更新到 {D}，净值图暂时不画", "summary_dd": dd, "summary_control_dd": dd, "summary_full": full,
            "summary_full_missing": full, "summary_full_extra": full, "key_newline": "没有找到纸面账户的账本，净值图暂时不画",
            "first_day_trade": "纸面账户开账当天就有成交，净值图的起点定不到 1，这张图暂时不画", "first_day_level": level}
    note = pp["data"]["series_note"]
    assert note == want[label]                                          # 增补 C1：逐字是写给用户的那一句
    assert_reads_like_a_sentence_for_the_user(note)
    assert "别的日子" not in note and "还没有到" not in note.replace(f"还没有到 {D}", "")          # 增补 D3：不说“只更新到 下一天，还没有到 数据日”
    # 出错（不是“缺”）的两种：类型名只进 run_export 的结果（导出日志）；ops/health.json 里只多一句固定的人话。别的情形两处都没有
    health_notes = [n for n in doc(world, "ops/health.json")["notes"] if "图表" in n]
    if label in ("index_gap", "bad_trades"):
        assert len(res["chart_errors"]) == 1 and res["chart_errors"][0].startswith("净值图 ") and "987654" not in res["chart_errors"][0]
        assert label != "index_gap" or res["chart_errors"] == ["净值图 ValueError"]
        assert health_notes == [series.CHART_ERRORS_NOTE]
    else:
        assert res["chart_errors"] == [] and health_notes == []


def test_paper_series_when_the_snapshot_is_stale_or_the_summary_is_missing(world):
    export(world, now=LATER)                                           # 数据日落后于应到日：文件是 stale，序列仍是数据日那天的
    pp = paper(world)
    assert pp["status"] == "stale" and pp["data"]["series"]["end"] == D
    (world.data_root / "v2/paper_control" / D / "paper_control.json").unlink()
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    pp = paper(world)
    assert pp["status"] == "missing" and pp["data"] is None            # 宿主文件没有数据时什么都不加


def test_long_history_is_capped_at_260_points_and_drawdown_comes_from_the_full_series(tmp_path):
    paths = make_world(tmp_path)
    days = LONG[LONG.index(D) - 599:LONG.index(D) + 1]
    assert len(days) == 600
    f = [1.0 + 0.0001 * i for i in range(600)]
    f[598] = 1.5                                                       # 倒数第二天冲高：不在抽到的点里，但最后一天的回撤要看得见它
    write_ledger(paths, days, dict.fromkeys(BASE, f), {k: [] for k in BASE})
    export(paths)
    s = paper(paths)["data"]["series"]
    assert s["n_days"] == 600 and s["sampled_every"] == 3 and s["n_points"] == len(s["dates"]) == 254 <= s["max_points"] == 260
    assert s["dates"][0] == days[0] and s["dates"][-1] == D and s["dates"] == [days[i] for i in grid_indices(600)] and days[598] not in s["dates"]
    a = s["tiers"]["paper_a"]
    assert all(len(v) == 254 for v in a.values() if v is not None) and a["full_index"] is None and s["extra_points"] == 0
    assert a["account"][0] == 1.0 and a["account"][-1] == round(f[599], 4)
    assert a["account_dd_pct"][-1] == round((f[599] / 1.5 - 1) * 100, 2) < -29 and a["account_dd_pct"][-2] == 0.0


def grid_indices(n: int, m: int = 254) -> list[int]:
    """均匀取点的独立算法（用分数，不用被测代码）：第 i 个取 i × (n−1) ÷ (m−1)，半数进位。"""
    from fractions import Fraction
    return [math.floor(Fraction(i * (n - 1), m - 1) + Fraction(1, 2)) for i in range(m)]


def off_grid(n: int, near: int, taken: set = frozenset()) -> int:
    """near 附近一个不在等间隔网格上的下标（给最深的那天用）。"""
    grid = set(grid_indices(n))
    return next(i for i in range(near, n - 1) if i not in grid and i not in taken)


@pytest.mark.parametrize("n", [261, 300, 600, 960])
def test_just_past_the_cap_the_chart_keeps_its_density_and_every_deepest_day(tmp_path, n):
    """增补 B3（Judge P3-C）：刚过 260 天时点数不能掉一半。四种长度：点数、间隔、首尾、最深的那几天。"""
    paths = make_world(tmp_path)
    days = LONG[LONG.index(D) - n + 1:LONG.index(D) + 1]
    assert len(days) == n
    troughs, taken = {}, set()
    for key, frac in (("aum_1e5", 0.3), ("aum_1e6", 0.5), ("aum_1e7", 0.7)):
        troughs[key] = off_grid(n, int(n * frac), taken)
        taken.add(troughs[key])
    dip = off_grid(n, int(n * 0.4), taken)
    factors = {}
    for key, i in troughs.items():
        f = [1.0 + 0.0001 * j for j in range(n)]
        f[i] = 0.6
        factors[key] = f
    write_ledger(paths, days, factors, {k: [(days[5], "buy", 0.9)] for k in BASE}, dip=days[dip])
    res = export(paths)
    assert res["blocked"] == []
    pp = paper(paths)["data"]
    s = pp["series"]
    grid = grid_indices(n)
    assert len(grid) == len(set(grid)) == 254 and grid[0] == 0 and grid[-1] == n - 1
    assert s["n_days"] == n and s["extra_points"] == 4 and s["n_points"] == len(s["dates"]) == 258 <= 260       # 不是一百三十来个
    assert s["dates"] == [days[i] for i in sorted({*grid, *troughs.values(), dip})]
    gaps = {b - a for a, b in zip(grid, grid[1:], strict=False)}
    assert gaps <= {(n - 1) // 253, (n - 1) // 253 + 1} and max(gaps) == s["sampled_every"] == math.ceil((n - 1) / 253)
    for (_key, i), name in zip(troughs.items(), ("paper_a", "paper_b", "paper_c"), strict=True):
        t = s["tiers"][name]
        at = s["dates"].index(days[i])
        assert t["account"][at] == 0.6 and t["account_dd_pct"][at] == min(t["account_dd_pct"])
        assert abs(min(t["account_dd_pct"]) / 100 - pp["tiers"][name]["account_max_dd"]) < 6e-5
        assert t["control_dd_pct"][s["dates"].index(days[dip])] == min(t["control_dd_pct"]) < -5
        assert abs(min(t["control_dd_pct"]) / 100 - pp["tiers"][name]["control_max_dd"]) < 6e-5
        assert all(len(v) == 258 for v in t.values()) and t["account"][0] == t["control"][0] == t["full_index"][0] == 1.0


def test_sampling_keeps_the_deepest_drawdown_day_of_every_account_and_control(tmp_path):
    """增补 A2（Judge P3-2）：超过 260 天抽点时，每档账户和对照回撤最深的那一天一定在图上，图上的最小值就是旁边的最大回撤。"""
    paths = make_world(tmp_path)
    days = LONG[LONG.index(D) - 599:LONG.index(D) + 1]
    troughs = {"aum_1e5": off_grid(600, 301), "aum_1e6": off_grid(600, 402), "aum_1e7": off_grid(600, 502)}    # 都不在等间隔抽到的下标上
    dip = off_grid(600, 250, set(troughs.values()))
    factors = {}
    for key, i in troughs.items():
        f = [1.0 + 0.0001 * j for j in range(600)]
        f[i] = 0.6
        factors[key] = f
    trades = {k: [(days[5], "buy", 0.9)] for k in BASE}
    write_ledger(paths, days, factors, trades, dip=days[dip])                # 指数在第 250 天附近（也不在网格上）跌一成：对照最深的那天
    export(paths)
    pp = paper(paths)["data"]
    s = pp["series"]
    assert s["n_days"] == 600 and s["sampled_every"] == 3 and 1 <= s["extra_points"] <= 6 and s["n_points"] == len(s["dates"]) == 254 + s["extra_points"] <= 260
    assert s["dates"] == sorted(s["dates"]) and s["dates"][0] == days[0] and s["dates"][-1] == D
    grid = {days[i] for i in grid_indices(600)}
    assert grid < set(s["dates"]) and {days[i] for i in (*troughs.values(), dip)} == set(s["dates"]) - grid and s["extra_points"] == 4
    for (key, i), name in zip(troughs.items(), ("paper_a", "paper_b", "paper_c"), strict=True):
        t = s["tiers"][name]
        at = s["dates"].index(days[i])
        assert t["account"][at] == 0.6 and t["account_dd_pct"][at] == min(t["account_dd_pct"]) == round((0.6 / factors[key][i - 1] - 1) * 100, 2)
        assert abs(min(t["account_dd_pct"]) / 100 - pp["tiers"][name]["account_max_dd"]) < 6e-5
        assert abs(min(t["control_dd_pct"]) / 100 - pp["tiers"][name]["control_max_dd"]) < 6e-5
        assert t["control_dd_pct"][s["dates"].index(days[dip])] == min(t["control_dd_pct"]) < -5
        assert all(len(v) == s["n_points"] for v in t.values())
    assert find_violation(paper(paths)) is None


def test_extra_points_never_push_the_series_over_the_cap(tmp_path):
    """519 天：按 260 个点的预算等间隔抽正好是 260 个，再加最深的那几天就超了。等间隔那部分要先让出位置。"""
    paths = make_world(tmp_path)
    days = LONG[LONG.index(D) - 518:LONG.index(D) + 1]
    assert len(series.sample_indices(519, 260)[0]) == 260
    both = set(grid_indices(519, 254)) | set(grid_indices(519, 260))           # 254 个点的网格和 260 个点的网格都抽不到的下标
    troughs = dict(zip(BASE, [i for i in range(100, 518) if i not in both][::40][:3], strict=False))
    factors = {}
    for key, i in troughs.items():
        f = [1.0 + 0.0001 * j for j in range(519)]
        f[i] = 0.7
        factors[key] = f
    write_ledger(paths, days, factors, {k: [] for k in BASE})
    export(paths)
    s = paper(paths)["data"]["series"]
    assert s is not None and s["n_days"] == 519 and s["n_points"] == len(s["dates"]) <= 260 and s["extra_points"] >= 1
    assert {days[i] for i in troughs.values()} <= set(s["dates"])
    assert [min(t["account_dd_pct"]) < -29 for t in s["tiers"].values()] == [True] * 3


@pytest.mark.parametrize("n", [255, 261, 300, 508, 509, 600, 960, 1000, 5000, 67601])
def test_sampling_budget_leaves_room_for_six_extra_points(n):
    keep, gap = series.sample_indices(n, 254)
    assert keep == grid_indices(n) and len(keep) == 254 and len(keep) + 6 <= 260 and keep[0] == 0 and keep[-1] == n - 1
    assert gap == max(b - a for a, b in zip(keep, keep[1:], strict=False)) == math.ceil((n - 1) / 253)


@pytest.mark.parametrize("n", [1, 2, 259, 260, 261, 519, 520, 521, 777, 1000, 5000, 67601])
def test_sample_indices_never_exceed_the_cap_and_keep_both_ends(n):
    keep, gap = series.sample_indices(n)
    assert keep[0] == 0 and keep[-1] == n - 1 and keep == sorted(set(keep))
    assert (gap == 1 and keep == list(range(n))) if n <= 260 else (len(keep) == 260 and gap == math.ceil((n - 1) / 259))     # 过了上限也是满的，不减半
    gaps = {b - a for a, b in zip(keep, keep[1:], strict=False)}
    assert gaps <= {(n - 1) // 259, (n - 1) // 259 + 1} if n > 260 else gaps <= {1}


# ---------------------------------------------------------------------------- 个股走势
def expected_pct(t: str) -> tuple[list[str], list[float]]:
    px, af = stock_rows()
    m = px.merge(af, on=["ts_code", "trade_date"])
    m = m[(m["ts_code"] == t)]
    m = m[m["trade_date"].dt.strftime("%Y-%m-%d").isin(WINDOW)].sort_values("trade_date")
    adj = [c * f for c, f in zip(m["close"], m["adj_factor"], strict=True)]
    return [str(x.date()) for x in m["trade_date"]], [round((x / adj[0] - 1) * 100, 2) + 0.0 for x in adj]


def stock(paths, t: str) -> dict:
    return doc(paths, "research/" + build.stock_file(t))


def test_stock_prices_are_percent_change_from_the_first_day_on_adjusted_closes(world):
    res = export(world)
    assert res["blocked"] == []
    d = stock(world, "600109.SH")
    assert d["status"] == "ok" and d["data"]["prices_note"] == series.PRICES_NOTE
    p = d["data"]["prices"]
    dates, pct = expected_pct("600109.SH")
    assert p["dates"] == dates == WINDOW and p["pct"] == pct and p["pct"][0] == 0.0
    assert (p["kind"], p["window_days"], p["n_points"], p["through"], p["complete"]) == ("pct_from_first", 60, 60, D, True)
    i = WINDOW.index(SPLIT)
    assert abs(p["pct"][i] - p["pct"][i - 1]) < 6 and min(p["pct"]) > -10          # 一拆二那天没有假的腰斩：用的是复权价
    assert all(x == round(x, 2) for x in p["pct"]) and sorted(p) == ["complete", "dates", "kind", "marks", "n_points", "pct", "td", "through", "window_days"]     # td：裁定 D26
    assert "close" not in json.dumps(d) and "adj" not in json.dumps(p)              # 没有价位，没有复权因子


def test_stock_prices_stop_at_the_data_day_and_show_suspension_and_stale_quotes(world):
    export(world)
    a = stock(world, "600109.SH")["data"]["prices"]
    assert max(a["dates"]) == D                                                     # lake 里 11-09 到 11-13 还有行，没有带出来
    b = stock(world, "600000.SH")["data"]["prices"]
    assert b["n_points"] == 57 and not set(SUSPENDED) & set(b["dates"]) and b["complete"] is True and b["through"] == D
    assert (b["dates"], b["pct"]) == expected_pct("600000.SH")
    c = stock(world, "000001.SZ")["data"]["prices"]
    assert c["through"] == PREV and c["complete"] is False and c["n_points"] == 59   # 行情只到前一天：照给，写明截至哪天


def test_stock_marks_come_only_from_ok_freeze_events_of_the_three_sections_inside_the_window(world):
    export(world)
    p = stock(world, "600109.SH")["data"]["prices"]
    assert p["marks"] == [{"date": WINDOW[0], "sections": ["brain"]}, {"date": PREV, "sections": ["premarket", "paper_orders"]},
                          {"date": D, "sections": ["premarket"]}]
    assert stock(world, "600000.SH")["data"]["prices"]["marks"] == [{"date": D, "sections": ["paper_orders"]}]
    assert all(m["date"] in p["dates"] for m in p["marks"])


def test_stock_prices_withheld_per_stock_with_a_reason(world, monkeypatch):
    px = pd.read_parquet(world.lake / "daily.parquet")
    px = px[~((px["ts_code"] == "000001.SZ") & (px["trade_date"] > pd.Timestamp(WINDOW[0])))]          # 只剩一天
    px.to_parquet(world.lake / "daily.parquet")
    af = pd.read_parquet(world.lake / "adj_factor.parquet")
    af = af[~((af["ts_code"] == "600000.SH") & (af["trade_date"] == pd.Timestamp(WINDOW[20])))]         # 缺一天的复权因子
    af.to_parquet(world.lake / "adj_factor.parquet")
    res = export(world)
    assert res["blocked"] == [] and res["statuses"] == {"ok": 18, "missing": 2}
    assert stock(world, "600109.SH")["data"]["prices"]["n_points"] == 60
    for t, why in (("000001.SZ", "这只票最近 60 个交易日里有行情的日子不足两天，走势图暂时不画"), ("600000.SH", "这只票的行情缺复权因子或收盘价，走势图暂时不画")):
        d = stock(world, t)
        assert d["status"] == "ok" and d["data"]["prices"] is None and d["data"]["prices_note"] == why and d["data"]["on_lists"]
        assert_reads_like_a_sentence_for_the_user(why)


def test_no_quote_file_means_no_prices_and_everything_else_is_unchanged(tmp_path):
    paths = make_world(tmp_path)                                     # test_mobile_export 的合成环境：没有行情、没有纸面账本
    res = export(paths)
    assert res["statuses"] == {"ok": 18, "missing": 2} and res["blocked"] == []
    d = stock(paths, "600109.SH")["data"]
    assert d["prices"] is None and d["prices_note"] == "电脑上没有个股行情或复权因子的数据，走势图暂时不画" and d["pillars"] is not None
    pp = paper(paths)
    assert pp["status"] == "ok" and pp["data"]["series"] is None and pp["data"]["series_note"] == "电脑上没有指数行情的数据，净值图暂时不画"
    assert "今天" not in d["prices_note"] + pp["data"]["series_note"] and res["chart_errors"] == []        # 增补 D4：整个文件不在，不是“今天的还没有到”
    assert not [n for n in doc(paths, "ops/health.json")["notes"] if "图表" in n]            # “缺”不算出错，不往站长那里记


def test_quotes_are_read_one_row_group_at_a_time_and_only_for_listed_tickers(world, monkeypatch):
    import pyarrow.parquet as pq
    seen: list = []
    real = pq.ParquetFile.read_row_group

    def spy(self, i, columns=None, **kw):
        seen.append((i, tuple(columns)))
        return real(self, i, columns=columns, **kw)
    monkeypatch.setattr(pq.ParquetFile, "read_row_group", spy)
    export(world)
    n_groups = pq.ParquetFile(world.lake / "daily.parquet").metadata.num_row_groups
    assert n_groups >= 4 and {c for _i, c in seen} == {("ts_code", "trade_date", "close"), ("ts_code", "trade_date", "adj_factor")}
    assert len([1 for _i, c in seen if "close" in c]) < n_groups              # 只含金丝雀代码 688999.SH 的行组被统计跳过
    blob = text_blob(world.out_root)
    assert b"688999" not in blob and b"300001" not in blob
    # 没上名单的代码（300001.SZ 夹在要读的代码中间，行组跳不过去）读进来就过滤掉，不留在内存里的表里
    ctx = SimpleNamespace(paths=world, cal=Calendar(LONG), d=D)
    assert sorted(series.stock_frames(ctx, ["000001.SZ", "600109.SH"])) == ["000001.SZ", "600109.SH"]
    assert sorted(series._read_rows(world.lake / "daily.parquet", ["ts_code", "trade_date", "close"], ["000001.SZ", "600109.SH"])["ts_code"].unique()) == [
        "000001.SZ", "600109.SH"]


# ---------------------------------------------------------------------------- 前瞻进度
ENS20 = {"first_as_of": "2026-10-14", "h_td": 20, "segment_weeks": 4, "looks": [4, 8, 12, 16], "d_min_weeks": 26}
ENS63 = {"first_as_of": "2026-10-14", "h_td": 63, "segment_weeks": 13, "looks": [4, 8], "d_min_weeks": 26}


@pytest.mark.parametrize(("d", "elapsed", "matured"), [
    ("2026-10-13", 0, 0), ("2026-10-14", 1, 0), ("2026-10-20", 1, 0), ("2026-10-21", 2, 0), ("2026-11-06", 4, 0), ("2026-11-10", 4, 0),
    ("2026-11-11", 5, 1), ("2026-11-17", 5, 1), ("2026-11-18", 6, 2), ("2026-11-24", 6, 2), ("2026-11-25", 7, 3), ("2026-12-01", 7, 3),
    ("2026-12-02", 8, 4)])
def test_progress_counts_weekly_points_and_matured_labels_by_calendar_only(d, elapsed, matured):
    """工作日日历（没有节假日）上手数：决策点 10-14、10-21、10-28、11-04……；20 个交易日后到期：11-11、11-18、11-25、12-02。"""
    p = series.progress(Calendar(LONG), d, ENS20)
    assert (p["elapsed"], p["matured"], p["total"], p["min_periods"], p["unit"]) == (elapsed, matured, 64, 26, "周频期")
    assert [(m["k"], m["at"]) for m in p["looks"]] == [(4, 16), (8, 32), (12, 48), (16, 64)]
    assert p["next_look"] == p["looks"][0]


def test_next_look_is_strictly_after_the_matured_count():
    """Judge J06：到期的期数恰好等于某个看点的期数时，下一个看点是后面那个，不是这一个。"""
    cal = Calendar([str(x.date()) for x in pd.bdate_range("2026-10-01", "2029-12-31")])
    i0 = cal.index("2026-10-14")
    for matured, k in ((15, 4), (16, 8), (17, 8), (31, 8), (32, 12), (48, 16), (63, 16)):
        p = series.progress(cal, cal.days[i0 + 5 * (matured - 1) + 20], ENS20)
        assert p["matured"] == matured and p["next_look"]["k"] == k and p["next_look"]["at"] > matured
    assert series.progress(cal, cal.days[i0 + 5 * 63 + 20], ENS20)["next_look"] is None             # 到期 64 期：最后一个看点也过了


def test_progress_look_dates_and_the_end_of_the_calendar():
    cal = Calendar(LONG)
    p = series.progress(cal, D, ENS20)
    i0 = LONG.index("2026-10-14")
    assert p["looks"][0]["due"] == LONG[i0 + 5 * 15 + 20] and p["looks"][1]["due"] is None            # 日历够不着的到期日是空，不猜
    q = series.progress(cal, D, ENS63)
    assert q["total"] == 104 and [(m["k"], m["at"], m["due"]) for m in q["looks"]] == [(4, 52, None), (8, 104, None)] and q["matured"] == 0
    late = series.progress(Calendar([str(x.date()) for x in pd.bdate_range("2026-10-01", "2029-12-31")]), "2029-12-28", ENS20)
    assert late["matured"] > 64 and late["next_look"] is None and all(m["due"] for m in late["looks"])


@pytest.mark.parametrize("patch", [{"first_as_of": "2026-10-17"}, {"first_as_of": 20261014}, {"h_td": "20"}, {"h_td": 0}, {"segment_weeks": 4.0},
                                   {"looks": []}, {"looks": [8, 4]}, {"looks": [4, 4]}, {"looks": "4,8"}, {"looks": list(range(1, 18))},
                                   {"looks": [True]}])
def test_progress_refuses_malformed_constants(patch):
    with pytest.raises(series.Unavailable):
        series.progress(Calendar(LONG), D, ENS20 | patch)


def test_scoreboard_rows_carry_progress_and_nothing_else_changes(world, tmp_path, monkeypatch):
    export(world)
    sb = doc(world, "judge/scoreboard.json")
    rows = {r["object"]: r for r in sb["data"]["rows"]}
    assert sb["status"] == "ok" and sorted(rows) == ["ENS20", "ENS63"]
    e = rows["ENS20"]
    assert e["progress"] == series.progress(Calendar(LONG), D, ENS20) and e["progress"]["elapsed"] == 4 and e["progress_note"] == series.PROGRESS_NOTE
    assert rows["ENS63"]["progress"]["total"] == 104
    assert e["tier"] is None and e["forward"] is None and e["trials"] is None and e["looks_at_segments"] == [4, 8, 12, 16]      # 原来的字段不变
    c = json.loads(build.M1_CONSTANTS.read_text(encoding="utf-8"))
    c["objects"]["ENS20"]["first_as_of"] = "2026-10-17"                # 星期六：不在日历上
    c["objects"]["ENS63"]["looks"] = "x"
    p = tmp_path / "c.json"
    p.write_text(json.dumps(c), encoding="utf-8")
    monkeypatch.setattr(build, "M1_CONSTANTS", p)
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    rows = {r["object"]: r for r in doc(world, "judge/scoreboard.json")["data"]["rows"]}
    assert rows["ENS20"]["progress"] is None and rows["ENS20"]["progress_note"] == "前瞻的起点不在交易日历上，进度条暂时不画"
    assert rows["ENS63"]["progress"] is None and rows["ENS63"]["progress_note"] == "预登记的常数读出来格式不对，进度条暂时不画"
    for r in rows.values():
        assert_reads_like_a_sentence_for_the_user(r["progress_note"])


def test_progress_is_calendar_only_no_model_outputs_are_opened(world, tmp_path):
    """进度只是日历算术：整个导出过程没有打开过分数、标签、前瞻账本这类文件。"""
    opened: list = []
    import sys

    def hook(ev, args):
        if ev == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
            opened.append(os.fsdecode(args[0]))
    sys.addaudithook(hook)
    export(world)
    mine = [p for p in opened if "site-packages" not in p and "/lib/python" not in p and not p.startswith(str(tmp_path))]
    assert any(p.endswith("M1_constants.json") for p in mine)
    for p in mine:                                 # 临时目录之外打开过的文件：仓库里的常数、配置和代码，没有分数、标签、前瞻产物
        low = p.lower()
        for bad in ("f3", "forward_models", "gpu_v1", "ens_", "label", "u16", "holdout", "ledger.jsonl", "/data/"):
            assert bad not in low, p


# ---------------------------------------------------------------------------- 隐私闸
def test_every_fixed_note_and_the_new_blocks_pass_the_privacy_gate(world):
    assert find_violation({"x": build.NO_PRICES}) is None and "不读行情" not in build.NO_PRICES and "新版手机" in series.PRICES_NOTE
    for name in ("BLOCKED", "OUT_OF_RANGE", "FALLBACK", "PAPER_ERROR", "PRICES_ERROR", "PROGRESS_ERROR", "PROGRESS_BLOCKED", "PROGRESS_OUT_OF_RANGE",
                 "PROGRESS_FALLBACK"):
        assert_reads_like_a_sentence_for_the_user(getattr(series, name))
    for name in ("PROGRESS_BLOCKED", "PROGRESS_OUT_OF_RANGE", "PROGRESS_FALLBACK"):                  # 增补 D4：进度条不说“这张图”
        assert getattr(series, name).startswith("进度条") and "这张图" not in getattr(series, name)
    assert_reads_like_a_sentence_for_the_user(build.NO_PRICES)
    for name in ("PAPER_NOTE", "FULL_INDEX_NAME", "PRICES_NOTE", "PROGRESS_NOTE", "BLOCKED", "OUT_OF_RANGE"):
        assert find_violation({"x": getattr(series, name)}) is None, name
    res = export(world)
    assert res["blocked"] == []
    for rel in ("judge/paper_summary.json", "judge/scoreboard.json", "research/stock_600109_sh.json", "research/stock_600000_sh.json"):
        d = doc(world, rel)
        assert d["status"] == "ok" and find_violation(d) is None, rel
    assert series._note("规模 30万元") == series.FALLBACK == "这张图暂时不画" and series._note(None) is None and series._note("没有行情文件") == "没有行情文件"


@pytest.mark.parametrize(("label", "obj", "hit"), [
    ("裸数字：净值指数", {"account": [1.0, 0.9987]}, False),
    ("裸数字：回撤", {"account_dd_pct": [-3.08]}, False),
    ("裸数字：两位小数的收盘价", {"close": [12.34, 9.8]}, False),
    ("裸数字：四位数的收盘价", {"close": [1688.5]}, False),
    ("裸数字：六位数（隐私闸看不见裸数字，要靠范围检查）", {"close": [123456.78]}, False),
    ("字符串：12.34", {"close": ["12.34"]}, False),
    ("字符串：1688.50", {"close": ["1688.50"]}, False),
    ("字符串：五位数的整数部分", {"close": ["12345.67"]}, True),
    ("字符串：带单位", {"close": "12.34 元"}, True),
    ("字符串：带货币符号", {"t": "¥12.34"}, True),
    ("字符串：千分位", {"t": "1,688.50"}, True),
    ("字符串：收盘 12.34", {"t": "收盘 12.34"}, False),
    ("字符串：涨跌幅", {"t": "+1.25%"}, False),
    ("键名 nav", {"nav": [1.0]}, False),
    ("键名 equity（禁用键名）", {"equity": [1.0]}, True),
    ("键名 cash（禁用键名）", {"cash": [1.0]}, True),
    ("日期", {"dates": ["2026-11-13"]}, False),
    ("这一块（“一块”被当成金额）", {"x": "这一块没过导出前的隐私检查，没有写出"}, True),
])
def test_how_the_privacy_gate_treats_closes_and_index_numbers(label, obj, hit):
    """记录隐私闸现在的行为（不改它）：裸数字一律不查；字符串形式的收盘价多数放行；带单位、货币符号、千分位、五位以上整数的拦。"""
    assert (find_violation(obj) is not None) is hit, label


def test_a_block_that_fails_the_gate_is_dropped_without_taking_the_host_file_down(world, monkeypatch):
    monkeypatch.setattr(series, "FULL_INDEX_NAME", "规模 30万元")
    real = series.stock_marks
    monkeypatch.setattr(series, "stock_marks", lambda ctx, t, days: real(ctx, t, days) + ([{"date": D, "sections": ["成本 12.5 元"]}] if t == "600109.SH" else []))
    res = export(world)
    assert res["blocked"] == []                                         # 宿主文件没有被隐私闸整份换掉
    pp = paper(world)
    assert pp["status"] == "ok" and pp["data"]["series"] is None and pp["data"]["series_note"] == series.BLOCKED and pp["data"]["tiers"]
    d = stock(world, "600109.SH")
    assert d["status"] == "ok" and d["data"]["prices"] is None and d["data"]["prices_note"] == series.BLOCKED
    assert stock(world, "600000.SH")["data"]["prices"]["n_points"] == 57
    blob = text_blob(world.out_root)
    assert "30万".encode() not in blob and "12.5 元".encode() not in blob


# ---------------------------------------------------------------------------- 数值边界：只看导出结果（增补 A1，Judge P3-1）
def assert_exported_numbers_are_ratios(root: Path) -> dict:
    """只看导出的文件，不调用 series.py 的任何检查：三块里的每个数都在比值、百分比、期数的范围里，起点是 1.0000 或 0.0。"""
    seen = {"series": 0, "prices": 0, "progress": 0}
    for path in sorted(root.rglob("*.json")):
        d = json.loads(path.read_bytes())
        data = d.get("data") if isinstance(d, dict) else None
        if not isinstance(data, dict):
            continue
        s = data.get("series")
        if isinstance(s, dict):
            seen["series"] += 1
            n = len(s["dates"])
            assert 1 <= n == s["n_points"] <= 260 and s["dates"] == sorted(set(s["dates"])), path
            for t in s["tiers"].values():
                for k in ("account", "control", "full_index"):
                    if t[k] is not None:
                        assert len(t[k]) == n and t[k][0] == 1.0 and all(isinstance(x, float) and 0.01 <= x <= 100 for x in t[k]), (path, k)
                for k in ("account_dd_pct", "control_dd_pct"):
                    assert len(t[k]) == n and t[k][0] == 0.0 and all(isinstance(x, float) and -100 <= x <= 0 for x in t[k]), (path, k)
        p = data.get("prices")
        if isinstance(p, dict):
            seen["prices"] += 1
            assert 2 <= len(p["dates"]) == len(p["pct"]) == p["n_points"] <= 60 and p["pct"][0] == 0.0, path
            assert all(isinstance(x, float) and -99.99 <= x <= 5000 for x in p["pct"]) and len(p["marks"]) <= 60, path
        for row in data.get("rows") or []:
            g = row.get("progress") if isinstance(row, dict) else None
            if isinstance(g, dict):
                seen["progress"] += 1
                nums = [g["elapsed"], g["matured"], g["total"], *(m["at"] for m in g["looks"]), *(m["k"] for m in g["looks"])]
                assert all(type(x) is int and 0 <= x <= 100000 for x in nums) and g["matured"] <= g["elapsed"], path

        def walk(x, where, path=path):               # 兜底：这三块里没有任何一个数的绝对值到 1e5（金额的量级）
            if isinstance(x, dict):
                for k, v in x.items():
                    walk(v, f"{where}.{k}")
            elif isinstance(x, list):
                for v in x:
                    walk(v, where)
            elif isinstance(x, (int, float)) and not isinstance(x, bool):
                assert abs(x) <= 100000, (path, where)
        walk({"series": s, "prices": p, "progress": [r.get("progress") for r in data.get("rows") or [] if isinstance(r, dict)]}, "")
    return seen


def test_exported_numbers_are_within_bounds_judged_from_the_files_alone(world, tmp_path):
    export(world)
    assert assert_exported_numbers_are_ratios(world.out_root / D) == {"series": 1, "prices": 3, "progress": 2}
    # 这条断言自己拦得住坏数：把导出文件里的一个数改掉，它要变红
    p = world.out_root / D / "judge/paper_summary.json"
    for old, new in (('"account": [\n      1.0,', '"account": [\n      123400.0,'), ('"account": [\n      1.0,', '"account": [\n      0.9999,')):
        bad = tmp_path / "bad" / new[-9:-1].strip()
        (bad / "judge").mkdir(parents=True)
        text = p.read_text(encoding="utf-8")
        assert old in text
        (bad / "judge/paper_summary.json").write_text(text.replace(old, new, 1), encoding="utf-8")
        with pytest.raises(AssertionError):
            assert_exported_numbers_are_ratios(bad)


def test_finished_blocks_are_checked_again_even_when_the_first_check_is_bypassed(world, monkeypatch):
    """增补 A1：生成时的范围检查（_nums）被绕过时，写入前的 check_block 还在：整块不给，宿主文件照常。"""
    monkeypatch.setattr(series, "_nums", lambda values, check, digits: [float(v) * 123400.0 for v in values])
    res = export(world)
    assert res["blocked"] == [] and res["statuses"] == {"ok": 18, "missing": 2}
    pp = paper(world)
    assert pp["status"] == "ok" and pp["data"]["series"] is None and pp["data"]["series_note"] == series.OUT_OF_RANGE
    st = stock(world, "600109.SH")
    assert st["status"] == "ok" and st["data"]["prices"] is None and st["data"]["prices_note"] == series.OUT_OF_RANGE
    assert b"123400" not in text_blob(world.out_root)
    assert_exported_numbers_are_ratios(world.out_root / D)


def _good_blocks(world) -> dict:
    export(world)
    return {"series": paper(world)["data"]["series"], "prices": stock(world, "600109.SH")["data"]["prices"],
            "progress": doc(world, "judge/scoreboard.json")["data"]["rows"][0]["progress"]}


BAD_BLOCKS = [
    ("series", lambda b: b["tiers"]["paper_a"]["account"].__setitem__(0, 0.9999)),          # 起点不是 1.0000
    ("series", lambda b: b["tiers"]["paper_a"]["account"].__setitem__(3, 123244.5)),        # 没归一化的数
    ("series", lambda b: b["tiers"]["paper_b"]["control"].__setitem__(2, 1)),               # 整数混进净值线
    ("series", lambda b: b["tiers"]["paper_b"]["control"].__setitem__(2, float("nan"))),
    ("series", lambda b: b["tiers"]["paper_a"]["full_index"].__setitem__(5, 100.01)),
    ("series", lambda b: b["tiers"]["paper_c"]["account_dd_pct"].__setitem__(4, 0.01)),     # 回撤是正的
    ("series", lambda b: b["tiers"]["paper_c"]["account_dd_pct"].__setitem__(0, -0.5)),     # 回撤的起点不是 0
    ("series", lambda b: b["tiers"]["paper_a"]["control_dd_pct"].pop()),                    # 长度对不上
    ("series", lambda b: b["dates"].reverse()),
    ("series", lambda b: b["dates"].__setitem__(slice(2, 4), [b["dates"][3], b["dates"][2]])),      # K15：中间两天对调，首尾不变
    ("series", lambda b: b["dates"].__setitem__(3, b["dates"][2])),                                 # K15：中间一天重复
    ("prices", lambda b: b["dates"].__setitem__(slice(20, 22), [b["dates"][21], b["dates"][20]])),
    ("prices", lambda b: b["dates"].__setitem__(21, b["dates"][20])),
    ("series", lambda b: b["dates"].__setitem__(1, "2026-10-29\n")),
    ("series", lambda b: b.__setitem__("n_points", 261)),
    ("series", lambda b: b.__setitem__("tiers", {})),
    ("series", lambda b: b["tiers"]["paper_a"].pop("control")),
    ("prices", lambda b: b["pct"].__setitem__(0, 0.01)),                                   # 第一天不是 0
    ("prices", lambda b: b["pct"].__setitem__(7, 5000.01)),
    ("prices", lambda b: b["pct"].__setitem__(7, 12)),
    ("prices", lambda b: b["dates"].pop()),
    ("prices", lambda b: b.__setitem__("marks", [{}] * 61)),
    ("progress", lambda b: b.__setitem__("matured", b["elapsed"] + 1)),
    ("progress", lambda b: b.__setitem__("total", 63)),
    ("progress", lambda b: b.__setitem__("elapsed", 4.0)),
    ("progress", lambda b: b["looks"].reverse()),
    ("progress", lambda b: b.__setitem__("elapsed", 100001)),
    ("nonsense", lambda b: None),
]


@pytest.mark.parametrize("i", range(len(BAD_BLOCKS)))
def test_check_block_refuses_malformed_blocks(world, i):
    import copy
    good = _good_blocks(world)
    for key, block in good.items():
        assert series.check_block(key, copy.deepcopy(block)) == block
    key, damage = BAD_BLOCKS[i]
    block = copy.deepcopy(good.get(key, good["series"]))
    damage(block)
    with pytest.raises(series.Unavailable, match="没有通过导出前的数值检查"):
        series.check_block(key, block)


def test_dates_must_be_strictly_ascending_first_and_last_alone_are_not_enough():
    """Judge K15：首尾对得上、长度也对，中间乱序或重复，都不认。"""
    days = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"]
    assert series._date_list(days, 60)
    swapped, repeated = [days[0], days[2], days[1], *days[3:]], [days[0], days[1], days[1], *days[3:]]
    assert swapped[0] == repeated[0] == days[0] and swapped[-1] == repeated[-1] == days[-1] and len(swapped) == len(repeated) == 5
    assert not series._date_list(swapped, 60) and not series._date_list(repeated, 60)
    assert not series._date_list(days, 4) and not series._date_list([], 60) and not series._date_list(tuple(days), 60)


def test_key_and_date_patterns_end_with_z_and_accept_ascii_digits_only():
    assert series.TIER_KEY_RE.pattern.endswith(r"\Z") and series.DATE_RE.pattern.endswith(r"\Z") and r"\d" not in series.DATE_RE.pattern
    assert series.TIER_KEY_RE.match("aum_1e5") and not series.TIER_KEY_RE.match("aum_1e5\n") and not series.TIER_KEY_RE.match("aum_１e5")
    assert series.DATE_RE.match("2026-10-14") and not series.DATE_RE.match("2026-10-14\n") and not series.DATE_RE.match("２０２６-10-14")
    with pytest.raises(series.Unavailable):
        series.progress(Calendar(LONG), D, ENS20 | {"first_as_of": "2026-10-14\n"})


def test_a_stock_the_series_step_never_reached_keeps_an_accurate_note(world, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(series, "_stocks", boom)
    res = export(world)
    d = stock(world, "600109.SH")["data"]
    assert d["prices"] is None and d["prices_note"] == build.NO_PRICES == "这只票的走势图这次没有生成，暂时不画"
    assert res["chart_errors"] == ["走势图 整步 RuntimeError"]                                    # 增补 D1：类型名只在结果（导出日志）里
    assert [n for n in doc(world, "ops/health.json")["notes"] if "图表" in n] == [series.CHART_ERRORS_NOTE]


# ---------------------------------------------------------------------------- 增补 C：给用户的话、站长的日志、上限、并列最深
def test_every_reason_in_the_source_is_written_for_the_user():
    """增补 C1（Judge P3-D）：series.py 里每一句会显示给用户的原因，都是“发生了什么，这张图暂时不画”。"""
    text = (Path(series.__file__)).read_text(encoding="utf-8")
    reasons = re.findall(r'Unavailable\(f?"([^"]+)"\)', text)
    assert len(reasons) >= 21 and len(set(reasons)) == len(reasons)
    for r in reasons:
        assert_reads_like_a_sentence_for_the_user(r.replace("{shown}", PREV).replace("{ctx.d}", D))
        assert "{" not in r.replace("{shown}", "").replace("{ctx.d}", "")
        assert "今天" not in r                                                    # 增补 D4：快照落后时“今天”不是数据日
    # 异常类型名只出现在进导出日志的那几行里（_log、log.append）；给用户的话没有一句是拼出来的
    for line in text.splitlines():
        if "__name__" in line:
            assert "_log(log, " in line or "log.append(f" in line, line
        if re.search(r"\bnote = f\"|\bfailed = f\"", line):
            raise AssertionError(line)


def test_health_notes_are_untouched_unless_something_actually_broke(world, monkeypatch):
    """增补 C1：没有出错时 ops/health.json 的 notes 和不加图表序列时一样；“缺”不算出错。"""
    export(world)
    with_series = doc(world, "ops/health.json")
    assert not [n for n in with_series["notes"] if "图表" in n]
    monkeypatch.setattr(series, "attach", lambda ctx, raw: None)
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    without = doc(world, "ops/health.json")
    assert with_series["notes"] == without["notes"] and with_series["data"] == without["data"] and with_series["status"] == without["status"]


def test_error_log_for_the_station_master_is_capped_and_never_carries_messages(monkeypatch):
    """增补 D1（Judge P2-1）：出错清单（类型名）只是 attach 的返回值，最多 20 处、不带异常消息；ops/health.json 只多一句固定的人话。
    （测试名沿用增补 C 的，内容按 D1 改写：“记给站长的”现在指电脑上的导出日志。）"""
    log = [f"走势图 60000{i % 10}.SH KeyError" for i in range(25)]
    assert series._capped(log) == log[:20] + ["另有 5 处"] and series._capped(log[:20]) == log[:20] and series._capped([]) == []
    raw = {"ops": {"health.json": {"notes": ["原有的一句"]}}}
    series._log_errors(raw, [])
    assert raw["ops"]["health.json"]["notes"] == ["原有的一句"]
    series._log_errors(raw, log)
    assert raw["ops"]["health.json"]["notes"] == ["原有的一句", series.CHART_ERRORS_NOTE]
    note = series.CHART_ERRORS_NOTE
    assert find_violation({"note": note}) is None and not re.search(r"[0-9A-Za-z_]", note) and "电脑上的导出日志" in note    # 没有类型名、代码、处数
    series._log_errors({}, ["净值图 X"])                               # 没有那个文件：不出错
    series._log_errors({"ops": {"health.json": {"notes": None}}}, ["净值图 X"])
    # 经过 attach：25 只票都出错，返回 20 处加“另有 5 处”，健康文件只多那一句
    monkeypatch.setattr(series, "stock_frames", lambda ctx, tickers: {})
    monkeypatch.setattr(series, "stock_prices", lambda ctx, t, frame: {}["987654"])
    raw = {"research": {f"stock_{i}.json": {"status": "ok", "data": {"ticker": f"6000{i:02d}.SH", "prices": None}} for i in range(25)},
           "ops": {"health.json": {"notes": []}}}
    errs = series.attach(SimpleNamespace(), raw)
    assert errs == [f"走势图 6000{i:02d}.SH KeyError" for i in range(20)] + ["另有 5 处"]
    assert raw["ops"]["health.json"]["notes"] == [series.CHART_ERRORS_NOTE]
    assert all(d["data"]["prices_note"] == series.PRICES_ERROR for d in raw["research"].values())


def _block_of(n: int) -> dict:
    """一个 n 个点的纸面序列成品：各条线长度一致，首尾、起点、范围、升序全部合规。"""
    days = LONG[:n]
    line, dd = [1.0] * n, [0.0] * n
    tier = {"account": list(line), "control": list(line), "full_index": list(line), "account_dd_pct": list(dd), "control_dd_pct": list(dd)}
    return {"base": 1.0, "dates": days, "tiers": {"paper_a": tier, "paper_b": {k: list(v) for k, v in tier.items()}}, "full_index_name": "x",
            "start": days[0], "end": days[-1], "n_days": n, "n_points": n, "sampled_every": 1, "extra_points": 0, "max_points": 260}


def _prices_of(n: int) -> dict:
    days = LONG[:n]
    return {"kind": "pct_from_first", "dates": days, "pct": [0.0] * n, "window_days": 60, "n_points": n, "through": days[-1], "complete": True, "marks": []}


def test_the_point_cap_alone_stops_an_otherwise_perfect_block():
    """增补 C2（Judge P3-E，变异 X03）：只有点数超过上限、别的全部合规的成品，成品检查也不认。"""
    for n in (1, 2, 259, 260):
        assert series.check_block("series", _block_of(n))["n_points"] == n
    for n in (261, 262, 1000):
        b = _block_of(n)
        assert len(b["dates"]) == n and all(len(v) == n for t in b["tiers"].values() for v in t.values())      # 长度都对得上：不是被“长度对不上”拦下的
        with pytest.raises(series.Unavailable, match="数值检查"):
            series.check_block("series", b)
    for n in (2, 59, 60):
        assert series.check_block("prices", _prices_of(n))["n_points"] == n
    for n in (61, 100, 261):
        b = _prices_of(n)
        assert len(b["dates"]) == len(b["pct"]) == b["n_points"] == n
        with pytest.raises(series.Unavailable, match="数值检查"):
            series.check_block("prices", b)


def test_ties_for_the_deepest_drawdown_keep_the_earliest_day(tmp_path):
    """增补 C3（Judge P3-F，变异 X05）：两天并列最深时留较早的那一天。"""
    paths = make_world(tmp_path)
    days = LONG[LONG.index(D) - 599:LONG.index(D) + 1]
    early = off_grid(600, 200)
    late = off_grid(600, 400)
    f = [1.0] * 600
    f[early] = f[late] = 0.6                                           # 此前最高点都是 1.0：两天的回撤恰好相等
    write_ledger(paths, days, dict.fromkeys(BASE, f), {k: [] for k in BASE})
    export(paths)
    pp = paper(paths)["data"]
    s = pp["series"]
    assert days[early] in s["dates"] and days[late] not in s["dates"] and s["extra_points"] == 1 and s["n_points"] == 255
    for name, t in s["tiers"].items():
        assert t["account_dd_pct"][s["dates"].index(days[early])] == min(t["account_dd_pct"]) == -40.0
        assert t["account_dd_pct"].count(-40.0) == 1 and abs(pp["tiers"][name]["account_max_dd"] + 0.4) < 1e-12


# ---------------------------------------------------------------------------- 出错不连累
@pytest.mark.parametrize("victim", ["paper_series", "stock_frames", "stock_prices", "progress", "_paper", "_stocks", "_scoreboard"])
def test_any_error_in_one_block_leaves_the_snapshot_and_the_other_blocks_alone(world, monkeypatch, victim):
    def boom(*a, **k):
        raise RuntimeError("987654.32 金丝雀账户甲 /home/x")
    monkeypatch.setattr(series, victim, boom)
    res = export(world)
    assert res["published"] and res["blocked"] == [] and res["statuses"] == {"ok": 18, "missing": 2}
    assert core.verify_snapshot(world.out_root / D)["ok"]
    blob = text_blob(world.out_root)
    assert b"987654" not in blob and "金丝雀账户甲".encode() not in blob and b"/home/x" not in blob
    pp, st, sb = paper(world)["data"], stock(world, "600109.SH")["data"], doc(world, "judge/scoreboard.json")["data"]["rows"][0]
    got = {"paper": pp.get("series") is not None, "stock": st["prices"] is not None, "progress": sb.get("progress") is not None}
    broken = {"paper_series": "paper", "_paper": "paper", "stock_frames": "stock", "stock_prices": "stock", "_stocks": "stock", "progress": "progress",
              "_scoreboard": "progress"}[victim]
    assert got == {k: k != broken for k in got}
    if not victim.startswith("_"):
        note = {"paper": pp["series_note"], "stock": st["prices_note"], "progress": sb["progress_note"]}[broken]
        assert note == {"paper": series.PAPER_ERROR, "stock": series.PRICES_ERROR, "progress": series.PROGRESS_ERROR}[broken]
        assert_reads_like_a_sentence_for_the_user(note)              # 给用户的话里没有异常类型名
    # 增补 D1（Judge P2-1）：类型名（只有类型名，没有异常消息）只在 run_export 的结果里，导出目录下任何文件都没有
    where = {"paper_series": ["净值图 RuntimeError"], "_paper": ["净值图 整步 RuntimeError"], "stock_frames": ["走势图 读行情 RuntimeError"],
             "stock_prices": ["走势图 000001.SZ RuntimeError", "走势图 600000.SH RuntimeError", "走势图 600109.SH RuntimeError"],
             "_stocks": ["走势图 整步 RuntimeError"], "progress": ["进度条 ENS20 RuntimeError", "进度条 ENS63 RuntimeError"],
             "_scoreboard": ["进度条 整步 RuntimeError"]}[victim]
    assert res["chart_errors"] == where
    assert_no_type_name_in_any_exported_file(world.out_root)
    assert [n for n in doc(world, "ops/health.json")["notes"] if "图表" in n] == [series.CHART_ERRORS_NOTE]


TYPE_NAME = re.compile(r"\w*(?:Error|Exception)")


def assert_no_type_name_in_any_exported_file(root: Path) -> None:
    """导出目录下的每一个文件（ops/、latest.json、清单都算）都搜不到异常类型名：ops/ 会原样显示在站长的手机上。"""
    files = all_bytes(root)
    assert any(k.endswith("health.json") for k in files)
    for rel, b in files.items():
        hit = TYPE_NAME.search(b.decode("utf-8", errors="replace"))
        assert hit is None, (rel, hit.group(0) if hit else None)


def test_no_exception_type_name_reaches_the_phone_even_when_all_three_blocks_break(world, monkeypatch, capsys):
    """增补 D1（Judge P2-1）：三块同时出错。导出目录下的所有文件里没有类型名；结果里有；命令行打到标准输出（电脑上的导出日志）的那一行里也有。"""
    def boom(*a, **k):
        raise ZeroDivisionError("987654.32 /home/x")
    for victim in ("paper_series", "stock_prices", "progress"):
        monkeypatch.setattr(series, victim, boom)
    res = export(world)
    assert res["published"] and res["blocked"] == [] and core.verify_snapshot(world.out_root / D)["ok"]
    assert res["chart_errors"] == ["净值图 ZeroDivisionError", "进度条 ENS20 ZeroDivisionError", "进度条 ENS63 ZeroDivisionError",
                                   "走势图 000001.SZ ZeroDivisionError", "走势图 600000.SH ZeroDivisionError", "走势图 600109.SH ZeroDivisionError"]
    assert_no_type_name_in_any_exported_file(world.out_root)
    health = doc(world, "ops/health.json")
    assert [n for n in health["notes"] if "图表" in n] == [series.CHART_ERRORS_NOTE] and find_violation(health) is None
    # 命令行：run 把结果整行打印到标准输出（qmm-export.service 记进电脑上的导出日志）；last_run.json 在导出目录里，不带类型名
    from quantmind.v2.mobile_export import __main__ as mx
    real = mx.run_export
    monkeypatch.setattr(mx, "run_export", lambda paths, **kw: real(paths, cal=Calendar(LONG), clock=lambda: LATER, data_date=D))
    monkeypatch.setattr(mx, "git_head", lambda: None)
    for k, v in {"QM_MOBILE_EXPORT": "1", "QM_MOBILE_EXPORT_ROOT": world.out_root, "QM_MOBILE_EXPORT_DATA_ROOT": world.data_root,
                 "QM_MOBILE_EXPORT_CLAUDE_ROOT": world.claude_root, "QM_MOBILE_EXPORT_LOG_DIR": world.log_dir, "QM_MOBILE_EXPORT_LAKE": world.lake,
                 "QM_MOBILE_EXPORT_ALLOW_ROOT": world.out_root.parent.parent}.items():
        monkeypatch.setenv(k, str(v))
    capsys.readouterr()
    assert mx.main(["run"]) in (0, 3)
    out = capsys.readouterr().out
    assert json.loads(out.strip().splitlines()[-1])["chart_errors"] == res["chart_errors"] and "ZeroDivisionError" in out
    assert (world.out_root / "last_run.json").is_file()
    assert_no_type_name_in_any_exported_file(world.out_root)


def test_one_bad_stock_does_not_take_the_others_down(world, monkeypatch):
    real = series.stock_prices

    def picky(ctx, t, frame):
        if t == "600000.SH":
            raise KeyError("987654.32")
        return real(ctx, t, frame)
    monkeypatch.setattr(series, "stock_prices", picky)
    res = export(world)
    assert stock(world, "600000.SH")["data"]["prices"] is None and stock(world, "600000.SH")["data"]["prices_note"] == series.PRICES_ERROR
    assert res["chart_errors"] == ["走势图 600000.SH KeyError"]
    assert stock(world, "600109.SH")["data"]["prices"]["n_points"] == 60 and stock(world, "000001.SZ")["data"]["prices"]["n_points"] == 59


# ---------------------------------------------------------------------------- 增补 D：d9 的误判、措辞、契约文档、两段防御代码
def test_series_source_has_no_braces_that_the_export_d9_check_would_read_as_code_first():
    """增补 D2（Judge P2-2）：export-d9 用这个正则禁“代码在前、名称在后”的拼法；series.py 走势图那一行的 f-string 被它误判过。"""
    text = Path(series.__file__).read_text(encoding="utf-8")
    assert not re.search(r"\{[^{}]*ticker[^{}]*\}\s*\{[^{}]*name[^{}]*\}", text)
    assert not re.search(r"\(\s*pub\[\"ticker\"\]\s*,\s*pub\[\"name\"\]\s*\)", text)


def test_progress_rows_say_progress_bar_not_this_chart_when_a_check_stops_them(world, monkeypatch):
    """增补 D4（Judge P3-K）：进度条被数值检查、隐私检查拦下，或原因过不了隐私闸时，说“进度条”，不说“这张图”。"""
    def notes(now):
        export(world, now=now)
        return [(r["progress"], r["progress_note"]) for r in doc(world, "judge/scoreboard.json")["data"]["rows"]]
    real_check, real_progress = series.check_block, series.progress

    def no_progress(key, b):
        if key == "progress":
            raise series.Unavailable(series.OUT_OF_RANGE)
        return real_check(key, b)
    monkeypatch.setattr(series, "check_block", no_progress)
    assert notes(NOW) == [(None, series.PROGRESS_OUT_OF_RANGE)] * 2 and paper(world)["data"]["series"] is not None
    monkeypatch.setattr(series, "check_block", real_check)
    monkeypatch.setattr(series, "progress", lambda cal, d, o: real_progress(cal, d, o) | {"unit": "规模 30万元"})
    assert notes(datetime(2026, 11, 6, 19, 0, tzinfo=UTC)) == [(None, series.PROGRESS_BLOCKED)] * 2
    monkeypatch.setattr(series, "progress", real_progress)
    monkeypatch.setattr(series, "PROGRESS_NOTE", "规模 30万元")
    got = notes(datetime(2026, 11, 6, 20, 0, tzinfo=UTC))
    assert [n for _, n in got] == [series.PROGRESS_FALLBACK] * 2 and all(p is not None for p, _ in got)
    for n in (series.PROGRESS_OUT_OF_RANGE, series.PROGRESS_BLOCKED, series.PROGRESS_FALLBACK):
        assert n.startswith("进度条") and "这张图" not in n
        assert_reads_like_a_sentence_for_the_user(n)
    assert series._note("规模 30万元") == series.FALLBACK                     # 净值图、走势图仍是“这张图暂时不画”


def test_no_paper_control_for_the_data_day_names_the_day_instead_of_today(tmp_path):
    """增补 D4：快照落后时“今天”不是数据日，所以写出数据日。"""
    ctx = SimpleNamespace(d=D, paths=SimpleNamespace(data_root=tmp_path, lake=tmp_path))
    with pytest.raises(series.Unavailable) as e:
        series.paper_series(ctx)
    assert str(e.value) == f"{D} 还没有纸面对照的结果，净值图暂时不画"
    assert_reads_like_a_sentence_for_the_user(str(e.value))


def test_contract_doc_has_every_fixed_reason_and_no_stale_wording():
    """增补 D5（Judge P3-L）：series.py 的每一句原因都在契约文档里逐字出现；契约文档里没有已经不用的说法。"""
    repo = Path(series.__file__).resolve().parents[3]
    text = (repo / "docs/v2/mobile_export_series.md").read_text(encoding="utf-8")
    src_text = Path(series.__file__).read_text(encoding="utf-8")
    reasons = [r.replace("{shown}", "<日期>").replace("{ctx.d}", "<数据日>") for r in re.findall(r'Unavailable\(f?"([^"]+)"\)', src_text)]
    fixed = [getattr(series, k) for k in ("BLOCKED", "OUT_OF_RANGE", "FALLBACK", "PAPER_ERROR", "PRICES_ERROR", "PROGRESS_ERROR", "PROGRESS_BLOCKED",
                                          "PROGRESS_OUT_OF_RANGE", "PROGRESS_FALLBACK", "CHART_ERRORS_NOTE")]
    for r in [*reasons, *fixed, build.NO_PRICES]:
        assert r in text, r
    for stale in ("这部分", "没有写出", "记在 `ops/health.json`", "图表数据出错", "今天的指数行情", "今天的行情", "今天还没有", "只更新到 别的日子"):
        assert stale not in text, stale


def test_odd_object_names_are_not_copied_into_the_export_log(world, monkeypatch):
    """增补 D6（Judge P3-M，变异 Z10）：进度条那一处的对象名要先查；不能当键用的对象名记成“某个对象”。"""
    real = series._scoreboard

    def odd(ctx, doc, log=None):
        rows = doc["data"]["rows"]
        rows[0]["object"], rows[1]["object"] = {"名字": "ENS20\n第二行"}, ["x" * 50]            # 查常数时就出错（不能当字典的键）
        return real(ctx, doc, log)
    monkeypatch.setattr(series, "_scoreboard", odd)
    res = export(world)
    assert res["chart_errors"] == ["进度条 某个对象 TypeError", "进度条 某个对象 TypeError"]
    assert all(r["progress_note"] == series.PROGRESS_ERROR for r in doc(world, "judge/scoreboard.json")["data"]["rows"])
    assert_no_type_name_in_any_exported_file(world.out_root)


def test_failing_to_add_the_health_sentence_does_not_stop_the_export(world, monkeypatch):
    """增补 D6（Judge P3-M，变异 Z11）：往 ops/health.json 加那句话的一步出错时，导出照常发布，出错清单照常返回。"""
    def broken(raw, log):
        raise RuntimeError("x")

    def boom(*a, **k):
        raise ValueError("987654.32")
    monkeypatch.setattr(series, "_log_errors", broken)
    monkeypatch.setattr(series, "paper_series", boom)
    res = export(world)
    assert res["published"] and res["blocked"] == [] and core.verify_snapshot(world.out_root / D)["ok"]
    assert res["chart_errors"] == ["净值图 ValueError"] and paper(world)["data"]["series_note"] == series.PAPER_ERROR
    assert not [n for n in doc(world, "ops/health.json")["notes"] if "图表" in n]
    assert stock(world, "600109.SH")["data"]["prices"]["n_points"] == 60


# ---------------------------------------------------------------------------- 增补 E：导出包里其余几处异常类型名
FREEZE_CANARY = "FileNotFoundError: [Errno 2] No such file or directory: '/home/lenovo/judge_canary/brain_memo.json'"   # Judge j6_probe 的写法


def _set_freeze_reason(paths, reasons: dict) -> None:
    """改账本 status.json 里几段的冻结原因（冻结任务原样写进去的文字）。"""
    p = paths.data_root / "v2/decision_ledger/status.json"
    st = json.loads(p.read_text(encoding="utf-8"))
    for sec, why in reasons.items():
        st["sections"].setdefault(sec, {"status": "missing", "at": None})
        st["sections"][sec] |= {"status": "missing", "reason": why}
    p.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("what", ["stock_doc", "pillars", "regime", "charts", "ledger", "all"])
def test_no_exception_type_name_or_message_in_any_exported_file_whatever_breaks(world, monkeypatch, what):
    """增补 E4：各种注入异常的情形下，导出目录下每一个文件都搜不到异常类型名和异常消息；类型名只在 run_export 的结果（导出日志）里。

    整次导出失败时只留下 last_run.json，它的 error 是类型名，只留在电脑上（增补 E3，另有一条测试钉住网关不转发），不在这条测试的范围里。
    """
    def boom(*a, **k):
        raise ZeroDivisionError("987654.32 金丝雀账户甲 /home/x")
    parts = {"stock_doc", "pillars", "regime", "charts", "ledger"} if what == "all" else {what}
    if "ledger" in parts:                                             # 增补 F（Judge P2-3）：冻结任务把“类型名: 消息（带路径）”写进了 status.json
        _set_freeze_reason(world, {"brain": FREEZE_CANARY})
    if "stock_doc" in parts:
        real = build._stock_doc

        def flaky(ctx, t, *a):
            if t == "600109.SH":
                raise LookupError("987654.32 /home/x")
            return real(ctx, t, *a)
        monkeypatch.setattr(build, "_stock_doc", flaky)
    if "pillars" in parts:
        next((world.data_root / "v2/pillars/scores").rglob(f"{D}.parquet")).write_bytes(b"not a parquet 987654.32 /home/x")
    if "regime" in parts:
        monkeypatch.setattr(src, "regime_day", boom)
    if "charts" in parts:
        for victim in ("paper_series", "stock_prices", "progress"):
            monkeypatch.setattr(series, victim, boom)
    res = export(world)
    assert res["published"] and res["blocked"] == [] and core.verify_snapshot(world.out_root / D)["ok"]
    logged = res["export_errors"] + res["chart_errors"]
    assert logged and all("987654" not in x and "/home" not in x for x in logged)
    assert_no_type_name_in_any_exported_file(world.out_root)
    blob = text_blob(world.out_root).decode("utf-8", errors="replace")
    for name in {x.split()[-1] for x in logged}:                     # 每个记下的类型名（包括不以 Error 结尾的，比如 pyarrow 的 ArrowInvalid）都不在任何文件里
        assert name not in blob, name
    assert "987654" not in blob and "/home/x" not in blob and "金丝雀账户甲" not in blob
    assert "judge_canary" not in blob and "Errno" not in blob and "/home/" not in blob and "No such file" not in blob
    want = []          # 顺序：态势标签（make_ctx）、账本冻结（增补 H1：status.json 在第一次用到时查一次，早于 ops/health.json）、四维评分、个股详情
    if "regime" in parts:
        want.append("态势标签 ZeroDivisionError")
        step = {s["id"]: s for s in doc(world, "ops/health.json")["data"]["steps"]}["regime"]
        assert step["status"] == "failed" and step["reason"] == build.REGIME_ERROR == "读取态势标签时出了错，详情见电脑上的导出日志"
        assert doc(world, "judge/regime.json")["status"] == "failed"
    if "pillars" in parts:
        pe = [x for x in res["export_errors"] if x.startswith("四维评分 ")]
        assert len(pe) == 1 and len(pe[0].split()) == 2
        want += pe
        assert doc(world, "research/stocks.json")["data"]["pillars_reason"] == build.PILLARS_ERROR == "四维评分文件读不出来，四维拆解暂时不显示"
        assert stock(world, "600000.SH")["data"]["pillars_reason"] == build.PILLARS_ERROR
    if "stock_doc" in parts:
        want.append("个股详情 600109.SH LookupError")
        s = stock(world, "600109.SH")
        assert s["status"] == "missing" and s["reason"] == build.STOCK_ERROR == "这只股票的数据生成时出了错，暂时不显示；别的票不受影响"
    if "ledger" in parts:
        want.insert(1 if "regime" in parts else 0, "账本冻结 brain FileNotFoundError")
        step = {s["id"]: s for s in doc(world, "ops/health.json")["data"]["steps"]}["ledger_freeze"]
        assert step["reason"] == "3/4 段冻结。brain：" + build.FREEZE_ERROR and build.FREEZE_ERROR == "这一段冻结时出了错，详情见电脑上的日志"
        assert step["detail"]["sections"]["brain"]["reason"] == build.FREEZE_ERROR
    assert res["export_errors"] == want
    assert (res["chart_errors"] != []) is ("charts" in parts)
    for sentence in (build.REGIME_ERROR, build.PILLARS_ERROR, build.STOCK_ERROR):
        assert find_violation({"x": sentence}) is None and not re.search(r"[A-Za-z_/]", sentence)


def test_judge_j6_probe_a_freeze_error_with_a_path_never_reaches_ops(tmp_path):
    """增补 F2（Judge P2-3 的复现，j6_probe.py 的场景，只用合成数据）：冻结任务把“类型名: 消息（带路径）”写进 status.json，
    ops/ 下所有文件里都没有类型名、消息和路径；类型名只进 export_errors。"""
    w = make_world(tmp_path)
    _set_freeze_reason(w, {"brain": FREEZE_CANARY})
    res = run_export(w, cal=Calendar(LONG), clock=lambda: NOW)
    assert res["published"] and res["blocked"] == [] and res["export_errors"] == ["账本冻结 brain FileNotFoundError"]
    ops = w.out_root / D / "ops"
    files = sorted(p for p in ops.rglob("*") if p.is_file())
    assert any(p.name == "health.json" for p in files)
    for p in files:
        s = p.read_text(encoding="utf-8", errors="replace")
        for bad in ("FileNotFoundError", "Errno", "No such file", "judge_canary", "/home/"):
            assert bad not in s, (p.name, bad)
        assert TYPE_NAME.search(s) is None, p.name
    assert_no_type_name_in_any_exported_file(w.out_root)


def _template(node) -> str:
    """missing(...) 的参数还原成模板串：f-string 的占位写成 ast.unparse 的原文；拼接写成两段；别的写原文（增补 G2）。"""
    import ast
    if isinstance(node, ast.JoinedStr):
        return "f:" + "".join(v.value if isinstance(v, ast.Constant) else "{" + ast.unparse(v.value) + "}" for v in node.values)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return "s:" + node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return "+:" + _template(node.left) + " + " + ast.unparse(node.right)
    return "x:" + ast.unparse(node)


def _freeze_calls() -> tuple[list[str], list[str], list[str]]:
    """用 ast 读 decision_ledger/freeze.py（增补 G2，Judge P3-Q）：全部 missing(...) 调用（按行列排序的模板串）、全部 status 不是 "ok" 的
    Frozen(...) 调用、以及 where 的赋值。不管写成单引号、变量、str(e)、拼接还是换行，都会出现在这里。"""
    import ast

    from quantmind.v2.decision_ledger import freeze
    tree = ast.parse(Path(freeze.__file__).read_text(encoding="utf-8"))
    calls, frozen, where = [], [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
            fn = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
            if fn == "missing":
                one = len(node.args) == 1 and not node.keywords
                calls.append((node.lineno, node.col_offset, _template(node.args[0]) if one else "call:" + ast.unparse(node)))
            elif fn == "Frozen":
                st = next((k.value for k in node.keywords if k.arg == "status"), None)
                if st is not None and not (isinstance(st, ast.Constant) and st.value == "ok"):
                    frozen.append(ast.unparse(node))
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "where" for t in node.targets):
            where.append(ast.unparse(node.value))
    return [t for _, _, t in sorted(calls)], frozen, where


FREEZE_MISSING_CALLS = [                                              # freeze.py 现在的 12 处 missing(...)，按出现的先后
    "f:没有 formal/{d}/report.json（当天正式日报没生成）",
    "f:report.json 的 as_of 是 {rep.get('as_of')}，不是 {d}",
    "f:没有 {d} 的否决表",
    "f:没有 research/daily/{d}/brain_memo.json（大脑当天没有运行）",
    "f:brain_memo{where} 的 as_of 是 {memo.get('as_of')}，不是 {d}",
    "f:没有 {d} 的四维评分，盘前计划生成不了候选",
    "f:{d} 既没有态势标注也没有四维评分",
    "+:s:盘前计划还没有当日态势： + '；'.join(plan.get('notes') or [])",
    "f:没有 formal/{d}/report.json，无法确定纸面账户",
    "x:str(e)",
    "f:{type(e).__name__}: {e}",
    "x:str(e)",
]


def _freeze_literals() -> list[str]:
    """freeze.py 里 missing(...) 的字面量（f-string 的占位原样留着；拼接只取第一段；str(e) 不算），由 ast 取（增补 G2）。"""
    out = []
    for t in _freeze_calls()[0]:
        if t.startswith("f:") or t.startswith("s:"):
            out.append(t[2:])
        elif t.startswith("+:s:"):
            out.append(t[4:].split(" + ")[0])
    return out


def test_freeze_py_missing_calls_are_pinned_by_ast():
    """增补 G2（Judge P3-Q）：freeze.py 里 missing(...) 的处数（12）和每处的写法逐条钉住；status 不是 ok 的 Frozen(...) 只有 missing() 自己那 1 处；
    where 的写法也钉住。freeze.py 新加、删掉、改写任何一处，这条都变红，提醒先看导出的白名单要不要跟。"""
    calls, frozen, where = _freeze_calls()
    assert calls == FREEZE_MISSING_CALLS
    assert len(calls) == 12
    assert frozen == ["Frozen(status='missing', reason=reason)"]
    assert where == ["'' if pk.is_primary else f'（{pk.root.name} 根）'"]


def test_ledger_freeze_reasons_are_a_whitelist_of_the_freeze_jobs_own_sentences(world):
    """增补 F1、F2：status.json 里的冻结原因，只有冻结任务自己的已知句子原样显示（reason 和 detail 两处）；别的一律换成固定的人话，
    原文只记类型名进 export_errors。白名单要认得 freeze.py 里的每一句字面量。"""
    ctx = build.make_ctx(world, Calendar(LONG), NOW, D)
    root = sorted(build.known_claude_root_names(ctx))[0]                 # 增补 G1：根名位只认已知的研究根名
    sample = {"{d}": D, "{rep.get('as_of')}": PREV, "{memo.get('as_of')}": "None", "{where}": f"（{root} 根）"}
    known, errors = [], []
    for lit in _freeze_literals():
        if "{type(" in lit or "{e}" in lit:
            errors.append(lit)                                         # “类型名: 消息”：不许原样显示
            continue
        s = lit
        for k, v in sample.items():
            s = s.replace(k, v)
        assert "{" not in s, lit                                       # freeze.py 新加了别的占位：先补样例和白名单
        known.append(s)
    assert len(known) == 9 and errors == ["{type(e).__name__}: {e}"]
    cases ={f"known_{chr(97 + i)}": (s, build.FREEZE_NO_REGIME if s.startswith(build.FREEZE_NO_REGIME + "：") else s) for i, s in enumerate(known)}
    cases["s_notes"] = ("盘前计划还没有当日态势：备注里有 /home/x 和 ValueError", build.FREEZE_NO_REGIME)
    cases["s_also_where"] = (f"brain_memo 的 as_of 是 {PREV}，不是 {D}", f"brain_memo 的 as_of 是 {PREV}，不是 {D}")
    bad = {"b_exc": (FREEZE_CANARY, build.FREEZE_ERROR, "FileNotFoundError"),
           "b_privacy": ("文字里有金额，不能写进账本：规模 30万元", build.FREEZE_OTHER, "原因不在已知句子里"),         # PrivacyError 的 str(e)
           "b_lookup": ("'paper_a' 没有持仓诊断", build.FREEZE_OTHER, "原因不在已知句子里"),                          # LookupError 的 str(e)
           "b_old": ("大脑当天没有运行", build.FREEZE_OTHER, "原因不在已知句子里"),                                      # 旧措辞
           "b_masked": (f"没有 formal/{D}/report.json（当天正式日报没生成）■", build.FREEZE_OTHER, "原因不在已知句子里"),
           "b_prefix": (f"没有 {D} 的否决表 /home/x", build.FREEZE_OTHER, "原因不在已知句子里"),                          # 前缀对、后面多了东西
           "b_asof": (f"report.json 的 as_of 是 /home/x，不是 {D}", build.FREEZE_OTHER, "原因不在已知句子里")}
    secs = {k: {"status": "missing", "at": None, "reason": v[0]} for k, v in cases.items()} | {k: {"status": "missing", "at": None, "reason": v[0]} for k, v in bad.items()}
    secs["Bad Key: /home/x"] = {"status": "missing", "at": None, "reason": FREEZE_CANARY}
    st = {"decision_date": D, "all_ok": False, "n_ok": 0, "n_sections": len(secs), "sections": secs, "chain": {"verify_ok": True}}
    step = build.ledger_step(ctx, st)
    det = step["detail"]["sections"]
    for k, (_raw, shown) in cases.items():
        assert det[k]["reason"] == shown and f"{k}：{shown}" in step["reason"], k
    for k, (_raw, shown, _t) in bad.items():
        assert det[k]["reason"] == shown and f"{k}：{shown}" in step["reason"], k
    assert det["某段"]["reason"] == build.FREEZE_ERROR and "某段：" + build.FREEZE_ERROR in step["reason"] and "Bad Key" not in json.dumps(step)
    assert sorted(ctx.export_errors) == sorted([f"账本冻结 {k} {t}" for k, (_r, _s, t) in bad.items()] + ["账本冻结 某段 FileNotFoundError"])
    out = json.dumps(step, ensure_ascii=False)
    for leak in ("/home/", "Errno", "30万", "ValueError", "FileNotFoundError", "■", "'paper_a'"):
        assert leak not in out, leak
    for sentence in (build.FREEZE_ERROR, build.FREEZE_OTHER, build.FREEZE_NO_REGIME):
        assert find_violation({"x": sentence}) is None and not re.search(r"[A-Za-z_/]", sentence)


FULLWIDTH = str.maketrans("0123456789", "０１２３４５６７８９")
ARABIC_INDIC = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def test_brain_root_name_and_dates_in_freeze_reasons_only_take_known_values(world):
    """增补 G1（Judge P3-P，变异 L01、L02）：根名位只认已知的研究根名；日期位只认 ASCII 数字。别的都换成固定句子并记进 export_errors。"""
    ctx = build.make_ctx(world, Calendar(LONG), NOW, D)
    roots = sorted(build.known_claude_root_names(ctx))
    assert roots and all(r.endswith("_claude") or r == world.research_claude.name for r in roots)
    keep = [f"brain_memo 的 as_of 是 None，不是 {D}", *(f"brain_memo（{r} 根） 的 as_of 是 {PREV}，不是 {D}" for r in roots)]
    for text in keep:
        assert build.freeze_reason(ctx, "brain", text) == text, text
    assert ctx.export_errors == []
    bad_roots = ["/home/x", "FileNotFoundError", "98765432", "AKIA0123456789ABCDEF", "other_root", roots[0] + "x", "x" + roots[0]]
    fw, ai = D.translate(FULLWIDTH), D.translate(ARABIC_INDIC)
    bad = [f"brain_memo（{r} 根） 的 as_of 是 None，不是 {D}" for r in bad_roots]
    bad += [f"没有 {fw} 的否决表", f"没有 {ai} 的否决表", f"没有 formal/{fw}/report.json（当天正式日报没生成）",
            f"brain_memo 的 as_of 是 {PREV.translate(ARABIC_INDIC)}，不是 {D}", f"{fw} 既没有态势标注也没有四维评分",
            f"report.json 的 as_of 是 None，不是 {ai}"]
    for text in bad:
        assert build.freeze_reason(ctx, "brain", text) == build.FREEZE_OTHER, text
    assert ctx.export_errors == ["账本冻结 brain 原因不在已知句子里"] * len(bad)


def _ledger_status(**over) -> dict:
    ok = {"status": "ok", "at": "2026-11-06T23:53:01.000000+08:00", "backfilled": False, "reconstructed": False, "n_items": 3}
    st = {"run_at": "2026-11-06T23:53:01.000000+08:00", "decision_date": D, "all_ok": True, "n_ok": 4, "n_sections": 4, "any_backfilled": False,
          "sections": {s: dict(ok) for s in ("paper_orders", "veto", "premarket", "brain")}, "drift": ["premarket"], "chain": {"n": 5, "verify_ok": True}}
    for k, v in over.items():
        if k.startswith("sec_"):
            st["sections"]["brain"][k[4:]] = v
        else:
            st[k] = v
    return st


@pytest.mark.parametrize(("label", "over", "logged", "fails"), [
    ("good", {}, [], False),
    ("date_newline", {"decision_date": f"{D}\n"}, ["账本状态 decision_date 格式不对"], True),
    ("date_fullwidth", {"decision_date": D.translate(FULLWIDTH)}, ["账本状态 decision_date 格式不对"], True),
    ("date_path", {"decision_date": "/home/x"}, ["账本状态 decision_date 格式不对"], True),
    ("n_ok_bool", {"n_ok": True}, ["账本状态 n_ok 格式不对"], True),
    ("n_ok_str", {"n_ok": "3 FileNotFoundError"}, ["账本状态 n_ok 格式不对"], True),
    ("n_sections_big", {"n_sections": 98765432}, ["账本状态 n_sections 格式不对"], True),
    ("run_at_path", {"run_at": "/home/x"}, ["账本状态 run_at 格式不对"], False),
    ("run_at_fullwidth", {"run_at": "2026-11-06T23:53:01+08:00".translate(FULLWIDTH)}, ["账本状态 run_at 格式不对"], False),
    ("any_backfilled_str", {"any_backfilled": "yes /home/x"}, ["账本状态 any_backfilled 格式不对"], False),
    ("verify_ok_str", {"chain": {"verify_ok": "ValueError"}}, ["账本状态 chain.verify_ok 格式不对"], False),
    ("drift_path", {"drift": ["premarket", "/home/x"]}, ["账本状态 drift 格式不对"], False),
    ("sec_status", {"sec_status": "FAILED: /home/x"}, ["账本状态 sections.status 格式不对"], False),
    ("sec_at", {"sec_at": "FileNotFoundError"}, ["账本状态 sections.at 格式不对"], False),
    ("sec_backfilled", {"sec_backfilled": "no"}, ["账本状态 sections.backfilled 格式不对"], False),
    ("sec_reconstructed", {"sec_reconstructed": 1}, ["账本状态 sections.reconstructed 格式不对"], False),
    ("sec_n_items", {"sec_n_items": -1}, ["账本状态 sections.n_items 格式不对"], False),
])
def test_other_status_json_fields_are_checked_before_they_reach_ops(world, label, over, logged, fails):
    """增补 G3（Judge P3-R）：ledger_step 抄过来的其余字段逐个查类型和形状。不合规写成空、记进 export_errors（字段名是常数，不抄原文）；
    decision_date、n_ok、n_sections 不合规时，这一步换成固定的话，状态 failed。"""
    ctx = build.make_ctx(world, Calendar(LONG), NOW, D)
    step = build.ledger_step(ctx, _ledger_status(**over))
    assert ctx.export_errors == logged, label
    out = json.dumps(step, ensure_ascii=False)
    for leak in ("/home/", "FileNotFoundError", "ValueError", "FAILED", "98765432", "yes", "\\n"):
        assert leak not in out, (label, leak)
    assert "０" not in out and "٠" not in out
    if fails:
        assert step["status"] == "failed" and step["reason"] == build.LEDGER_STATUS_BAD == "账本的状态文件格式不对，详情见电脑上的日志"
    elif label == "sec_status":
        assert step["status"] == "missing" and step["detail"]["sections"]["brain"]["status"] is None and "brain：未冻结" in step["reason"]
    else:
        assert step["status"] in ("ok", "missing") and step["reason"] != build.LEDGER_STATUS_BAD
    if label == "good":
        assert step["status"] == "ok" and step["detail"]["sections"]["brain"]["at"] == "2026-11-06T23:53:01.000000+08:00" and step["detail"]["drift"] == ["premarket"]
    for sentence in (build.LEDGER_STATUS_BAD,):
        assert find_violation({"x": sentence}) is None and not re.search(r"[A-Za-z_/]", sentence)


def test_paper_summary_in_the_test_world_is_self_consistent(world):
    """增补 G4：测试世界的每档汇总由 paper_control.summarize 算，导出里 account_minus_control 恰好等于两者之差（d4f2436 上是 −0.048 对 −5.27%）。"""
    export(world)
    tiers = paper(world)["data"]["tiers"]
    assert len(tiers) == 3
    for name, t in tiers.items():
        assert abs(t["account_minus_control"] - (t["account_ret"] - t["control_ret"])) <= 1e-12, name
        assert t["avg_exposure"] != 0.5 or name == "paper_c", name                        # 不再是夹具常数（没有成交的那档仓位恒为 0）
    assert abs(tiers["paper_a"]["account_minus_control"] - (-0.048)) > 1e-3


# ---------------------------------------------------------------------------- 裁定 D26：交易日序号 td（增补 G7）
def test_td_counts_trading_days_from_the_first_point(world):
    """td 是完整交易日历上的序号差：纸面 8 天是 0..7；个股停牌三天时 td 跳 4；第一个 0、严格递增、和 dates 等长。"""
    export(world)
    s = paper(world)["data"]["series"]
    assert s["td"] == list(range(8)) and len(s["td"]) == len(s["dates"])
    full = stock(world, "600109.SH")["data"]["prices"]
    assert full["td"] == list(range(60))
    p = stock(world, "600000.SH")["data"]["prices"]
    want = [LONG.index(x) - LONG.index(p["dates"][0]) for x in p["dates"]]
    assert p["td"] == want and len(p["td"]) == p["n_points"] == 57
    gaps = [b - a for a, b in zip(p["td"], p["td"][1:], strict=False)]
    assert sorted(set(gaps)) == [1, 4] and gaps.count(4) == 1                   # 停牌的三天也是交易日：跳号
    assert p["td"] != list(range(len(p["dates"])))                              # 不是下标
    for b, key in ((s, "series"), (p, "prices")):
        assert series.check_block(key, b) is b


def test_td_follows_the_sampled_dates_beyond_sixty_and_two_hundred_sixty_days(tmp_path):
    """抽点之后 td 按抽出来的日期算，体现真实间隔；序列超过 60 天时 td 也超过 60（D26：calendar.json 只有 60 天，所以要导出自己给）。"""
    paths = make_world(tmp_path)
    days = LONG[LONG.index(D) - 599:LONG.index(D) + 1]
    f = [1.0] * 600
    f[333] = 0.7                                                                 # 一个不在网格上的最深点：多留的点
    write_ledger(paths, days, dict.fromkeys(BASE, f), {k: [] for k in BASE})
    export(paths)
    s = paper(paths)["data"]["series"]
    want = [LONG.index(x) - LONG.index(s["dates"][0]) for x in s["dates"]]
    assert s["td"] == want and s["td"][-1] == 599 and s["td"][0] == 0
    gaps = [b - a for a, b in zip(s["td"], s["td"][1:], strict=False)]
    assert max(gaps) <= s["sampled_every"] and min(gaps) >= 1 and len(set(gaps)) > 1 and max(gaps) > 1
    assert days[333] in s["dates"] and s["td"][s["dates"].index(days[333])] == 333
    cal_days = [(pd.Timestamp(x) - pd.Timestamp(s["dates"][0])).days for x in s["dates"]]
    assert s["td"] != cal_days and s["td"] != list(range(len(s["dates"])))       # 不是日历日，也不是下标
    assert series.check_block("series", s) is s


def test_td_across_a_long_holiday_counts_trading_days_only(tmp_path):
    """跨长假：长假不是交易日，td 连续加 1，而日历日相差一周以上。"""
    paths = make_world(tmp_path)
    cal = [x for x in LONG if not ("2026-10-01" <= x <= "2026-10-07")]          # 国庆：这五个工作日不开市
    days = [x for x in cal if "2026-09-21" <= x <= D]
    n = len(days)
    write_ledger(paths, days, dict.fromkeys(BASE, [1.0] * n), {k: [] for k in BASE})
    run_export(paths, cal=Calendar(cal), clock=lambda: NOW)
    s = paper(paths)["data"]["series"]
    assert s["dates"] == days and s["td"] == list(range(n))
    i = days.index("2026-10-08")
    assert (pd.Timestamp(days[i]) - pd.Timestamp(days[i - 1])).days == 8 and s["td"][i] - s["td"][i - 1] == 1      # 09-30 到 10-08


def test_td_is_null_when_a_date_is_not_on_the_calendar_and_bad_td_is_refused():
    """日期不在日历上：td 给空，不猜。成品检查拒收坏的 td。"""
    assert series.trading_day_offsets(Calendar(LONG), [PREV, D]) == [0, 1]
    assert series.trading_day_offsets(Calendar(LONG), [D, "2026-11-07"]) is None              # 星期六
    good = _block_of(5) | {"td": [0, 1, 2, 3, 4]}
    assert series.check_block("series", good) is good and series.check_block("series", _block_of(5) | {"td": None})
    for td in ([1, 2, 3, 4, 5], [0, 1, 1, 2, 3], [0, 2, 1, 3, 4], [0, 1, 2, 3], [0, 1, 2, 3, 4, 5], [0, 1, 2, 3, True], [0, 1.0, 2, 3, 4],
               [0, 1, 2, 3, 100001], "0,1,2,3,4", [-1, 0, 1, 2, 3]):
        with pytest.raises(series.Unavailable, match="数值检查"):
            series.check_block("series", _block_of(5) | {"td": td})
    p = _prices_of(3) | {"td": [0, 2, 5]}
    assert series.check_block("prices", p) is p
    with pytest.raises(series.Unavailable, match="数值检查"):
        series.check_block("prices", _prices_of(3) | {"td": [0, 0, 1]})


# ---------------------------------------------------------------------------- 手机端禁用词（增补 G8）
# 来源：设计仓库 D:\qm_mobile_design\mobile\scripts\forbidden_words.json（npm run check:words 用的词表，出自《产品与页面方案 v2》4.2 节），
# 2026-11-20 只读复制。“稳”按单字禁止。设计仓库改了词表要同步改这里
FORBIDDEN_WORDS = ["跑赢", "有效", "失效", "胜率", "推荐买入", "强烈", "必涨", "稳"]


def _package_strings() -> list[tuple[str, int, str]]:
    """mobile_export 包里全部字符串常量（含 f-string 的固定部分），不含文档字符串（文档字符串不下发）。"""
    import ast
    out = []
    for p in sorted(Path(series.__file__).parent.glob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        docs = set()
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docs.add(id(body[0].value))
        out += [(p.name, n.lineno, n.value) for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]
    return out


def test_no_forbidden_word_in_any_fixed_string_of_the_export_package():
    """增补 G8：导出包里会下发的固定句子都在字符串常量里；任何一个含手机端禁用词就红（d4f2436 的 PROGRESS_NOTE 含“有效”）。"""
    strings = _package_strings()
    assert len(strings) > 300 and any(s == series.PROGRESS_NOTE for _f, _l, s in strings)
    hits = [(f, line, w) for f, line, s in strings for w in FORBIDDEN_WORDS if w in s]
    assert hits == []
    assert "有效" not in series.PROGRESS_NOTE and "能计入结论的段数" in series.PROGRESS_NOTE


def test_no_forbidden_word_in_the_fixed_sentences_the_export_writes(world, monkeypatch):
    """增补 G8：导出一次（再加一次进度条出错、走势图出错），导出自己写的说明和原因（*_note、reason、notes）都不含禁用词。
    上游原样转来的内容（例如研究卡片的文字）不在这一项的范围里。"""
    def texts(root: Path) -> list[str]:
        out = []

        def walk(x, key=""):
            if isinstance(x, dict):
                for k, v in x.items():
                    walk(v, k)
            elif isinstance(x, list):
                for v in x:
                    walk(v, key)
            elif isinstance(x, str) and (key.endswith("_note") or key in ("reason", "notes", "note", "full_index_name")):
                out.append(x)
        for p in sorted(root.rglob("*.json")):
            walk(json.loads(p.read_bytes()))
        return out
    export(world)
    seen = texts(world.out_root / D)
    assert series.PROGRESS_NOTE in seen and series.PAPER_NOTE in seen and series.PRICES_NOTE in seen
    monkeypatch.setattr(series, "progress", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(series, "stock_prices", lambda *a, **k: 1 / 0)
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    seen += texts(world.out_root / D)
    assert series.PROGRESS_ERROR in seen and series.PRICES_ERROR in seen
    hits = [(w, s) for s in seen for w in FORBIDDEN_WORDS if w in s]
    assert hits == []


def test_export_errors_are_capped_like_the_chart_errors(world, monkeypatch):
    """增补 E2：export_errors 最多 20 条，超出的合成一条“另有 N 处”。"""
    real = build.make_ctx

    def noisy(*a, **k):
        ctx = real(*a, **k)
        ctx.export_errors.extend(f"个股详情 6000{i:02d}.SH KeyError" for i in range(25))
        return ctx
    monkeypatch.setattr(build, "make_ctx", noisy)
    res = export(world)
    assert res["export_errors"] == [f"个股详情 6000{i:02d}.SH KeyError" for i in range(20)] + ["另有 5 处"]


def _body(r) -> str:
    return r.body.decode("utf-8", errors="replace") if isinstance(r.body, bytes) else str(r.body)


def test_last_run_json_stays_on_the_computer_and_the_gateway_never_forwards_its_error(tmp_path):
    """增补 E3：整次导出失败时 last_run.json 的 error 是类型名。网关够不到这个文件，h_latest 也只转发五个键，不转发 error。"""
    from test_mobile_gateway import Env
    e = Env(tmp_path)
    core.write_last_run(e.world.out_root, {"schema": core.SCHEMA, "started_at": "x", "finished_at": "2026-11-06T18:00:00Z", "rc": 1,
                                           "error": "ZeroDivisionError", "published": False, "unchanged": False, "data_date": None})
    assert json.loads((e.world.out_root / "last_run.json").read_bytes())["error"] == "ZeroDivisionError"
    r = e.call("GET", "/m/v1/sync/latest")
    assert r.status == 200 and sorted(r.json["data"]["last_export"]) == ["data_date", "finished_at", "published", "rc", "unchanged"]
    assert r.json["data"]["last_export"]["rc"] == 1 and "ZeroDivisionError" not in _body(r)
    for t in (e.g + "/ops/last_run.json", e.g + "/judge/last_run.json", e.g + "/me/last_run.json", e.g + "/ops/../../../last_run.json",
              e.g + "/ops/..%2F..%2F..%2Flast_run.json", "/m/v1/sync/last_run.json", "/m/v1/sync/g/last_run.json", "/m/v1/last_run.json", "/last_run.json"):
        r = e.call("GET", t)
        assert r.status in (400, 403, 404), (t, r.status)
        assert "ZeroDivisionError" not in _body(r), t


def test_exception_type_names_in_the_export_package_only_go_to_the_export_log():
    """增补 E1：mobile_export 包里每一处取异常类型名的地方，都只进出错清单、导出日志（stdout/stderr）或电脑上的 last_run.json。"""
    allowed = ("_log(log, ", "log.append(f", "export_errors.append(", "ctx.regime_error = type(ex).__name__", "finish(1, error=type(e).__name__)",
               "finish(2, error=type(e).__name__)", 'print(f"导出出错，没有发布：{type(e).__name__}"', 'if __name__ == "__main__":')
    pkg = Path(series.__file__).parent
    seen = 0
    for p in sorted(pkg.glob("*.py")):
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if "__name__" in line or "__qualname__" in line or "__class__" in line:
                assert any(a in line for a in allowed), f"{p.name}:{i}: {line.strip()}"
                seen += 1
            if re.search(r"\{(ex|e|exc)\}|str\((ex|e|exc)\)|traceback|format_exc", line):
                ok = ("note = str(ex)" in line or "failed = str(ex)" in line or "_FOR_PROGRESS.get(str(ex)" in line   # Unavailable：消息就是写给用户的那句
                      or "in PILLAR_CN.values() if cn == str(ex)" in line                                        # 只认四维的中文名
                      or "file=sys.stderr" in line)                                                              # 命令行打到电脑上的导出日志
                assert ok, f"{p.name}:{i}: {line.strip()}"
    assert seen >= 10


def test_same_clock_same_bytes_and_sources_are_not_written(world, tmp_path):
    before = {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in (tmp_path / "prod").rglob("*") if p.is_file()}
    export(world)
    a = all_bytes(world.out_root / D)
    other = src.Paths(data_root=world.data_root, claude_root=world.claude_root, log_dir=world.log_dir, lake=world.lake, out_root=tmp_path / "qm_app/again",
                      marker=world.marker, allow_roots=(tmp_path,), gw_state=world.gw_state)
    export(other)
    assert all_bytes(other.out_root / D) == a
    assert {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in (tmp_path / "prod").rglob("*") if p.is_file()} == before


# ---------------------------------------------------------------------------- 契约：旧客户端收得下
def obj(shape: dict):
    """照客户端 contract/validate.ts 的 obj：缺键才报错，多出来的键照收。"""
    def f(x, p="data"):
        if not isinstance(x, dict):
            return f"{p} 不是对象"
        for k, c in shape.items():
            if k not in x:
                if getattr(c, "optional", False):
                    continue
                return f"{p}.{k} 缺失"
            e = c(x[k], f"{p}.{k}")
            if e:
                return e
        return None
    return f


def exact(shape: dict):
    """照 validate.ts 的 exact：另外不许出现表外的键（客户端只在持仓比例版上用它）。"""
    inner = obj(shape)

    def f(x, p="data"):
        return inner(x, p) or next((f"{p}.{k} 不在白名单里" for k in x if k not in shape), None)
    return f


def _t(*types):
    return lambda x, p: None if isinstance(x, types) and not (isinstance(x, bool) and bool not in types) else f"{p} 类型不对"


def nullable(c):
    return lambda x, p: None if x is None else c(x, p)


def arr(c):
    return lambda x, p: f"{p} 不是列表" if not isinstance(x, list) else next((e for i, v in enumerate(x) if (e := c(v, f"{p}[{i}]"))), None)


def dict_of(c):
    return lambda x, p: f"{p} 不是对象" if not isinstance(x, dict) else next((e for k, v in x.items() if (e := c(v, f"{p}.{k}"))), None)


NUM, STR, ANY = _t(int, float), _t(str), lambda x, p: None
PAPER_TIER = {k: nullable(NUM) for k in ("account_ret", "control_ret", "account_minus_control", "account_max_dd", "control_max_dd", "avg_exposure",
                                         "n_days", "n")} | {"start": nullable(STR), "end": nullable(STR)}
V_PAPER = {"tiers": dict_of(obj(PAPER_TIER)), "tier_note": nullable(STR)}
SCORE_ROW = {"object": STR, "horizon": nullable(STR), "forward_since": nullable(STR), "segment_weeks": nullable(NUM),
             "looks_at_segments": nullable(arr(NUM)), "look_boundaries": nullable(dict_of(NUM)), "research_ic": nullable(NUM),
             "breakeven_ic": nullable(NUM), "min_weeks_to_decide": nullable(NUM), "tier": nullable(STR), "tier_note": nullable(STR),
             "forward": nullable(NUM), "forward_note": nullable(STR), "trials": nullable(NUM), "trials_note": nullable(STR)}
V_SCORE = {"prereg": STR, "alpha_one_sided": nullable(NUM), "z_downgrade": nullable(NUM), "rows": arr(obj(SCORE_ROW)),
           "not_available": arr(obj({"object": STR, "reason": STR})), "order_note": nullable(STR)}
V_STOCK_TOP = {"ticker": STR, "name": nullable(STR), "decision_date": STR, "on_lists": arr(ANY), "on_lists_note": nullable(STR),
               "evidence_note": nullable(STR), "pillars": ANY, "pillars_reason": nullable(STR), "pillars_source": nullable(STR), "wrong_if": ANY,
               "prices": ANY, "prices_note": nullable(STR)}


def test_old_client_validators_accept_the_new_fields(world):
    """旧客户端的三个校验（vPaperSummary、vScoreboard、vStockDoc）都是 obj：多出来的键照收。要是它们是 exact，就会整份拒收。"""
    export(world)
    pp, sb, st = paper(world)["data"], doc(world, "judge/scoreboard.json")["data"], stock(world, "600109.SH")["data"]
    assert pp["series"] and sb["rows"][0]["progress"] and st["prices"]
    assert obj(V_PAPER)(pp) is None and obj(V_SCORE)(sb) is None and obj(V_STOCK_TOP)(st) is None
    assert exact(V_PAPER)(pp) == "data.series 不在白名单里"                             # 对照：exact 会拒收，所以要去客户端代码里核实用的是哪一种
    assert "progress" in (arr(exact(SCORE_ROW))(sb["rows"], "data.rows") or "")
    assert exact(V_STOCK_TOP)(st) is None                                             # 个股详情没有加键：prices 原来就在，只是从空变成了有内容
    for rel in ("judge/paper_summary.json", "judge/scoreboard.json", "research/stock_600109_sh.json"):
        assert sorted(doc(world, rel)) == ["as_of", "data", "expected_as_of", "generated_at", "labels", "notes", "reason", "source", "status"]


CLIENT = Path("/mnt/d/qm_mobile/mobile/src/contract/validate.ts")


@pytest.mark.skipif(not CLIENT.is_file(), reason="这台机器上没有客户端代码")
def test_client_source_uses_obj_not_exact_for_the_three_host_files():
    ts = CLIENT.read_text(encoding="utf-8")
    for name in ("vPaperSummary", "vStockDoc", "vScoreboard"):
        assert re.search(rf"export const {name} = obj\(", ts), name
    assert re.search(r"const paperTier = obj\(", ts) and re.search(r"rows: arr\(\s*obj\(", ts)
    assert "prices: anyValue" in ts and "prices_note: nullable(str)" in ts
    holdings_part = ts.index("持仓比例版：键恰好是白名单")              # exact 的每一处使用都在持仓比例版那一段里（定义本身在文件前面）
    uses = [m.start() for m in re.finditer(r"\bexact\(", ts) if not ts[:m.start()].endswith("export function ")]
    assert uses and all(i > holdings_part for i in uses)


# ---------------------------------------------------------------------------- 体积
def test_size_of_the_added_blocks(world, monkeypatch, capsys):
    export(world)
    with_series = {k: len(v) for k, v in all_bytes(world.out_root / D).items()}
    monkeypatch.setattr(series, "attach", lambda ctx, raw: None)
    export(world, now=datetime(2026, 11, 6, 19, 0, tzinfo=UTC))
    without = {k: len(v) for k, v in all_bytes(world.out_root / D).items()}
    grew = {k: with_series[k] - without[k] for k in with_series if k in without and with_series[k] != without[k] and "manifest" not in k and k != "index.json"}
    assert sorted(grew) == ["judge/paper_summary.json", "judge/scoreboard.json", "research/stock_000001_sz.json", "research/stock_600000_sh.json",
                            "research/stock_600109_sh.json"]                      # 只有这五个文件变大，别的一个字节不变
    with capsys.disabled():
        print("\n[S1 体积] 增加的字节数：", json.dumps(grew, ensure_ascii=False), "合计", sum(grew.values()))
    assert grew["judge/paper_summary.json"] < 4096 and grew["judge/scoreboard.json"] < 2048
    assert all(grew[k] < 4096 for k in grew if "stock_" in k)


def test_size_at_the_cap_stays_bounded(tmp_path):
    paths = make_world(tmp_path)
    days = LONG[LONG.index(D) - 259:LONG.index(D) + 1]
    f = [1.0 + 0.3 * math.sin(i / 9.0) + 0.0001 * i for i in range(260)]
    write_ledger(paths, days, dict.fromkeys(BASE, f), {k: [("2026-01-05", "buy", 0.5)] for k in BASE})
    export(paths)
    s = paper(paths)["data"]["series"]
    assert s["n_points"] == 260 and s["sampled_every"] == 1
    assert len(core.dumps(s)) < 64 * 1024


# ---------------------------------------------------------------------------- 真实公开行情（只读 lake；要显式打开）
REAL_LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
real = pytest.mark.skipif(os.environ.get("QM_SERIES_REAL_LAKE") != "1" or not (REAL_LAKE / "daily.parquet").is_file(),
                          reason="真实 lake 的只读核对要显式打开：QM_SERIES_REAL_LAKE=1")


@real
def test_real_calendar_reproduces_the_preregistered_look_dates():
    """预登记 M1 第 8 节的表：ENS20 的 K = 4、8、12 最后一个标签到期 2027-03-04、2027-06-29、2027-10-29；第一段 2026-12-02 走完。"""
    cal = Calendar.load(REAL_LAKE)
    c = json.loads(build.M1_CONSTANTS.read_text(encoding="utf-8"))["objects"]
    p = series.progress(cal, "2026-11-13", c["ENS20"])
    assert [(m["k"], m["at"], m["due"]) for m in p["looks"]][:3] == [(4, 16, "2027-03-04"), (8, 32, "2027-06-29"), (12, 48, "2027-10-29")]
    assert p["looks"][3]["due"] is None and (p["elapsed"], p["matured"], p["total"], p["min_periods"]) == (5, 1, 64, 26)
    assert series.progress(cal, "2026-11-25", c["ENS20"])["matured"] == 3                 # 10-14、10-21 已到期，10-28 在 11-25 收盘到期
    assert [series.progress(cal, d, c["ENS20"])["matured"] for d in ("2026-12-01", "2026-12-02")] == [3, 4]
    q = series.progress(cal, "2026-11-13", c["ENS63"])
    assert (q["total"], q["matured"]) == (104, 0) and [m["at"] for m in q["looks"]] == [52, 104]
    assert [series.progress(cal, d, c["ENS63"])["matured"] for d in ("2027-01-11", "2027-01-12")] == [0, 1]        # 63 日标签 2027-01-12 到期


@real
def test_real_lake_sixty_day_series_for_public_tickers(capsys):
    cal = Calendar.load(REAL_LAKE)
    tickers = ["000001.SZ", "300750.SZ", "600519.SH", "688981.SH", "920992.BJ"]
    last = pd.read_parquet(REAL_LAKE / "index_daily.parquet", columns=["ts_code", "trade_date"])
    d = str(series._dates(last[last["ts_code"] == "000300.SH"]["trade_date"]).max().date())
    ctx = SimpleNamespace(paths=src.Paths(lake=REAL_LAKE), cal=cal, d=d, chain={"hash_ok": True, "rows": []})
    t0, rss0 = time.perf_counter(), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    frames = series.stock_frames(ctx, tickers)
    took, rss1 = time.perf_counter() - t0, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    window = cal.days[cal.index(d) - 59:cal.index(d) + 1]
    sizes = {}
    for t in tickers:
        p = series._checked(series.stock_prices(ctx, t, frames.get(t)), "prices")
        assert 2 <= p["n_points"] <= 60 and p["pct"][0] == 0.0 and set(p["dates"]) <= set(window) and p["dates"] == sorted(p["dates"])
        assert all(-60 <= x <= 400 for x in p["pct"]) and p["through"] <= d and p["marks"] == []
        sizes[t] = len(core.dumps(p))
    # 独立核对一只：用 pandas 自己的过滤读法，按同一口径重算
    px = pd.read_parquet(REAL_LAKE / "daily.parquet", columns=["ts_code", "trade_date", "close"], filters=[("ts_code", "==", "600519.SH")])
    af = pd.read_parquet(REAL_LAKE / "adj_factor.parquet", columns=["ts_code", "trade_date", "adj_factor"], filters=[("ts_code", "==", "600519.SH")])
    for x in (px, af):
        x["date"] = series._dates(x["trade_date"]).dt.strftime("%Y-%m-%d")
    m = px.merge(af, on="date").drop_duplicates("date", keep="last")
    m = m[m["date"].isin(window)].sort_values("date")
    adj = (m["close"] * m["adj_factor"]).tolist()
    got = series.stock_prices(ctx, "600519.SH", frames["600519.SH"])
    assert got["dates"] == m["date"].tolist() and got["pct"] == [round((x / adj[0] - 1) * 100, 2) + 0.0 for x in adj]
    idx = series.read_index(REAL_LAKE)
    assert all(pd.Timestamp(x) in idx.index for x in window[-13:])
    # 增补 A3：满仓指数的口径。10-29 开盘买入、扣 7.5 bp、到 11-13 收盘 = Judge 报告里的 full_hs300_ret −1.5261%；
    # 旧口径（10-28 收盘起算、不扣费）是 −1.65%。差别就是起点隔了一个隔夜，加上费用
    o, c0, c1 = float(idx.at[pd.Timestamp("2026-10-29"), "open"]), float(idx.at[pd.Timestamp("2026-10-28"), "close"]), float(
        idx.at[pd.Timestamp("2026-11-13"), "close"])
    new, old = (1 - 0.00075) * c1 / o - 1, c1 / c0 - 1
    assert round(new * 100, 4) == -1.5261 and round(old * 100, 2) == -1.65
    with capsys.disabled():
        print(f"\n[S1 真实 lake] 数据日 {d}；5 只票读行情 {took:.2f} 秒；峰值常驻内存 {rss0 / 1024:.0f} → {rss1 / 1024:.0f} MB；"
              f"每只票 prices 的字节数 {sizes}；600519.SH 点数 {got['n_points']}，区间 {min(got['pct'])} ~ {max(got['pct'])}%；"
              f"满仓指数：新口径 {new * 100:.4f}%，旧口径 {old * 100:.4f}%，隔夜 {(o / c0 - 1) * 100:.4f}%，费用 -0.0750%")


# ---------------------------------------------------------------------------- 增补 H（Judge 复核 1cf3244 的 P3-S、P3-T）
STATUS_CANARIES = ("/home/x", "FileNotFoundError", "98765432", "AKIA0123456789ABCDEF", "ValueError")


def test_status_json_fields_reach_ops_ledger_and_today_only_after_the_checks(world):
    """增补 H1（Judge P3-S）：ops/ledger.json 的 status_verify_ok、status_run_at、views_n，users/u01/today.json 的
    frozen_sections、total_sections 和空状态句，都只用查过的值；金丝雀一个都不进导出文件，每个字段的错误只记一次。"""
    p = world.data_root / "v2/decision_ledger/status.json"
    st = json.loads(p.read_text(encoding="utf-8"))
    st |= {"run_at": "/home/x FileNotFoundError", "n_ok": "98765432", "n_sections": True, "views": {"n": "ValueError /home/x"},
           "chain": dict(st.get("chain") or {}, verify_ok="AKIA0123456789ABCDEF")}
    p.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    res = export(world)
    led = doc(world, "ops/ledger.json")
    t = doc(world, "users/u01/today.json")["data"]
    assert led["data"]["status_verify_ok"] is None and led["data"]["status_run_at"] is None and led["data"]["views_n"] is None
    assert t["system"]["frozen_sections"] == 0 and t["system"]["total_sections"] is None
    assert not any(s.startswith("账本冻结 ") for s in t["empty_reasons"])
    for rel, raw in all_bytes(world.out_root).items():
        text = raw.decode("utf-8", "replace")
        for c in STATUS_CANARIES:
            assert c not in text, (rel, c)
    errs = [e for e in res["export_errors"] if e.startswith("账本状态 ")]
    assert sorted(errs) == sorted(["账本状态 run_at 格式不对", "账本状态 n_ok 格式不对", "账本状态 n_sections 格式不对",
                                   "账本状态 views.n 格式不对", "账本状态 chain.verify_ok 格式不对"])


def test_status_json_good_values_still_reach_ops_ledger_and_today(world):
    """增补 H1 的对照：合规的值原样到 ops/ledger.json 和 today.json。"""
    p = world.data_root / "v2/decision_ledger/status.json"
    st = json.loads(p.read_text(encoding="utf-8"))
    st |= {"run_at": "2026-11-06T23:53:01.000000+08:00", "views": {"n": 7}, "chain": dict(st.get("chain") or {}, verify_ok=True)}
    p.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    res = export(world)
    led = doc(world, "ops/ledger.json")["data"]
    t = doc(world, "users/u01/today.json")["data"]
    assert led["status_verify_ok"] is True and led["status_run_at"] == "2026-11-06T23:53:01.000000+08:00" and led["views_n"] == 7
    want = st["n_ok"] if st.get("decision_date") == D else 0
    assert t["system"]["frozen_sections"] == want and t["system"]["total_sections"] == st["n_sections"]
    assert not [e for e in res["export_errors"] if e.startswith("账本状态 ")]


def test_both_claude_root_names_are_kept_when_the_configured_one_differs(world):
    """增补 H2①（Judge P3-T，变异 G1f、G1g）：配置的 Claude 根名与缺省名不同时，两个都原样放过；第三个名字换成固定句子。"""
    import dataclasses
    ctx = build.make_ctx(world, Calendar(LONG), NOW, D)
    ctx.paths = dataclasses.replace(ctx.paths, claude_root=world.data_root.with_name("research_alt_claude"))
    default = src.research_root.claude_root(world.data_root).name
    assert build.known_claude_root_names(ctx) == {"research_alt_claude", default} and default != "research_alt_claude"
    for r in ("research_alt_claude", default):
        text = f"brain_memo（{r} 根） 的 as_of 是 {PREV}，不是 {D}"
        assert build.freeze_reason(ctx, "brain", text) == text, r
    assert ctx.export_errors == []
    assert build.freeze_reason(ctx, "brain", f"brain_memo（other_claude 根） 的 as_of 是 {PREV}，不是 {D}") == build.FREEZE_OTHER


def test_td_elements_must_be_int_not_bool():
    """增补 H2②（Judge P3-T，变异 T9）：只违反“元素必须是 int”的 td 也被拒收（True 等于 1，严格递增本身是满足的）。"""
    with pytest.raises(series.Unavailable, match="数值检查"):
        series.check_block("series", _block_of(5) | {"td": [0, True, 2, 3, 4]})
    with pytest.raises(series.Unavailable, match="数值检查"):
        series.check_block("prices", _prices_of(3) | {"td": [0, True, 2]})
    assert series.check_block("series", _block_of(5) | {"td": [0, 1, 2, 3, 4]})
