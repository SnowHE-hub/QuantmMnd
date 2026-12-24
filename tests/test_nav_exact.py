"""T-066：涨跌停判断修正后的净值引擎（合成数据）。

重点：冻结版漏判的触板日修正版要拦下；没有触板时与冻结版逐笔相同；冻结文件与契约登记的校验值一致。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantmind.execution import nav_exact as ne
from quantmind.execution.nav_engine import (
    R_LIMIT_DOWN,
    R_LIMIT_UP,
    R_ONE_LINE,
    R_SUSPENDED,
    ExecutableNavEngine,
    NavConfig,
    PriceStore,
)
from quantmind.execution.nav_gate import evaluate_gate
from quantmind.execution.nav_stratified import StratifiedNavEngine
from quantmind.execution.nav_turnover import TurnoverControlledNavEngine
from quantmind.line_a.sim_account import limit_price

REPO = Path(__file__).resolve().parents[1]
DATES = pd.bdate_range("2024-01-01", periods=80)
D = pd.Timestamp("2024-06-03")
CFG = NavConfig(horizon_td=10, rebalance_step=1, top_n=4, universe_size=12)


# ---------------------------------------------------------------- 单根 K 线
def one_day(rows: list[tuple[str, float, float, float]], d: pd.Timestamp = D) -> tuple[PriceStore, ne.ExactLimitPriceStore]:
    """rows: (代码, 昨收, 最高, 最低)。返回（冻结版, 修正版）价格仓库。"""
    p = pd.DataFrame([(c, d, lo, hi, lo, hi, pre, 1.0, 1e5) for c, pre, hi, lo in rows],
                     columns=["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "adj_factor", "amount"])
    base = PriceStore(p, d, d)
    return base, ne.ExactLimitPriceStore(base)


@pytest.mark.parametrize(("pre", "hi", "lo"), [(5.53, 6.08, 5.50), (3.99, 4.39, 3.90), (2.58, 2.84, 2.50), (10.25, 11.28, 10.00)])
def test_limit_up_missed_by_float32_is_caught(pre, hi, lo):
    old, new = one_day([("600000.SH", pre, hi, lo)])
    assert old.buy_blocked(D, "600000.SH") is None                       # 冻结版：最高价恰为涨停价，却判为可买
    assert new.buy_blocked(D, "600000.SH") == R_LIMIT_UP


@pytest.mark.parametrize(("pre", "lo"), [(5.55, 5.00), (10.25, 9.23), (7.70, 6.93)])
def test_limit_down_at_the_exact_price_is_caught(pre, lo):
    _, new = one_day([("600000.SH", pre, pre, lo), ("600001.SH", pre, pre, round(lo + 0.01, 2))])
    assert new.sell_blocked(D, "600000.SH") == R_LIMIT_DOWN and new.sell_blocked(D, "600001.SH") is None


def test_one_cent_inside_the_limit_is_tradable_and_other_rules_stay():
    _, new = one_day([("600000.SH", 5.53, 6.07, 4.99), ("600001.SH", 5.00, 5.25, 5.25), ("600002.SH", 5.00, 4.75, 4.75), ("600003.SH", np.nan, 5.1, 5.0)])
    assert new.buy_blocked(D, "600000.SH") is None and new.sell_blocked(D, "600000.SH") is None
    assert new.buy_blocked(D, "600001.SH") == R_ONE_LINE                  # ST ±5% 没有标记，靠一字板兜底
    assert new.sell_blocked(D, "600002.SH") == R_ONE_LINE
    assert new.buy_blocked(D, "600003.SH") is None and new.sell_blocked(D, "600003.SH") is None      # 没有昨收：与冻结版一样不拦
    assert new.buy_blocked(D, "600999.SH") == R_SUSPENDED


@pytest.mark.parametrize(("code", "day", "pct"), [("600000.SH", "2024-06-03", 0.10), ("688001.SH", "2024-06-03", 0.20), ("689009.SH", "2024-06-03", 0.20),
                                                  ("300001.SZ", "2024-06-03", 0.20), ("300001.SZ", "2020-08-21", 0.10), ("920002.BJ", "2024-06-03", 0.30),
                                                  ("430047.BJ", "2024-06-03", 0.30)])
def test_board_limits(code, day, pct):
    d, up = pd.Timestamp(day), round(10 * (1 + pct), 2)
    _, new = one_day([(code, 10.0, up, 9.9)], d)
    assert new.buy_blocked(d, code) == R_LIMIT_UP
    _, new = one_day([(code, 10.0, round(up - 0.01, 2), 9.9)], d)
    assert new.buy_blocked(d, code) is None


def test_every_price_up_to_3000_yuan():
    c = np.arange(1, 300_001)
    back = np.array([round(float(v) * 100) for v in (c / 100).astype("float32")])
    np.testing.assert_array_equal(back, c)                                # float32 存过的价格还原成分，一分不差
    for pct in (0.05, 0.10, 0.20, 0.30):
        for x in range(50, 300_001, 37):
            want = tuple(round(limit_price(x / 100, pct, up) * 100) for up in (False, True))
            assert ne.limit_cents(x, pct) == want


# ---------------------------------------------------------------- 整个引擎
def panel(vol: float, seed: int = 0, n: int = 14) -> pd.DataFrame:
    rng, rows = np.random.default_rng(seed), []
    for i in range(n):
        c = 5.0 + i
        for k, d in enumerate(DATES):
            pre, x = c, rng.normal(0, vol)
            c = round(pre * (1 + x), 2) if abs(x) < 0.098 else limit_price(pre, 0.10, x > 0)          # 超出幅度的封在涨跌停价上
            o = round(pre * (1 + float(np.clip(rng.normal(0, vol / 3), -0.05, 0.05))), 2)
            if not (i == 3 and 30 <= k < 34):                             # 一只停牌四天
                rows.append((f"{600000 + i}.SH", d, o, max(o, c), min(o, c), c, pre, 1.0, 1e5 + i))
    return pd.DataFrame(rows, columns=["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "adj_factor", "amount"])


def preds(p: pd.DataFrame, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return pd.DataFrame([(t, c, rng.random()) for t in DATES[20::10] for c in sorted(p["ts_code"].unique())], columns=["as_of", "ticker", "score"])


def same(a: dict, b: dict) -> None:
    for k in ("nav_daily", "trades", "rejected_trades", "holdings_daily"):
        pd.testing.assert_frame_equal(a[k], b[k])


@pytest.mark.parametrize("seed", range(3))
def test_identical_to_the_frozen_engine_when_no_price_is_near_a_limit(seed):
    p = panel(0.01, seed)
    s = preds(p, seed)
    expo = pd.DataFrame({"x": np.random.default_rng(seed).random(len(s))}, index=pd.MultiIndex.from_frame(s[["as_of", "ticker"]]))
    old, new = ExecutableNavEngine(s, p, CFG).run(), ne.ExactNavEngine(s, p, CFG).run()
    same(old, new)
    assert new["summary"].pop("limit_check") == "exact" and json.dumps(old["summary"], default=str) == json.dumps(new["summary"], default=str)
    same(StratifiedNavEngine(s, p, CFG, exposures=expo, dims=("x",)).run(), ne.ExactStratifiedNavEngine(s, p, CFG, exposures=expo, dims=("x",)).run())
    same(TurnoverControlledNavEngine(s, p, CFG, exit_rank=6, drift_band=0.2).run(), ne.ExactTurnoverNavEngine(s, p, CFG, exit_rank=6, drift_band=0.2).run())


def test_no_fill_ever_happens_on_a_limit_touch_day():
    """高波动行情：逐笔核对成交日，修正版没有一笔买在触及涨停日、卖在触及跌停日；冻结版有。"""
    p = panel(0.06, 7)
    s = preds(p)
    bar = p.set_index(["trade_date", "ts_code"])

    def bad_fills(r: dict) -> int:
        n = 0
        for t in r["trades"].itertuples():
            b = bar.loc[(pd.Timestamp(t.fill_date), t.ticker)]
            up, dn = limit_price(b["pre_close"], 0.10, True), limit_price(b["pre_close"], 0.10, False)
            n += (t.side == "buy" and b["high"] >= up - 1e-6) or (t.side == "sell" and b["low"] <= dn + 1e-6)
        return n

    assert bad_fills(ne.ExactNavEngine(s, p, CFG).run()) == 0
    assert bad_fills(ExecutableNavEngine(s, p, CFG).run()) > 0


def test_blocked_buy_is_filled_the_next_day():
    t = DATES[20]
    p = panel(0.002)
    k = (p["ts_code"] == "600005.SH") & (p["trade_date"] == DATES[21])
    pre = float(p.loc[k, "pre_close"].iloc[0])
    p.loc[k, "high"] = limit_price(pre, 0.10, True)                       # 成交日盘中触及涨停
    s = pd.DataFrame({"as_of": t, "ticker": sorted(p["ts_code"].unique()), "score": 0.0})
    s.loc[s["ticker"] == "600005.SH", "score"] = 1.0
    r = ne.ExactNavEngine(s, p, NavConfig(horizon_td=10, rebalance_step=1, top_n=1, universe_size=12)).run()
    assert r["trades"]["fill_date"].tolist() == [str(DATES[22].date())]
    assert r["rejected_trades"]["reason_code"].tolist() == [R_LIMIT_UP]


# ---------------------------------------------------------------- 冻结文件
@pytest.mark.parametrize("path", ["quantmind/execution/nav_engine.py", "quantmind/backtest/wf_costs.py"])
def test_frozen_sources_still_match_the_reference_contract(path):
    """参考契约写明：源文件哈希变化时契约失效，需要重新导出并评审。要改行为请继承（如 nav_exact），不要改原文件。"""
    contract = json.loads((REPO / "configs/line_a_v2/reference_strategies.json").read_text(encoding="utf-8"))
    assert hashlib.sha256((REPO / path).read_bytes()).hexdigest() == contract["source_sha256"][path]


# ---------------------------------------------------------------- 评估入口与重跑工具
def test_gate_script_uses_the_corrected_engine_and_keeps_results_apart(tmp_path, monkeypatch):
    import scripts.run_executable_nav as rx
    p = panel(0.06, 7)
    amihud = pd.DataFrame({"amihud_illiquidity": 1.0}, index=pd.MultiIndex.from_frame(preds(p)[["as_of", "ticker"]]))
    monkeypatch.setattr(rx, "load_inputs", lambda spec: (preds(p), p, amihud))
    monkeypatch.setattr(rx, "evaluate_gate", lambda *a: {**evaluate_gate(*a), "gate_pass": True})      # 假装过闸门，看会不会写注册表
    calls = []
    monkeypatch.setattr(rx, "apply_gate_to_registry", lambda *a, dry_run: calls.append(dry_run) or {"registry_updated": not dry_run})

    def run(*extra):
        monkeypatch.setattr("sys.argv", ["x", "--model", "12d", "--top-n", "4", "--universe-size", "12", "--out-root", str(tmp_path), *extra])
        rx.main()

    run()
    run("--engine", "frozen")
    mid = rx.MODELS["12d"]["model_id"]
    new, old = (json.loads((tmp_path / d / "summary.json").read_text()) for d in (f"{mid}__exact_limits", mid))
    assert new["limit_check"] == "exact" and new["inputs"]["engine"] == "exact"
    assert "limit_check" not in old and old["inputs"]["engine"] == "frozen"
    assert new["nav"]["ann_return_net"] != old["nav"]["ann_return_net"]
    assert calls == [False, True]                                         # 冻结版即使过闸门也不更新注册表
    texts = [(tmp_path / d / "gate_report.md").read_text(encoding="utf-8") for d in (f"{mid}__exact_limits", mid)]
    assert "按分精确" in texts[0] and "净值偏高" in texts[1]


def test_line_a_oos_defaults_to_the_corrected_engine(tmp_path, monkeypatch):
    import scripts.run_line_a_oos as oos
    p = panel(0.06, 7)
    s = preds(p)
    p.to_parquet(tmp_path / "px.parquet")
    pd.DataFrame({"amihud_illiquidity": 1.0}, index=pd.MultiIndex.from_frame(s[["as_of", "ticker"]])).to_parquet(tmp_path / "panel.parquet")
    monkeypatch.setattr(oos, "V6_PRICES_REL", "px.parquet")
    monkeypatch.setattr(oos, "V6_PANEL_REL", "panel.parquet")
    assert oos.executable_nav(s, 4, 12, tmp_path)["summary"]["limit_check"] == "exact"
    assert "limit_check" not in oos.executable_nav(s, 4, 12, tmp_path, "frozen")["summary"]


def test_rerun_tool_swaps_the_engine_without_touching_the_script(tmp_path):
    script = tmp_path / "old_eval.py"
    script.write_text("import json, sys\n"
                      "import helper\n"
                      "import quantmind.execution.nav_engine as m\n"
                      "from quantmind.execution.nav_engine import ExecutableNavEngine\n"
                      "from quantmind.execution.nav_stratified import StratifiedNavEngine\n"
                      "from quantmind.execution.nav_turnover import TurnoverControlledNavEngine\n"
                      "if __name__ == '__main__':\n"
                      "    names = [c.__name__ for c in (ExecutableNavEngine, m.ExecutableNavEngine, StratifiedNavEngine, TurnoverControlledNavEngine)]\n"
                      "    open(sys.argv[1], 'w').write(json.dumps([helper.X, names, sys.argv[2:]]))\n", encoding="utf-8")
    (tmp_path / "helper.py").write_text("X = 1\n")
    tool, out = REPO / "docs/work/evidence/T-066/rerun_with_exact.py", tmp_path / "o.json"
    env = {"PYTHONPATH": str(REPO), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run([sys.executable, str(tool), str(script), str(out), "20d", "--x"], check=True, env=env, cwd=REPO, capture_output=True)
    assert json.loads(out.read_text()) == [1, ["ExactNavEngine", "ExactNavEngine", "ExactStratifiedNavEngine", "ExactTurnoverNavEngine"], ["20d", "--x"]]
    assert ExecutableNavEngine.__name__ == "ExecutableNavEngine"          # 只在那个进程里替换
