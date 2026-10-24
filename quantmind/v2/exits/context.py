"""quantmind.v2.exits.context — 把持仓估值、行情、评分、候选、事件、态势、成本拼成每只持仓的 RuleContext.

所有读数据的地方都在这里（规则本身是纯函数）。依赖通过 Deps 注入，测试用合成数据替换：
- 行情：api_analytics.market() 宽表在 as_of 之前的交易日足够时直接用，否则按日期窗口读价格面板（历史日期）；
- 评分：ScoreProvider（临时：F3 ENS 20 日 / T-030 样本外 ENS20），风险分档：本地按时点的 60 日波动、250 日 beta 三分位
  （切点取候选池截面），f5c 风险卡有的附上；
- 候选：候选池（研究池 / 成交额前 1500）里可买的股票（账户已开通板块、非 ST、as_of 有 K 线、收盘未封涨停、上市满 N 个交易日、
  不是已有持仓、窗口内没有降仓级以上事件），每个（波动档, beta 档）格子取评分最高的若干只；
- 事件：EventSource；态势：RegimeProvider；预期超额映射：ExpectedMap（没有就 None，R7 如实说明）；
- 成本：CostModel + 每只股票的冲击成本档位（Amihud 代理的截面分位）。
诊断日 as_of 不是交易日时，按它之前最近的交易日计算并写进 notes。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd

from quantmind.line_a.sim_account import board_of
from quantmind.v2.exits import providers as pv
from quantmind.v2.exits.costs import CostModel, slippage_bp
from quantmind.v2.exits.rules import classify_event
from quantmind.v2.exits.schema import RuleContext, ScoreInfo
from quantmind.v2.holdings.prices import WidePrices, qfq

_PANEL_CACHE: dict = {}


def default_prices(as_of, cfg: dict) -> WidePrices:
    d = pd.Timestamp(as_of)
    m = WidePrices.from_market()
    if int((m.dates <= d).sum()) >= int(cfg["data"]["market_min_td"]):
        return m
    key = (d, int(cfg["data"]["panel_window_days"]))
    if key not in _PANEL_CACHE:
        _PANEL_CACHE.clear()
        _PANEL_CACHE[key] = WidePrices.from_panel(d - pd.Timedelta(days=key[1]), d)
    return _PANEL_CACHE[key]


@dataclass
class Deps:
    ref: object                                            # holdings.refdata.RefData
    cfg: dict
    prices_fn: Callable
    scores: object | None                                  # ScoreProvider
    regime: object | None                                  # RegimeProvider
    events: object | None                                  # EventSource
    expected_fn: Callable = lambda as_of: None
    universe_fn: Callable = pv.candidate_universe
    st_fn: Callable = pv.st_on
    limits_fn: Callable = pv.limits_on
    risk_cards_fn: Callable = pv.risk_cards
    notes: list = field(default_factory=list)

    @classmethod
    def default(cls, cfg: dict, ref=None) -> Deps:
        from quantmind.v2.exits.events import EventSource
        from quantmind.v2.exits.expected import ExpectedMap, latest_map
        from quantmind.v2.holdings.refdata import load_refdata
        ref = ref or load_refdata()
        loaded = latest_map()
        return cls(ref=ref, cfg=cfg, prices_fn=lambda d: default_prices(d, cfg),
                   scores=pv.InterimEns20Provider(ref.trading_days, cfg["scores"]["max_staleness_td"]),
                   regime=pv.MMarketRegimeProvider(cfg["regime"]), events=EventSource(),
                   expected_fn=lambda d: ExpectedMap.from_config(d, cfg, loaded) if loaded else None)


def _bars(prices: WidePrices, t: str, start, d) -> pd.DataFrame:
    return qfq(prices.history(t, start, d), d)


def build_contexts(valuation: dict, account: dict, as_of, deps: Deps) -> tuple[list[RuleContext], dict]:
    cfg, ref = deps.cfg, deps.ref
    notes: list[str] = []
    d0 = pd.Timestamp(as_of).normalize()
    d = ref.prev_trading_day(d0) if not ref.is_trading_day(d0) else d0
    if d != d0:
        notes.append(f"{d0.date()} 不是交易日，按之前最近的交易日 {d.date()} 计算")
    nxt = ref.next_trading_day(d)
    pos = [p for p in valuation["positions"] if p["shares"] > 0]
    held = [p["ticker"] for p in pos]
    prices = deps.prices_fn(d)
    hist_td = int(cfg["data"]["history_td"])
    start = ref.shift_td(d, -hist_td) or d - pd.Timedelta(days=hist_td * 2)
    opens = [pd.Timestamp(p["open_date"]) for p in pos if p.get("open_date")]
    start = min([start, *opens])
    prices.preload(held, start)
    boards = list(account.get("boards") or ["MAIN", "CHINEXT", "STAR", "BSE"])
    meta = {"as_of": str(d.date()), "requested_as_of": str(d0.date()), "next_session": None if nxt is None else str(nxt.date()),
            "prices": prices.source, "config_version": cfg.get("version"), "style": cfg.get("style")}

    # ---------------------------------------------------------------- 评分与风险
    cs = deps.scores.cross_section(d) if deps.scores is not None else None
    meta["scores"] = dict(cs.attrs) if cs is not None else {"status": "missing", "reason": "评分提供者没有 as_of 附近的评分"}
    if cs is None:
        notes.append("没有评分（换股 / 加仓规则会显示数据不足）")
    uni, uni_desc = deps.universe_fn(d, cs.attrs.get("score_date") if cs is not None else None)
    meta["candidate_universe"] = {"source": uni_desc, "n": len(uni)}
    risk = pv.risk_cross_section(prices, d, list(dict.fromkeys(uni + held)), cfg["scores"])
    vcut, bcut = pv.tercile_cuts(risk["vol"].reindex(uni)), pv.tercile_cuts(risk["beta"].reindex(uni))
    meta["risk_buckets"] = {"vol_cuts": vcut, "beta_cuts": bcut, "definition": "候选池截面三分位：0 低 / 1 中 / 2 高"}
    cards = deps.risk_cards_fn(d)
    st, st_src = deps.st_fn(d)
    meta["st_source"] = st_src
    tiers_cfg = cfg["costs"]
    costs = CostModel.from_config(tiers_cfg)

    def info(t: str) -> ScoreInfo:
        r = risk.loc[t] if t in risk.index else None
        vol = None if r is None or not r["vol"] == r["vol"] else float(r["vol"])
        beta = None if r is None or not r["beta"] == r["beta"] else float(r["beta"])
        s = cs.loc[t] if cs is not None and t in cs.index else None
        lc = prices.last_close(t, d)
        ids = [cs.attrs["evidence_id"]] if s is not None else []
        if cards is not None and t in cards.index:
            ids.append(str(cards.at[t, "evidence_id"]))
        return ScoreInfo(t, None if s is None else float(s["pct"]), None if s is None else float(s["score"]),
                         cs.attrs.get("score_date") if s is not None else None, cs.attrs.get("source", "") if cs is not None else "",
                         True, vol, beta, pv.bucket(vol, vcut), pv.bucket(beta, bcut), board_of(t), ref.name(t),
                         None if lc is None or lc[1] < d else lc[0], evidence_ids=ids)

    # ---------------------------------------------------------------- 候选
    p7, p6 = cfg["rules"]["R7_alpha_swap"], cfg["rules"]["R6_event_veto"]
    cands: list[ScoreInfo] = []
    if cs is not None:
        pool = cs.reindex([t for t in uni if t in cs.index and t not in held]).sort_values("pct", ascending=False)
        per_cell = int(p7["candidate_per_cell"])
        cells: dict = {}
        for t in pool.index:
            c = info(t)
            why = []
            if c.board not in boards:
                why.append("账户没开通该板块")
            if st is not None and t in st:
                why.append("ST")
            if c.close is None:
                why.append("as_of 没有 K 线（停牌）")
            ld = ref.stocks.at[t, "list_date"] if t in ref.stocks.index else None
            if ld is None or not ld == ld or ref.td_between(ld, d) < int(p7["min_listed_td"]):
                why.append(f"上市不足 {p7['min_listed_td']} 个交易日")
            if c.vol_bucket is None or c.beta_bucket is None:
                why.append("波动 / beta 分档缺失")
            if why:
                continue
            k = (c.vol_bucket, c.beta_bucket)
            if len(cells.setdefault(k, [])) < per_cell:
                cells[k].append(c)
            if all(len(v) >= per_cell for v in cells.values()) and len(cells) == 9:
                break
        cands = [c for v in cells.values() for c in v]
    lim = deps.limits_fn(d, list(dict.fromkeys(held + [c.ticker for c in cands])))
    meta["limits_source"] = lim.attrs.get("source", "stk_limit 不可用，按 sim_account 规则计算")
    for c in cands:
        if c.ticker in lim.index and c.close is not None and c.close >= float(lim.at[c.ticker, "up_limit"]) - 1e-9:
            c.eligible, c.why_not = False, ["收盘封涨停，下一交易日可能买不进"]

    # ---------------------------------------------------------------- 事件
    lb = ref.shift_td(d, -int(p6["lookback_td"])) or d
    ue = ref.shift_td(d, int(p6["unlock_window_td"])) or d
    ev, ev_src = ({}, {"all": "missing: 没有事件来源"}) if deps.events is None else deps.events.scan(
        held + [c.ticker for c in cands], d, lb, ue)
    meta["event_sources"] = ev_src
    if p7.get("exclude_major_events", True):
        for c in cands:
            bad = [e for e in ev.get(c.ticker, []) if pd.Timestamp(e.date) <= d and (e.kind == "unlock" or pd.Timestamp(e.date) >= lb)
                   and classify_event(e, p6) in ("veto", "moderate")]
            if bad:
                c.eligible = False
                c.why_not.append("窗口内有负面事件：" + "；".join(e.summary for e in bad[:2]))
    slip = slippage_bp(prices.m, d, list(dict.fromkeys(held + [c.ticker for c in cands])), costs.tiers,
                       int(tiers_cfg["slippage"]["amihud_window"]))
    for c in cands:
        c.slip_bp = slip[c.ticker]["bp"]
    meta["candidates"] = {"n": len(cands), "n_eligible": sum(c.eligible for c in cands), "per_cell": int(p7["candidate_per_cell"])}

    # ---------------------------------------------------------------- 态势、映射、账户
    rg = deps.regime.regime(d) if deps.regime is not None else None
    meta["regime"] = None if rg is None else {"label": rg.label, "source": rg.source, "interim": rg.interim}
    em = deps.expected_fn(d)
    meta["expected_map"] = None if em is None else {"evidence_id": em.evidence_id, "n_dates": int(len(em.wide))}
    if em is None:
        notes.append("没有可用的评分 → 历史超额映射（python -m quantmind.v2.exits.expected build），换股规则只说明不建议")
    infos = {t: info(t) for t in held}
    hold_rows = []
    for p in pos:
        hi = infos[p["ticker"]]
        b = float(cards.at[p["ticker"], "beta_252"]) if cards is not None and p["ticker"] in cards.index and \
            cards.at[p["ticker"], "beta_252"] == cards.at[p["ticker"], "beta_252"] else hi.beta
        hold_rows.append({"ticker": p["ticker"], "market_value": p.get("market_value"), "beta": b, "beta_bucket": hi.beta_bucket})
    acct = {"capital": account.get("capital"), "boards": boards, "style": account.get("style_preference"),
            "total_mv": valuation["summary"].get("market_value"), "holdings": hold_rows}
    bcode = cfg["rules"]["R5_time_stop"]["benchmark"]
    bench = prices.index_close(bcode)
    out = []
    for p in pos:
        t = p["ticker"]
        b = _bars(prices, t, start, d)
        c_notes = list(notes)
        if b.empty:
            c_notes.append("价格面板里没有这只股票 as_of 之前的行情")
        dl = float(lim.at[t, "down_limit"]) if t in lim.index else None
        ul = float(lim.at[t, "up_limit"]) if t in lim.index else None
        out.append(RuleContext(
            ticker=t, as_of=d, position=p, bars=b, trading_days=ref.trading_days, name=p.get("name") or ref.name(t),
            board=board_of(t), next_session=nxt, is_st=None if st is None else t in st, limit_down=dl, limit_up=ul,
            limit_source=lim.attrs.get("source", "") if t in lim.index else "", benchmark=bench, benchmark_code=bcode,
            score=infos[t] if infos[t].pct is not None else None, candidates=cands, events=ev.get(t, []), event_sources=ev_src,
            regime=rg, account=acct, costs=costs, slip_bp=slip.get(t, {}).get("bp"), expected=em, notes=c_notes))
    meta["notes"] = notes
    return out, meta
