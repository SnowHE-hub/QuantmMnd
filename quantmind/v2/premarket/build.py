"""quantmind.v2.premarket.build — 盘前作战计划（D1）.

build_plan(as_of, inputs, account) 只用已经算好的输入（PlanInputs，全部是 as_of 收盘及以前可得的）拼出计划；
load_inputs(as_of) 从磁盘读这些输入（regime-v3 标注、pillars-v4 评分 / 否决 / 特征、ENS 评分、历史超额映射、涨跌停价、交易日历）。
持仓操作清单来自 B4 的 diagnose_account（本机 SQLite，持仓不出本机）。不调用 LLM，不写个人数据。

命令行（只在本机）：PYTHONPATH=. python -m quantmind.v2.premarket.build --date 2026-10-23 [--account ID] [--capital 200000]
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import yaml

from quantmind.common import nodump
from quantmind.line_a.sim_account import board_of
from quantmind.v2.premarket.sizing import entry_zone, next_limits, reference_stop, size_position

REPO = Path(__file__).resolve().parents[3]
CFG_PATH = REPO / "configs/v2/premarket.yaml"
BOARD_CN = {"MAIN": "主板", "CHINEXT": "创业板", "STAR": "科创板", "BSE": "北交所"}
PILLAR_CN = {"fundamental": "基本面", "events": "消息事件", "flow": "资金情绪", "price": "量价波动"}
PILLARS = tuple(PILLAR_CN)
KELLY_RULE = "ENS 所在十分位的历史 20 日超额 ≤ 0 或没有 ENS 评分（凯利上限为 0）"


def load_cfg(path: Path = CFG_PATH) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _clean(x):
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, pd.Timestamp):
        return str(x.date())
    if hasattr(x, "item") and not isinstance(x, str):
        with contextlib.suppress(ValueError, AttributeError):
            x = x.item()
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x


@dataclass
class PlanInputs:
    """一个决策日的全部输入（as_of 收盘及以前可得）。缺的项为 None，计划里如实写缺失原因。"""
    as_of: pd.Timestamp
    next_session: pd.Timestamp | None
    regime: dict | None                       # regime 标注里 as_of 那一行（含 hit_* 与指标）
    regime_file: str | None
    regime_rule: str | None
    scores: pd.DataFrame | None               # pillars 评分（index = ticker）
    veto: pd.DataFrame | None                 # ticker, rule, evidence_id
    features: pd.DataFrame | None             # pillars 特征（index = ticker）
    pillars_rule: str | None
    feature_defs: dict = field(default_factory=dict)   # 特征名 → 定义 / 单位 / 方向
    ens: pd.DataFrame | None = None           # index = ticker，列 pct / score；attrs = 来源、score_date、interim、evidence_id
    expected: dict | None = None              # {n_bins, z, horizon, n_dates, evidence_id, bins: {b: {mean, se, n}}, caveats}
    limit_up_close: dict | None = None        # ticker → as_of 涨停价（判断收盘封涨停）；None = 没读到
    limit_source: str | None = None
    names: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)


# ---------------------------------------------------------------------------- 读输入（真实数据）
def load_inputs(as_of) -> PlanInputs:
    from quantmind.v2.exits.config import load_config as exits_cfg
    from quantmind.v2.pillars.common import LAKE, Calendar
    from quantmind.v2.pillars.common import load_cfg as pillars_cfg
    from quantmind.v2.pillars.features import SPECS, features_dir
    from quantmind.v2.pillars.score import load_scores, scores_dir
    from quantmind.v2.regime import latest_labels
    from quantmind.v2.regime import load_cfg as regime_cfg

    cfg = load_cfg()
    d = pd.Timestamp(as_of).normalize()
    notes = []
    cal = Calendar.load()
    nxt = cal.next_after(d).iloc[0]
    nxt = None if pd.isna(nxt) else pd.Timestamp(nxt)
    # 态势
    regime = reg_file = None
    rcfg = regime_cfg()
    try:
        lab, p = latest_labels(rcfg)
        reg_file = p.name
        if d in lab.index:
            regime = lab.loc[d].to_dict()
        else:
            notes.append(f"态势标注 {p.name} 里没有 {d.date()}（最后一天 {lab.index[-1].date()}）")
    except FileNotFoundError as e:
        notes.append(f"没有态势标注：{e}")
    # 四维评分 / 否决 / 特征
    pr = cfg["inputs"].get("pillars_rule_version") or pillars_cfg()["rule_version"]
    sc = veto = feat = None
    try:
        sc, veto = load_scores(str(d.date()), pr)
    except FileNotFoundError:
        notes.append(f"没有 {d.date()} 的四维评分（{scores_dir(pr)}）")
    fp = features_dir(pr) / f"{d.date()}.parquet"
    if fp.exists():
        feat = pd.read_parquet(fp)
    else:
        notes.append(f"没有 {d.date()} 的四维特征（{fp.name}）")
    defs = {s.name: {"definition": s.definition, "unit": s.unit, "direction": s.direction, "pillar": s.pillar} for s in SPECS}
    # ENS（凯利上限的 μ 用）：exits 的临时提供者，最多早 ens_max_staleness_td 个交易日
    ens = None
    try:
        from quantmind.v2.exits.providers import InterimEns20Provider
        ens = InterimEns20Provider(cal.days[cal.days <= d], int(cfg["inputs"]["ens_max_staleness_td"])).cross_section(d)
        if ens is None:
            notes.append("没有可用的 ENS 评分（凯利上限无法计算）")
    except Exception as e:  # noqa: BLE001
        notes.append(f"读 ENS 评分失败：{type(e).__name__}")
    # 历史超额映射（只用出场日 ≤ as_of 的期）
    expected = None
    try:
        from quantmind.v2.exits.expected import ExpectedMap
        em = ExpectedMap.from_config(d, exits_cfg())
        if em is None:
            notes.append("没有评分 → 历史超额映射，或已到期期数不足")
        else:
            t = em.table()
            expected = {"n_bins": em.n_bins, "z": em.z, "horizon": em.horizon, "n_dates": t["n_dates"], "evidence_id": em.evidence_id,
                        "caveats": t["caveats"], "bins": {int(b["bin"]): {"mean": b["mean_excess"], "se": b["se"], "n": b["n"],
                                                                           "pct_range": b["pct_range"]} for b in t["bins"]}}
    except Exception as e:  # noqa: BLE001
        notes.append(f"读历史超额映射失败：{type(e).__name__}")
    # as_of 的涨停价（判断收盘封涨停）
    lim = lsrc = None
    fs = sorted((LAKE / "events").glob("stk_limit_2*.parquet"))
    if fs:
        import pyarrow.dataset as pds
        key = d.strftime("%Y%m%d")
        t = pds.dataset(str(fs[-1])).to_table(columns=["ts_code", "up_limit"], filter=pds.field("trade_date") == key).to_pandas()
        if len(t):
            lim = dict(zip(t["ts_code"], t["up_limit"].astype(float), strict=True))
            lsrc = f"{fs[-1].name}:{key}"
        else:
            notes.append(f"{fs[-1].name} 里没有 {key} 的涨跌停价，没法判断收盘封涨停")
    names = {}
    sb = LAKE / "stock_basic_full.parquet"
    if sb.exists():
        b = pd.read_parquet(sb, columns=["ts_code", "name"])
        names = dict(zip(b["ts_code"], b["name"], strict=True))
    return PlanInputs(as_of=d, next_session=nxt, regime=regime, regime_file=reg_file, regime_rule=rcfg.get("rule_version"),
                      scores=sc, veto=veto, features=feat, pillars_rule=pr, feature_defs=defs, ens=ens, expected=expected,
                      limit_up_close=lim, limit_source=lsrc, names=names, notes=notes)


# ---------------------------------------------------------------------------- 各部分
def regime_section(inp: PlanInputs, cfg: dict) -> dict:
    r = inp.regime
    if r is None:
        return {"state": None, "state_cn": None, "reason": "没有 as_of 的态势标注", "evidence_id": None}
    keys = ("hs300_vs_ma20", "hs300_vs_ma60", "csi1000_vs_ma20", "csi1000_vs_ma60", "csi1000_ret_20d", "hs300_vol20_ann",
            "hs300_vol_pct3y", "up_share", "above_ma20_share", "amount_ratio", "limit_down_hard_share", "margin_chg_20d")
    return {"state": r.get("state"), "state_cn": r.get("state_cn"), "raw_state": r.get("raw_state"), "raw_state_cn": r.get("raw_state_cn"),
            "days_in_state": _num(r.get("days_in_state")), "warmup": bool(r.get("warmup")),
            "rule_hits": {k[4:]: bool(v) for k, v in r.items() if k.startswith("hit_")},
            "metrics": {k: _num(r.get(k)) for k in keys if k in r},
            "file": inp.regime_file, "rule_version": inp.regime_rule,
            "evidence_id": f"regime:{inp.regime_rule}:{inp.as_of.date()}",
            "label": "规则态势（regime-v3，阈值事先写定、未按收益拟合；见 docs/v2/pillars.md §6）"}


def style_section(reg: dict, cfg: dict, account: dict | None) -> dict:
    m = (cfg.get("style_by_regime") or {}).get(reg.get("state") or "")
    if m is None:
        return {"style": None, "exposure_cap": None, "reason": "没有态势，无法给出推荐风格与仓位上限", "label": cfg["style_label"]}
    out = {"style": m["style"], "arena_style": m["arena_style"], "exposure_cap": float(m["exposure_cap"]), "why": m["why"],
           "label": cfg["style_label"], "evidence_id": f"config:premarket.yaml:{cfg['version']}:style_by_regime.{reg['state']}"}
    if account and account.get("style_preference"):
        out["account_style"] = account["style_preference"]
        out["account_note"] = ("与账户风格偏好一致" if account["style_preference"] == m["style"]
                               else f"账户风格偏好是“{account['style_preference']}”，推荐风格是“{m['style']}”：卖出规则参数仍按账户偏好（exits.yaml styles）")
    return out


def holdings_section(diag: dict | None, capital, cap, reason: str | None = None) -> dict:
    """B4 持仓诊断 → 操作清单（照搬动作、规则、价位、股数与证据编号，不改判断）。"""
    if diag is None:
        return {"status": "no_account" if reason is None else "unavailable", "rows": [], "market_value": None,
                "reason": reason or "没有指定账户，不列持仓操作；新开仓额度按“没有持仓”计算"}
    rows, mv = [], 0.0
    for h in diag["holdings"]:
        p = h.get("position") or {}
        mv += _num(p.get("market_value")) or 0.0
        lv = h.get("price_levels") or {}
        rows.append({"ticker": h["ticker"], "name": h.get("name"), "action": h["action"], "triggered_rules": h["triggered_rules"],
                     "reason": h["reason"], "suggested_shares": h.get("suggested_shares"), "sell_fraction": h.get("sell_fraction"),
                     "estimated_sell": h.get("estimated_sell"), "stop": lv.get("stop"), "take_profit": lv.get("take_profit"),
                     "shares": p.get("shares"), "close": p.get("close"), "market_value": p.get("market_value"),
                     "unrealized_pct": p.get("unrealized_pct"), "execution": h.get("execution"), "skipped": h.get("skipped"),
                     "swap": h.get("swap"), "add": h.get("add"),
                     "evidence_ids": h.get("evidence_ids", []), "source": "B4 持仓诊断（/api/v2/holdings/diagnosis）"})
    exp = mv / capital if capital else None
    note = None
    if exp is not None and cap is not None and exp > cap + 1e-9:
        note = f"当前持仓占本金 {exp:.1%}，高于态势仓位上限 {cap:.0%}：新开仓额度为 0，减仓按持仓诊断的动作执行"
    return {"status": "ok", "account": diag.get("account"), "rows": rows, "market_value": mv, "exposure": exp, "note": note,
            "summary": diag.get("summary"), "interim_notice": diag.get("interim_notice"), "config_version": diag.get("config_version")}


def _drivers(row, p: str) -> list:
    v = row.get(f"drivers_{p}")
    if isinstance(v, str) and v:
        return json.loads(v)
    return v or []


def _fmt_val(v, unit: str) -> str:
    f = _num(v)
    if f is None:
        return "—"
    if unit in ("比例", "0–1", "年化比例"):
        return f"{f:.2%}" if unit != "0–1" else f"{f:.2f}"
    return f"{f:.4g}{unit if unit in ('%', '倍', '天', '条', '元') else ''}"


def ens_mu(inp: PlanInputs, t: str) -> dict:
    """一只股票的 ENS 百分位 → 所在十分位的历史 h 日超额均值 μ、标准误与下界（凯利上限用）。缺什么就写 reason。"""
    ens, exp = inp.ens, inp.expected
    if ens is None:
        return {"pct": None, "reason": "没有 ENS 评分"}
    if t not in ens.index:
        return {"pct": None, "reason": "这只股票不在 ENS 评分截面里"}
    pct = _num(ens.at[t, "pct"])
    out = {"pct": pct, "score_date": ens.attrs.get("score_date"), "source": ens.attrs.get("source"),
           "interim": bool(ens.attrs.get("interim", True)), "evidence_id": ens.attrs.get("evidence_id")}
    if pct is None:
        return out | {"reason": "ENS 百分位缺失"}
    if exp is None:
        return out | {"reason": "没有历史超额映射"}
    from quantmind.v2.exits.expected import pct_bin
    b = pct_bin(pct, exp["n_bins"])
    bi = exp["bins"].get(b)
    if bi is None or _num(bi.get("mean")) is None:
        return out | {"bin": b, "reason": f"历史超额映射里没有第 {b} 档"}
    mu, se = float(bi["mean"]), _num(bi.get("se"))
    return out | {"bin": b, "pct_range": bi.get("pct_range"), "mu": mu, "se": se,
                  "mu_lower": mu - exp["z"] * se if se is not None else None, "n_dates": exp.get("n_dates"),
                  "horizon": exp.get("horizon"), "expected_evidence_id": exp.get("evidence_id")}


def candidates_section(inp: PlanInputs, cfg: dict, style: dict, *, capital, holdings_mv, held: set, boards: list | None,
                       exits_r1: dict, costs: dict) -> dict:
    c = cfg["candidates"]
    if inp.scores is None or inp.features is None:
        return {"rows": [], "excluded": {}, "reason": "没有 as_of 的四维评分或特征，不给候选"}
    sc = inp.scores[inp.scores["in_pool"]].copy()
    ft = inp.features
    excluded: dict[str, list] = {}

    def drop(reason: str, tickers):
        tickers = [t for t in tickers if t in sc.index]
        # 例子按四维合成分从高到低列（让人看到“高分但被排除”的是哪些）
        tickers.sort(key=lambda t: -(_num(sc.at[t, "composite_eqw"]) if _num(sc.at[t, "composite_eqw"]) is not None else -math.inf))
        if tickers:
            excluded.setdefault(reason, []).extend(tickers)
            sc.drop(index=tickers, inplace=True)
    n_p = sc[[f"score_{p}" for p in PILLARS]].notna().sum(axis=1)
    drop(f"可用维度少于 {c['min_pillars']} 个", list(sc.index[n_p < int(c["min_pillars"])]))
    vt = {}
    if inp.veto is not None:
        for r in inp.veto.itertuples():
            vt.setdefault(r.ticker, []).append({"rule": r.rule, "evidence_id": r.evidence_id})
    if c.get("exclude_veto"):
        drop("A3 否决命中（见 veto 证据编号）", [t for t in sc.index if t in vt])
    if c.get("exclude_st"):
        drop("ST / 退市整理", [t for t in sc.index if t in ft.index and _num(ft.at[t, "e_st"]) == 1.0])
    if c.get("require_traded_today"):
        drop("as_of 当天没有成交（停牌）", [t for t in sc.index if t in ft.index and _num(ft.at[t, "p_traded_today"]) != 1.0])
    if c.get("exclude_limit_up_close"):
        if inp.limit_up_close is None:
            excluded.setdefault("（没读到涨停价，没有排除收盘封涨停）", [])
        else:
            drop("as_of 收盘封涨停（次日开盘大概率买不到）",
                 [t for t in sc.index if t in ft.index and t in inp.limit_up_close and _num(ft.at[t, "p_close"]) is not None
                  and _num(ft.at[t, "p_close"]) >= inp.limit_up_close[t] - 1e-9])
    if c.get("exclude_held") and held:
        drop("已有持仓（见持仓操作清单）", sorted(held))
    if boards:
        drop("账户没开通这个板块", [t for t in sc.index if board_of(t) not in boards])
    ens, exp = inp.ens, inp.expected
    if c.get("require_positive_kelly"):
        if ens is None or exp is None:
            excluded.setdefault("（没有 ENS 评分或历史超额映射，没有按凯利上限过滤）", [])
        else:
            key = "mu_lower" if cfg["sizing"].get("require_positive_lower") else "mu"
            drop(KELLY_RULE,
                 [t for t in sc.index if (_num(ens_mu(inp, t).get(key)) or 0.0) <= 0])
    sc = sc.sort_values("composite_eqw", ascending=False, na_position="last").head(int(c["top_n"]))

    cap = style.get("exposure_cap")
    cap_amt = capital * cap if capital and cap is not None else None
    budget = None if cap_amt is None else max(cap_amt - (holdings_mv or 0.0), 0.0)
    rows = []
    for rank, (t, r) in enumerate(sc.iterrows(), 1):
        f = ft.loc[t] if t in ft.index else pd.Series(dtype=object)
        base_id = f"pillars:{inp.pillars_rule}:{inp.as_of.date()}:{t}"
        ids = [base_id]
        pil, logic, risks = {}, [], []
        for p in PILLARS:
            dr = _drivers(r, p)
            for x in dr:
                x["evidence_id"] = f"{base_id}:{x['feature']}"
                x["definition"] = inp.feature_defs.get(x["feature"], {}).get("definition")
                x["unit"] = inp.feature_defs.get(x["feature"], {}).get("unit")
            pil[p] = {"name": PILLAR_CN[p], "score": _num(r.get(f"score_{p}")), "coverage": _num(r.get(f"coverage_{p}")),
                      "n": r.get(f"n_{p}"), "drivers": dr}
            pos = [x for x in dr if (_num(x.get("contribution")) or 0) > 0]
            neg = [x for x in dr if (_num(x.get("contribution")) or 0) < 0]
            if pos and (_num(r.get(f"score_{p}")) or 0) >= 50:
                logic.append({"pillar": p, "text": f"{PILLAR_CN[p]} {_num(r.get(f'score_{p}')):.0f} 分，主要来自 " + "、".join(
                    f"{(x['definition'] or x['feature']).split('（')[0]}（{x['feature']} = {_fmt_val(x.get('value'), x.get('unit') or '')}，子项分 {x['subscore']:.2f}）"
                    for x in pos), "evidence_ids": [x["evidence_id"] for x in pos]})
            for x in neg:
                risks.append({"kind": "weak_driver", "text": f"{PILLAR_CN[p]}的拖累项：{(x['definition'] or x['feature']).split('（')[0]}"
                              f"（{x['feature']} = {_fmt_val(x.get('value'), x.get('unit') or '')}，子项分 {x['subscore']:.2f}）",
                              "evidence_ids": [x["evidence_id"]]})
        sigma = _num(f.get(cfg["sizing"]["vol_source"]))
        for k, label in (("p_har_vol20_ann", "HAR 预测未来 20 日年化波动"), ("p_beta_252", "252 日 beta"),
                         ("p_gap_p95_250", "250 日隔夜跳空 95% 分位"), ("p_atr14_pct", "ATR14 / 收盘"), ("p_mdd_60d", "近 60 日最大回撤")):
            v = _num(f.get(k))
            risks.append({"kind": "metric", "field": k, "value": v, "text": f"{label} {('—' if v is None else (f'{v:.2f}' if k == 'p_beta_252' else f'{v:.2%}'))}",
                          "evidence_ids": [f"{base_id}:{k}"]})
        unk = r.get("veto_unknown")
        if isinstance(unk, str) and unk:
            risks.append({"kind": "veto_unknown", "text": f"否决规则数据不足、无法核查：{unk}", "evidence_ids": [base_id]})
        # μ：ENS 百分位所在十分位的历史超额
        ens_info = ens_mu(inp, t)
        mu, mu_lower = ens_info.get("mu"), ens_info.get("mu_lower")
        ids += [ens_info.get("evidence_id"), ens_info.get("expected_evidence_id")]
        close, atr = _num(f.get("p_close")), _num(f.get("p_atr14"))
        lim = (next_limits(t, close, inp.next_session, _num(f.get("e_st")) == 1.0)
               if close is not None and inp.next_session is not None else {"up": None, "down": None, "source": "缺收盘价或下一交易日"})
        zone = entry_zone(t, close, atr, f.get("p_support_20d"), lim, cfg["entry"])
        mid = (zone["low"] + zone["high"]) / 2 if zone["low"] is not None else None
        stop = reference_stop(mid, atr, exits_r1) if cfg["entry"].get("stop_from_exits_r1") else None
        size = size_position(sigma=sigma, mu=mu, mu_lower=mu_lower, capital=capital, budget_left=budget,
                             price=zone["high"] if zone["high"] is not None else close, ticker=t, p=cfg["sizing"], costs=costs)
        if budget is not None and size.get("cash_needed"):
            budget = max(budget - size["cash_needed"], 0.0)
        ids += [f"{base_id}:{k}" for k in ("p_close", "p_atr14", "p_support_20d", cfg["sizing"]["vol_source"])]
        rows.append({"rank": rank, "ticker": t, "name": inp.names.get(t, ""), "board": board_of(t), "board_cn": BOARD_CN.get(board_of(t)),
                     "industry": r.get("industry_sw_l1"), "composite": _num(r.get("composite_eqw")), "composite_label": r.get("composite_label"),
                     "pillars": pil, "logic": logic, "risks": risks, "ens": ens_info, "sizing": size, "entry": zone, "limits": lim,
                     "stop": stop, "price": {"close": close, "atr14": atr, "support_20d": _num(f.get("p_support_20d")),
                                             "resist_20d": _num(f.get("p_resist_20d")), "pivot_s1": _num(f.get("p_pivot_s1")),
                                             "pivot_r1": _num(f.get("p_pivot_r1"))},
                     "evidence_ids": list(dict.fromkeys(x for x in ids if x))})
    return {"rows": rows, "ranking": "四维等权合成 composite_eqw（A3 占位合成，未经验证）降序",
            "excluded": {k: {"n": len(v), "examples": v[:5]} for k, v in excluded.items()},
            "budget": {"exposure_cap": cap, "capital": capital, "cap_amount": cap_amt, "holdings_mv": holdings_mv,
                       "available_before": None if cap_amt is None else max(cap_amt - (holdings_mv or 0.0), 0.0), "left_after": budget,
                       "formula": "剩余额度 = 态势仓位上限 × 本金 − 现有持仓市值，按候选排名依次扣减"},
            "veto_count": len(vt)}


def build_plan(inp: PlanInputs, *, cfg: dict | None = None, account: dict | None = None, diag: dict | None = None,
               capital: float | None = None, exits_cfg: dict | None = None, holdings_reason: str | None = None) -> dict:
    cfg = cfg or load_cfg()
    if exits_cfg is None:
        from quantmind.v2.exits.config import load_config
        exits_cfg = load_config(style=(account or {}).get("style_preference"))
    reg = regime_section(inp, cfg)
    sty = style_section(reg, cfg, account)
    cap_ = capital if capital is not None else _num((account or {}).get("capital"))
    hold = holdings_section(diag, cap_, sty.get("exposure_cap"), holdings_reason)
    held = {r["ticker"] for r in hold["rows"]}
    cands = candidates_section(inp, cfg, sty, capital=cap_, holdings_mv=hold.get("market_value"), held=held,
                               boards=(account or {}).get("boards"), exits_r1=exits_cfg["rules"]["R1_atr_stop"], costs=exits_cfg["costs"])
    interim = [{"what": "推荐风格与仓位上限", "label": cfg["style_label"]},
               {"what": "候选排序", "label": cands.get("ranking") or "—"}]
    if cfg["candidates"].get("require_positive_kelly"):
        n_k = next((v["n"] for k, v in cands.get("excluded", {}).items() if k.startswith(KELLY_RULE)), None)
        interim.append({"what": "候选过滤：凯利上限 > 0",
                        "label": "2026-10-26 看到 2026-10-23 的输出后加的规则，原因是四维合成与 ENS 不一致（当天四维合成前十的 ENS 都在低分位、μ ≤ 0）；"
                                 + (f"这一天被这条排除 {n_k} 只" if n_k is not None else "这一天没有可用的 ENS / 历史超额映射，这条没有生效")
                                 + "；不是按回测收益挑的，待验证"})
    if inp.ens is not None:
        interim.append({"what": "凯利上限的 μ", "label": f"{inp.ens.attrs.get('source')}（临时评分提供者）→ 历史 20 日超额十分位映射（exits，含模型选择偏差）"})
    if hold.get("interim_notice"):
        interim.append({"what": "持仓诊断", "label": hold["interim_notice"]})
    return _clean({"as_of": str(inp.as_of.date()), "next_session": None if inp.next_session is None else str(inp.next_session.date()),
                   "version": cfg["version"], "regime": reg, "style": sty, "holdings": hold, "candidates": cands, "interim": interim,
                   "inputs": {"pillars_rule": inp.pillars_rule, "regime_file": inp.regime_file, "limit_source": inp.limit_source,
                              "ens": None if inp.ens is None else dict(inp.ens.attrs),
                              "expected": None if inp.expected is None else {k: inp.expected[k] for k in ("evidence_id", "n_dates", "horizon", "z")}},
                   "capital": cap_, "notes": inp.notes,
                   "disclaimer": "盘前参考，不是投资建议；不连接券商、不下单。阈值与映射都是待验证的规则研究臂。"})


def account_diag(account, as_of):
    """本机账本：账户与 B4 持仓诊断（持仓不出本机）。账户不存在 / 库不存在时返回 (None, None, 原因)。"""
    from quantmind.v2.exits.diagnose import diagnose_account
    from quantmind.v2.holdings.store import HoldingsStore, NotFoundError, ValidationError, db_path
    if not db_path().exists():
        return None, None, "本机持仓库尚未创建"
    st = HoldingsStore()
    try:
        acct = st.get_account(account)
    except NotFoundError as e:
        return None, None, str(e.args[0] if e.args else e)
    try:
        return acct, diagnose_account(st, acct["id"], as_of), None
    except (ValidationError, NotFoundError) as e:
        return acct, None, f"持仓诊断失败：{e.args[0] if e.args else e}"


def main(argv=None) -> None:
    nodump.harden("premarket.build")  # 最先做：关掉内存转储；失败只警告（docs/v2/nodump_desktop_api.md 第 3 节）
    ap = argparse.ArgumentParser(description="盘前作战计划（只在本机运行；不发送任何数据）")
    ap.add_argument("--date", required=True)
    ap.add_argument("--account", default=None)
    ap.add_argument("--capital", type=float, default=None)
    a = ap.parse_args(argv)
    inp = load_inputs(a.date)
    acct = diag = None
    if a.account:
        acct, diag, why = account_diag(a.account, inp.as_of)
        if why:
            print(f"账户：{why}", file=sys.stderr)
    sys.stdout.write(json.dumps(build_plan(inp, account=acct, diag=diag, capital=a.capital), ensure_ascii=False, indent=1, default=str) + "\n")


if __name__ == "__main__":
    main()
