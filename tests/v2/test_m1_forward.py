"""M1 ENS 前瞻判定：规则、到期闸门、评估、对照账户、健康检查（全部离线，合成数据）."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantmind.v2.forward import ens_eval as E
from quantmind.v2.forward import paper_control as P
from quantmind.v2.forward import verdict as V

REPO = Path(__file__).resolve().parents[2]
PREREG = REPO / "docs/v2/prereg/M1_ens_forward_verdict.md"


# ------------------------------------------------------------------ 冻结常数
def test_constants_hash_matches_prereg():
    h = hashlib.sha256(V.CONSTANTS.read_bytes()).hexdigest()
    assert h in PREREG.read_text(encoding="utf-8")


def test_constants_shape():
    con = V.load_constants()
    assert con["alpha_one_sided"] == 0.0125 and set(con["objects"]) == {"ENS20", "ENS63"}
    for c in con["objects"].values():
        zs = [c["z_look"][str(k)] for k in c["looks"]]
        assert zs == sorted(zs, reverse=True), "边界随看点收紧"
        assert c["first_as_of"] == "2026-10-14" and c["z_downgrade"] == 1.645


C = {"sigma_segment": 0.18, "sigma_segment_d": 0.16, "z_look": {"4": 4.59, "16": 2.29}, "theta_BE": 0.114, "z_downgrade": 1.645,
     "nav_mean_segment": 0.006, "nav_sd_segment": 0.047, "segment_weeks": 4, "d_min_weeks": 26}


def test_prereg_states_informed_scope_and_paper_mapping():
    t = PREREG.read_text(encoding="utf-8")
    assert "作者的知情范围" in t and "不是完全盲写" in t and "必然是“证据不足”" in t
    assert "7.1 M1 档位到三档纸面动作的映射" in t and "`main_only`" in t and "它不进入判定" in t


def test_no_verdict_possible_by_2026_11_25():
    """真实常数和交易日规则：11-25 收盘前第一段走不完，第一个看点更远。"""
    c = V.load_constants()["objects"]["ENS20"]
    assert c["looks"][0] == 4 and c["segment_weeks"] == 4 and c["min_valid_weeks"] == 3
    assert c["z_look"]["4"] > 4.5 and 0.40 < c["z_look"]["4"] * c["sigma_segment"] / 2 < 0.42
    g = E.forward_grid(CAL, c["first_as_of"])
    assert E.due(g[c["segment_weeks"] - 1], c["h_td"], CAL) > pd.Timestamp("2026-11-25")
    assert V.classify_look(0.30, 0.1, 4, c) == "证据不足"          # 第一个看点上，很好的 IC 也判不了“继续”


# ------------------------------------------------------------------ 判定
@pytest.mark.parametrize("m,k,want", [(0.30, 16, "继续"), (-0.20, 16, "下线"), (0.0, 16, "降级"), (0.09, 16, "证据不足"),
                                      (0.15, 4, "证据不足"), (-0.05, 4, "降级"), (-0.50, 4, "下线")])
def test_classify_each_tier(m, k, want):
    assert V.classify_look(m, 0.1, k, C) == want


def test_continue_needs_break_even_not_only_positive():
    c = {**C, "theta_BE": 0.30}
    assert V.classify_look(0.25, 0.1, 16, c) != "继续"          # 下界 > 0，但点估计低于盈亏平衡


def test_sample_sd_cannot_shrink_below_research_sigma():
    assert V.standard_error(0.01, 4, 0.18) == pytest.approx(0.09)
    assert V.standard_error(0.40, 4, 0.18) == pytest.approx(0.20)
    assert V.standard_error(float("nan"), 4, 0.18) == pytest.approx(0.09)


def test_veto_only_lowers():
    line = V.veto_line(4, C)
    assert line == pytest.approx(4 * 0.006 - 1.96 * 0.047 * 2)
    assert V.apply_veto("继续", line - 0.01, 4, C) == ("降级", True)
    assert V.apply_veto("证据不足", line - 0.01, 4, C) == ("降级", True)
    assert V.apply_veto("下线", line - 0.01, 4, C) == ("下线", True)
    assert V.apply_veto("继续", line + 0.01, 4, C) == ("继续", False)
    assert V.apply_veto("证据不足", 9.0, 4, C) == ("证据不足", False)     # 净超额再高也不能把档位抬上去
    assert V.apply_veto("继续", None, 0, C) == ("继续", False)


def test_d_t_serial_gate_and_min_periods():
    assert "期数不足" in V.d_t_conclusion(0.5, 0.1, 4, C, ic_tier="继续")
    assert "只描述" in V.d_t_conclusion(0.5, 0.1, 16, C, ic_tier="证据不足")
    assert V.d_t_conclusion(0.5, 0.1, 16, C, ic_tier="继续") == "前瞻检测到相对 Ridge 的增益"
    assert V.d_t_conclusion(0.05, 0.1, 16, C, ic_tier="继续") == "前瞻未检测到相对 Ridge 的增益"


# ------------------------------------------------------------------ 网格与到期
CAL = pd.DatetimeIndex(pd.bdate_range("2026-09-01", "2028-12-29"))


def test_grid_same_phase_as_f8_books():
    from quantmind.line_a.f8_books import forward_grid
    frozen = [pd.Timestamp("2026-09-15")]
    want = forward_grid(CAL, frozen)
    assert E.forward_grid(CAL, str(want[0].date()))[:8] == want[:8]


def test_due_and_schedule():
    assert E.due(pd.Timestamp("2026-10-14"), 20, CAL) == CAL[CAL.get_loc("2026-10-14") + 20]
    assert E.due(CAL[-3], 20, CAL) is None
    c = {"first_as_of": "2026-10-14", "segment_weeks": 4, "h_td": 20, "looks": [1, 2]}
    g = E.forward_grid(CAL, "2026-10-14")
    assert E.schedule(c, CAL) == {1: E.due(g[3], 20, CAL), 2: E.due(g[7], 20, CAL)}


# ------------------------------------------------------------------ 段
def _w(d, ic=None):
    return {"as_of": pd.Timestamp(d), "stats": None if ic is None else
            {"ic_ens": ic, "ic_ridge": 0.0, "d": ic, "top10_minus_pool": 0.0, "bottom10_minus_pool": 0.0, "n": 100}}


def test_incomplete_segment_not_emitted_and_void_not_counted():
    ds = pd.date_range("2026-10-14", periods=9, freq="7D")
    ws = [_w(d, 0.1) for d in ds]
    assert len(E.build_segments(ws[:3], 4, 3)) == 0                  # 没走完一段不出现
    ws[0], ws[1] = _w(ds[0]), _w(ds[1])
    segs = E.build_segments(ws, 4, 3)
    assert [s["void"] for s in segs] == [True, False]
    assert "ic_ens" not in segs[0] and segs[1]["ic_ens"] == pytest.approx(0.1)


def test_week_stats_uses_pool_and_min_names():
    n = 60
    t = [f"{i:06d}.SZ" for i in range(n)]
    day = pd.DataFrame({"e": np.arange(n, dtype=float), "r": np.arange(n, dtype=float)[::-1], "top1500": [True] * 40 + [False] * 20}, index=t)
    y = pd.Series(np.arange(n, dtype=float), index=t)
    s = E.week_stats(day, y)
    assert s["n"] == 40 and s["ic_ens"] == pytest.approx(1.0) and s["ic_ridge"] == pytest.approx(-1.0) and s["d"] == pytest.approx(2.0)
    assert E.week_stats(day.assign(top1500=[True] * 20 + [False] * 40), y) is None


# ------------------------------------------------------------------ 端到端（合成根目录）
def _root(tmp: Path, end: str) -> Path:
    """合成数据：全部日期都有信号和行情，价格面板文件名决定 panel_end。"""
    rng = np.random.default_rng(1)
    (tmp / "data/lake").mkdir(parents=True)
    (tmp / "data/raw").mkdir(parents=True)
    pd.DataFrame({"cal_date": [d.strftime("%Y%m%d") for d in CAL]}).to_parquet(tmp / "data/lake/trade_cal_sse_future.parquet")
    tickers = [f"{i:06d}.SZ" for i in range(50)]
    days = CAL[CAL <= pd.Timestamp(end)]
    px = pd.DataFrame(np.cumprod(1 + rng.normal(0, 0.02, (len(days), 50)), axis=0), index=days, columns=tickers).rename_axis("trade_date")
    long = px.reset_index().melt("trade_date", var_name="ts_code", value_name="adj_close")
    long.to_parquet(tmp / f"data/raw/alpha_prices_panel_v6_{pd.Timestamp(end):%Y%m%d}.parquet")
    pd.DataFrame({"ts_code": tickers, "list_status": "L", "delist_date": None}).astype({"delist_date": "object"}).to_parquet(
        tmp / "data/lake/stock_basic_full_merged_20261009.parquet")
    for d in days[days >= pd.Timestamp("2026-10-14")]:
        r = tmp / "data/line_a_v2/runs" / str(d.date())
        r.mkdir(parents=True)
        s = pd.Series(rng.normal(size=50), index=tickers)
        out = {}
        for key, col in (("ens_20d", "ENS"), ("ens_63d", "ENS"), ("ridge_20d", "score"), ("ridge_63d", "score")):
            out[key] = str(r / f"{key}.parquet")
            pd.DataFrame({"ticker": tickers, col: s.to_numpy()}).to_parquet(out[key])
        out["f2"] = str(r / "f2.parquet")
        pd.DataFrame({"top1500": [True] * 50}, index=tickers).to_parquet(out["f2"])
        (r / "day_x.json").write_text(json.dumps({"outputs": out}), encoding="utf-8")
    for b in ("ens_native_20d__all_boards", "ens_native_63d__all_boards"):
        d = tmp / "data/line_a_v2/ledger" / f"shadow_{b}"
        d.mkdir(parents=True)
        dd = days[days >= pd.Timestamp("2026-10-14")]
        nav = pd.DataFrame({"date": dd, "nav": np.linspace(1, 1.1, len(dd)), "bench_pool_ew": np.linspace(0, 0.05, len(dd)),
                            "bench_hs300": np.linspace(0, 0.02, len(dd))})
        nav.to_parquet(d / "daily.parquet")
        step = 20 if "20d" in b else 65
        reb = [str(x.date()) for x in dd[::step]]
        (d / "meta.json").write_text(json.dumps({"as_of": str(dd[-1].date()), "rebalance_dates": reb}), encoding="utf-8")
    return tmp


def test_nothing_due_reads_no_prices(tmp_path, monkeypatch):
    root = _root(tmp_path, "2026-11-06")
    monkeypatch.setattr(E, "forward_labels", lambda *a, **k: pytest.fail("未到期不应读价格"))
    r = E.evaluate(root, "ENS20")
    assert r["K"] == 0 and r["n_weeks_matured"] == 0 and r["verdicts"] == []
    txt = "\n".join(E.status_lines(r))
    assert "0 段到期" in txt and "未到看点" in txt and "RankIC 段均值" not in txt


def test_forward_labels_refuses_immature(tmp_path):
    root = _root(tmp_path, "2026-11-06")
    with pytest.raises(ValueError, match="未到期"):
        E.forward_labels(root, [pd.Timestamp("2026-10-14")], 20, CAL)


def test_partial_segment_not_shown_then_full_segment_shown(tmp_path):
    g = E.forward_grid(CAL, "2026-10-14")
    d3 = E.due(g[2], 20, CAL)                                         # 前 3 个周频点到期，一段还没走完
    r = E.evaluate(_root(tmp_path / "a", str(d3.date())), "ENS20")
    assert r["n_weeks_matured"] == 3 and r["K"] == 0 and "RankIC 段均值" not in "\n".join(E.status_lines(r))
    d4 = E.due(g[3], 20, CAL)
    r = E.evaluate(_root(tmp_path / "b", str(d4.date())), "ENS20")
    assert r["K"] == 1 and "1 段" in "\n".join(E.status_lines(r))
    assert r["verdicts"] == []                                        # K = 1 不是看点
    assert r["nav"]["K_nav"] >= 1 and r["nav"]["cum_ret_hs300"] is not None


def test_verdict_only_at_look_and_uses_first_k_segments(tmp_path):
    g = E.forward_grid(CAL, "2026-10-14")
    d = E.due(g[4 * 5 - 1], 20, CAL)                                  # 5 段到期：过了 K = 4 的看点
    r = E.evaluate(_root(tmp_path, str(d.date())), "ENS20")
    assert r["K"] == 5 and [v["K"] for v in r["verdicts"]] == [4]
    v = r["verdicts"][0]
    assert v["ic_mean"] == pytest.approx(np.mean([s["ic_ens"] for s in r["segments"][:4]]))
    assert v["tier"] in V.TIERS and "期数不足" in v["d_conclusion"]


def test_evaluate_is_read_only(tmp_path):
    root = _root(tmp_path, "2026-12-31")
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}
    E.evaluate(root, "ENS20")
    assert {p: p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()} == before


def test_history_script_stays_in_research_period():
    src = (REPO / "scripts/v2/ens_forward_history.py").read_text(encoding="utf-8")
    assert "line_a_v2/runs" not in src.split('"""', 2)[2] and "alpha_prices_panel_v6_20261009" in src
    assert 'assert max(test) <= FREEZE' in src and "assert adj.index.max() <= FREEZE" in src


# ------------------------------------------------------------------ 对照账户
CFG = {"commission_rate": 0.00025, "min_commission": 5.0}
IDX = pd.DataFrame({"open": [100.0, 100.0, 110.0], "close": [100.0, 105.0, 110.0]},
                   index=pd.to_datetime(["2026-10-28", "2026-10-29", "2026-10-30"]))


def test_replay_mirrors_flow_at_open():
    fl = pd.Series({pd.Timestamp("2026-10-29"): 50_000.0})
    r = P.replay(IDX.index, 100_000, fl, IDX, CFG)
    fee = max(12.5, 5.0) + 25.0
    assert r["fees_cum"].iloc[-1] == pytest.approx(fee)
    assert r["market_value"].iloc[1] == pytest.approx(52_500)
    assert r["equity"].iloc[0] == 100_000 and r["equity"].iloc[-1] == pytest.approx(100_000 - 50_000 - fee + 55_000)


def test_replay_sell_capped_and_no_overdraft():
    fl = pd.Series({pd.Timestamp("2026-10-29"): 10_000.0, pd.Timestamp("2026-10-30"): -99_999.0})
    r = P.replay(IDX.index, 100_000, fl, IDX, CFG)
    assert r["market_value"].iloc[-1] == pytest.approx(0, abs=1e-6)
    fl = pd.Series({pd.Timestamp("2026-10-29"): 200_000.0})
    r = P.replay(IDX.index, 100_000, fl, IDX, CFG)
    assert r["cash"].min() >= -1e-6


def test_replay_missing_index_raises():
    with pytest.raises(ValueError, match="没有指数行情"):
        P.replay(IDX.index, 1e5, pd.Series(dtype=float), IDX.iloc[:2], CFG)


def test_net_flows_sign():
    t = pd.DataFrame({"date": ["2026-10-29", "2026-10-29", "2026-10-30"], "side": ["buy", "sell", "sell"], "gross": [100.0, 30.0, 20.0]})
    f = P.net_flows(t)
    assert f.iloc[0] == 70.0 and f.iloc[1] == -20.0


def _rep():
    return {"as_of": "2026-11-05", "slippage_bp": 5.0, "tiers": {"aum_1e5": {
        "account_ret": -0.02, "control_ret": 0.0, "account_minus_control": -0.02, "full_hs300_ret": 0.01, "cash_ret": 0.0, "pool_ew_ret": 0.01,
        "account_max_dd": -0.08, "control_max_dd": -0.02, "avg_exposure": 0.5, "start": "2026-10-28", "end": "2026-11-05", "first_trade": "2026-10-29"}}}


def test_sidecar_never_overwrites(tmp_path):
    rep = _rep()
    assert len(P.write_sidecar(rep, tmp_path)) == 2
    assert P.write_sidecar(rep, tmp_path) == []                       # 相同内容跳过
    rep["tiers"]["aum_1e5"]["control_ret"] = 0.5
    new = P.write_sidecar(rep, tmp_path)
    assert sorted(p.name for p in new) == ["paper_control-1.json", "paper_control-1.md"]


def test_paper_control_does_not_touch_frozen_code():
    src = (REPO / "quantmind/v2/forward/paper_control.py").read_text(encoding="utf-8")
    body = src.split('"""', 2)[2]
    assert not re.search(r"import .*sim_account|nav_engine|\.to_parquet", body)
    assert 'configs/line_a_v2/formal.yaml' in body and "write_text" not in src.split("def write_sidecar")[0]


# ------------------------------------------------------------------ 健康检查
def test_health_has_forward_section_and_syntax():
    p = REPO / "scripts/v2/v2_health.sh"
    assert subprocess.run(["bash", "-n", str(p)]).returncode == 0
    src = p.read_text(encoding="utf-8")
    a, b = src.index("# --- ens_forward begin"), src.index("# --- ens_forward end")
    sec = src[a:b]
    assert "ens_forward_status.py" in sec and "timeout" in sec and "到期才显示" in sec


def test_health_section_survives_missing_repo(tmp_path):
    src = (REPO / "scripts/v2/v2_health.sh").read_text(encoding="utf-8")
    a, b = src.index("# --- ens_forward begin"), src.index("# --- ens_forward end")
    p = tmp_path / "s.sh"
    p.write_text("set -u\nQM_FORWARD_REPO=" + str(tmp_path) + "\n" + src[a:b], encoding="utf-8")
    r = subprocess.run(["bash", str(p)], capture_output=True, text=True)
    assert r.returncode == 0 and "未部署" in r.stdout


def test_daily_v2_paper_control_is_soft_and_skipped_in_tests():
    src = (REPO / "scripts/v2/daily_v2.sh").read_text(encoding="utf-8")
    i = src.index("paper_control.py")
    block = src[i - 300:i + 200]
    assert "QM_V2_OUT" in block and "|| say" in block and "FINAL=" not in block


# ------------------------------------------------------------------ Judge M1 的 D1：堵住存活的变异（M13、M17、M21、M26）
def test_void_boundary_min_valid_is_inclusive():
    """M13：有效周数正好等于门槛时这一段不作废。"""
    ds = pd.date_range("2026-10-14", periods=4, freq="7D")
    ws = [_w(d, 0.1) for d in ds]
    ws[0] = _w(ds[0])
    assert E.build_segments(ws, 4, 3)[0]["void"] is False


def test_veto_at_look_uses_segments_ended_by_read_date(tmp_path):
    """M17：看点的否决只用读取日之前走完的段，之后到期的段不回头改写。"""
    g = E.forward_grid(CAL, "2026-10-14")
    d = E.due(g[4 * 8 - 1], 20, CAL)                                  # 过了 K = 4，还没到 K = 12
    r = E.evaluate(_root(tmp_path, str(d.date())), "ENS20")
    v = r["verdicts"][0]
    assert v["K"] == 4
    read_at = E.due(g[15], 20, CAL)
    want = [x for x in r["nav"]["segments"] if pd.Timestamp(x["end"]) <= read_at]
    assert v["K_nav"] == len(want) < r["nav"]["K_nav"]


def test_unfinished_nav_segment_not_counted(tmp_path):
    """M21：还没走到下一个调仓日的净超额段不计入。"""
    root = _root(tmp_path, "2026-11-20")
    nav = E.nav_segments(root, "ens_native_20d__all_boards")
    assert len(nav["rebalance_dates"]) == 2 and len(nav["segments"]) == 1


def test_daily_soft_block_skipped_when_qm_v2_out_set(tmp_path):
    """M26：真的运行这段脚本，QM_V2_OUT 设置时不跑，没设置时跑；只查文本的话注释里有这个词就过了。"""
    src = (REPO / "scripts/v2/daily_v2.sh").read_text(encoding="utf-8")
    a, b = src.index("# 旁路（M1）"), src.index('say "finished rc=$FINAL"')
    mark, pybin, p = tmp_path / "ran", tmp_path / "py.sh", tmp_path / "s.sh"
    pybin.write_text(f"#!/bin/bash\ntouch {mark}\n", encoding="utf-8")
    pybin.chmod(0o755)
    p.write_text('set -u\nsay() { echo "$*"; }\nDRY=0\nREPO=/x\nPY=' + str(pybin) + "\nFINAL=0\n" + src[a:b] + "exit $FINAL\n", encoding="utf-8")
    assert subprocess.run(["bash", str(p)], env={"PATH": "/usr/bin:/bin", "QM_V2_OUT": "/tmp/x"}).returncode == 0
    assert not mark.exists()
    assert subprocess.run(["bash", str(p)], env={"PATH": "/usr/bin:/bin"}).returncode == 0
    assert mark.exists()


# ------------------------------------------------------------------ 增补说明与材料
ADDENDUM = REPO / "docs/v2/prereg/M1_addendum_20261107.md"
MATERIALS = REPO / "docs/v2/M1_decision_materials_1125.md"


def test_addendum_records_decision_source_and_does_not_change_rule():
    t = ADDENDUM.read_text(encoding="utf-8")
    assert "待用户事后确认" in t and "T-034 §D 的偏离" in t and "31.6%" in t and "2026-11-07" in t
    assert hashlib.sha256(V.CONSTANTS.read_bytes()).hexdigest() in t
    assert "books_summary" in t and "15 本" in t and "7.1 年" in t and "50 年" in t and "14,858" in t and "E1" in t


def test_stop_counts_in_materials_match_phase_results():
    r = json.loads((REPO / "docs/v2/prereg/M1_stop_study_phases.json").read_text(encoding="utf-8"))["summary"]
    t = MATERIALS.read_text(encoding="utf-8")
    assert r["n_cells"] == 72 and f"{r['n_triggered']} 个触发过" in t and f"**{r['n_triggered_worse']} 个年化更低，{r['n_triggered_better']} 个更高**" in t
    assert all(x.startswith("1|") for x in r["better_list"])


def test_materials_judge_a1_to_a4():
    t = MATERIALS.read_text(encoding="utf-8")
    assert "不构成投资建议" in t and "beta 约 2.03" in t and "22% ～ 33%" in t and "2.25 × L" in t
    for bad in ("历史上这是更稳的办法", "历史上没有一个触发过的止损方案", "约 2.4", "25% ～ 33%", "47 年"):
        assert bad not in t


# ------------------------------------------------------------------ E1-6：F3 分数留档
CST = timezone(timedelta(hours=8))
# 留档时刻一律显式传入。record() 不传 now 时读系统时钟，而合成数据的日期是写死的：
# 第一个 as_of（2026-10-14）的 20 日标签 2026-11-11 到期，系统日期一过这天，"刚留档就全部一致"的断言就会失败。
F3_NOW = datetime(2026, 11, 7, 18, 0, tzinfo=CST)                      # 早于所有 as_of 的标签到期日


def _f3_root(tmp_path, end="2026-11-20"):
    from quantmind.v2.forward import f3_manifest as F
    return F, _root(tmp_path, end)


@pytest.fixture
def no_wall_clock(monkeypatch):
    """F3 测试里谁不传 now 去读系统时钟，直接失败。"""
    from quantmind.v2.forward import f3_manifest as F

    class _NoClock(datetime):
        @classmethod
        def now(cls, tz=None):
            pytest.fail("F3 测试必须显式传 now，不读系统时钟")
    monkeypatch.setattr(F, "datetime", _NoClock)


def _rewrite_score(root, day):
    """模拟有人在留档之后重跑：改写当前生效的 ENS 分数文件。"""
    o = json.loads((root / "data/line_a_v2/runs" / day / "day_x.json").read_text(encoding="utf-8"))["outputs"]
    x = pd.read_parquet(o["ens_20d"])
    x["ENS"] = x["ENS"] + 1.0
    x.to_parquet(o["ens_20d"])


def test_f3_record_never_overwrites_and_check_is_clean(tmp_path, no_wall_clock):
    F, root = _f3_root(tmp_path)
    w = F.record(root, now=F3_NOW)
    g, _ = F.grid_so_far(root)
    assert len(w) == len(g) >= 2 and g[0] == pd.Timestamp("2026-10-14")
    rec = json.loads(w[0].read_text(encoding="utf-8"))
    assert set(rec["files"]) == set(F.KEYS) and rec["label_due_20d"] == str(E.due(g[0], 20, CAL).date())
    before = w[0].read_bytes()
    _rewrite_score(root, "2026-10-14")
    assert F.record(root, now=F3_NOW) == [] and w[0].read_bytes() == before        # 第一次记录就是基准
    _rewrite_score(root, "2026-10-14")


def test_f3_alerts_on_change_and_missing(tmp_path, no_wall_clock):
    F, root = _f3_root(tmp_path)
    F.record(root, now=F3_NOW)
    c = F.check(root)
    assert c["n_ok"] == c["n_grid"] and not any(c[k] for k in ("changed", "not_recorded", "no_run", "late", "incomplete"))
    assert "告警" not in "\n".join(F.status_lines(c))
    _rewrite_score(root, "2026-10-14")
    (root / F.OUT_REL / "2026-10-21.json").unlink()
    c = F.check(root)
    assert c["changed"] == ["2026-10-14（ens_20d）"] and c["not_recorded"] == ["2026-10-21"] and c["n_ok"] == c["n_grid"] - 2
    t = "\n".join(F.status_lines(c))
    assert "告警：分数在留档之后变了" in t and "2026-10-14" in t and "告警：有分数但没有留档" in t


def test_f3_alerts_when_recorded_after_due_or_no_run(tmp_path, no_wall_clock):
    import shutil
    F, root = _f3_root(tmp_path)
    shutil.rmtree(root / "data/line_a_v2/runs/2026-10-21")
    F.record(root, now=datetime(2026, 12, 31, tzinfo=timezone.utc))
    c = F.check(root)
    assert c["no_run"] == ["2026-10-21"] and "2026-10-14" in c["late"]
    assert not (root / F.OUT_REL / "2026-10-21.json").exists()


@pytest.mark.parametrize("day,late", [
    ("2026-11-08", []),                                                # 周日，都没到期
    ("2026-11-11", []),                                                # 10-14 的到期日当天还算到期之前
    ("2026-11-12", ["2026-10-14"]),                                    # 到期日的下一天起算晚
    ("2026-11-14", ["2026-10-14"]),                                    # 原来的失败：这天不传 now 跑测试，n_ok 是 5 不是 6
    ("2026-11-16", ["2026-10-14"]),
    ("2026-11-22", ["2026-10-14", "2026-10-21"]),                      # 周日
    ("2026-12-31", ["2026-10-14", "2026-10-21", "2026-10-28", "2026-11-04", "2026-11-11", "2026-11-18"]),
])
def test_f3_late_depends_only_on_record_time(tmp_path, no_wall_clock, day, late):
    """同一份合成数据，留档时刻不同，"留档晚于标签到期"的 as_of 就不同：这是留档的本意，不是故障。"""
    F, root = _f3_root(tmp_path)
    w = F.record(root, now=datetime.fromisoformat(day).replace(hour=18, tzinfo=CST))
    g, _ = F.grid_so_far(root)
    assert [str(d.date()) for d in g] == ["2026-10-14", "2026-10-21", "2026-10-28", "2026-11-04", "2026-11-11", "2026-11-18"]
    assert str(E.due(g[0], 20, CAL).date()) == "2026-11-11" and len(w) == 6
    c = F.check(root)
    assert c["late"] == late and c["n_ok"] == c["n_grid"] - len(late) == 6 - len(late)
    assert not any(c[k] for k in ("changed", "not_recorded", "no_run", "incomplete"))
    assert ("告警：留档晚于标签到期" in "\n".join(F.status_lines(c))) == bool(late)


def test_f3_record_reads_wall_clock_when_now_not_given(tmp_path, monkeypatch):
    """生产入口不传 now：这时用系统时钟（这里换成固定的 2026-11-14），原失败在固定日期下复现。"""
    F, root = _f3_root(tmp_path)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 14, 1, 30, tzinfo=tz)
    monkeypatch.setattr(F, "datetime", _Clock)
    w = F.record(root)
    rec = json.loads(w[0].read_text(encoding="utf-8"))
    assert rec["recorded_at"].startswith("2026-11-14T01:30:00") and rec["before_label_due"] is False
    c = F.check(root)
    assert c["late"] == ["2026-10-14"] and (c["n_ok"], c["n_grid"]) == (5, 6)


def test_f3_never_touches_prices_or_labels(tmp_path, monkeypatch, no_wall_clock):
    F, root = _f3_root(tmp_path)
    monkeypatch.setattr(E, "forward_labels", lambda *a, **k: pytest.fail("留档不应算标签"))
    real = pd.read_parquet

    def only_calendar(path, *a, **k):
        assert "trade_cal" in str(path), f"留档只读交易日历，不读 {path}"
        return real(path, *a, **k)
    monkeypatch.setattr(pd, "read_parquet", only_calendar)
    F.record(root, now=F3_NOW)
    monkeypatch.undo()
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}
    monkeypatch.setattr(E, "forward_labels", lambda *a, **k: pytest.fail("检查不应算标签"))
    F.check(root)
    assert {p: p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()} == before


def test_status_script_prints_alert_when_no_manifest(tmp_path):
    root = _root(tmp_path, "2026-11-20")
    env = {"PYTHONPATH": str(REPO), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
    import sys
    r = subprocess.run([sys.executable, str(REPO / "scripts/v2/ens_forward_status.py"), "--root", str(root)], capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "告警：有分数但没有留档" in r.stdout and "0 段到期" in r.stdout


def test_daily_v2_records_f3_softly():
    src = (REPO / "scripts/v2/daily_v2.sh").read_text(encoding="utf-8")
    a, b = src.index("# 旁路（M1）"), src.index('say "finished rc=$FINAL"')
    assert 'f3_manifest.py" || say "f3_manifest failed (soft)"' in src[a:b] and "FINAL=" not in src[a:b]


def test_frozen_eval_module_not_changed_by_manifest():
    """留档是新文件：冻结的 ens_eval.py 不引用它。"""
    assert "f3_manifest" not in (REPO / "quantmind/v2/forward/ens_eval.py").read_text(encoding="utf-8")

