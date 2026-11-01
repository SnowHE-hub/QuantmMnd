"""quantmind.v2.assistant.tools — 给外部模型用的只读工具：只有公开数据，没有任何持仓工具.

每个工具只接受本次提问允许的股票代码（问题里写明的，最多 3 只），只返回 as_of 当天或之前可得的数据，
每条记录带证据编号 evidence_id 和字段单位 _units（F7 校验器据此核对回答里的数字）：
- financials / forecasts / audit_pledge / announcements / event_chains：复用 quantmind.line_a.harness.tools_data.DataTools
  （财报按公告日、公告按发布时间；证据编号 tushare:<表>:…、cninfo:ann:…、chain:…）；
- risk_card：每日运行的 f5c 风险卡（calc:risk_card:<代码>:<日期>），比例字段换成 %；
- market_snapshot：价格面板（未复权收盘 + 复权收益），calc:market:<代码>:<日期>；
- pillar_scores：Alpha 的四维评分（quantmind.v2.api.pillars.pillars_ticker 同一份文件），calc:pillars:<版本>:<代码>:<日期>；
- market_regime：Alpha 的市场态势（regime_day），calc:regime:<文件>:<日期>。
个人持仓不在这里：持仓诊断只在本机运行（local.py），结果由本机代码拼进回答，不进模型的上下文。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from quantmind.line_a.harness.loop import Tool

LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
_T = {"type": "string", "description": "股票代码，例如 600519.SH；只能是本次提问允许的代码"}


def _num(v):
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return float(v) if np.isfinite(v) else None
    return v


@dataclass
class Sources:
    """数据来源（测试里替换成合成的）。as_of 是 YYYY-MM-DD。"""
    as_of: str
    lake: Path = LAKE
    data_tools: object | None = None                         # DataTools 兼容对象
    prices_fn: Callable | None = None                        # () -> WidePrices
    risk_cards_fn: Callable | None = None                    # as_of -> DataFrame | None（index = ticker）
    pillars_fn: Callable | None = None                       # (ticker, as_of) -> dict
    regime_fn: Callable | None = None                        # as_of -> dict
    versions: object | None = None                           # versions.Versions（U2）；None：真实数据湖用 lake_pit，替身数据源不用
    notes: list[str] = field(default_factory=list)

    def dt(self):
        if self.data_tools is None:
            from quantmind.line_a.harness.tools_data import DataTools
            self.data_tools = DataTools(lake=self.lake, as_of=self.as_of.replace("-", ""))
        return self.data_tools

    def vs(self):
        """真实 DataTools（读数据湖）配 lake_pit 版本；测试替身配 NoVersions（只按证据包内部的公告日取代）。"""
        if self.versions is None:
            from quantmind.line_a.harness.tools_data import DataTools
            from quantmind.v2.assistant.versions import NoVersions, Versions
            real = self.data_tools is None or isinstance(self.data_tools, DataTools)
            self.versions = Versions(lake=self.lake) if real else NoVersions()
        return self.versions


# ---------------------------------------------------------------------------- 本模块自己算的三类记录
def market_snapshot(prices, ticker: str, as_of: str) -> dict:
    """最近收盘（未复权）、5 / 20 / 60 / 250 日复权涨跌幅、250 日最高最低收盘（复权到最近一天）、20 日均量比。"""
    from quantmind.v2.holdings.prices import qfq
    h = prices.history(ticker, pd.Timestamp(as_of) - pd.Timedelta(days=420), as_of)
    b = qfq(h, as_of)
    if b.empty:
        return {"ticker": ticker, "as_of": as_of, "error": "价格面板里没有这只股票 as_of 之前的行情"}
    c = b["close"]
    d = b.index[-1]

    def ret(n):
        return round((float(c.iloc[-1]) / float(c.iloc[-1 - n]) - 1) * 100, 4) if len(c) > n else None
    w = c.tail(250)
    vr = float(b["vol"].iloc[-1] / b["vol"].iloc[-21:-1].mean()) if len(b) > 21 and b["vol"].iloc[-21:-1].mean() > 0 else None
    rec = {"evidence_id": f"calc:market:{ticker}:{d.date()}", "ticker": ticker, "trade_date": str(d.date()),
           "close": float(b["raw_close"].iloc[-1]), "ret_5d": ret(5), "ret_20d": ret(20), "ret_60d": ret(60), "ret_250d": ret(250),
           "high_250d": round(float(w.max()), 4), "low_250d": round(float(w.min()), 4),
           "volume_ratio_20d": round(vr, 4) if vr is not None else None, "n_bars": int(len(b)),
           "_units": {"close": "元", "ret_5d": "%", "ret_20d": "%", "ret_60d": "%", "ret_250d": "%", "high_250d": "元",
                      "low_250d": "元", "volume_ratio_20d": "倍"},
           "_note": "收益按复权价；最高最低价为复权到最近交易日的收盘价；行情按收盘后口径"}
    return {"ticker": ticker, "as_of": as_of, "stale": bool(d < pd.Timestamp(as_of)), "record": rec}


PCT_FIELDS = ("vol_60_ann", "mom_20", "mom_60", "mom_250", "har_next_day_vol_ann", "gap_p50_250", "gap_p95_250")


def risk_card(cards: pd.DataFrame | None, ticker: str, as_of: str) -> dict:
    if cards is None:
        return {"ticker": ticker, "as_of": as_of, "error": "当天没有 f5c 风险卡（每日运行没有这一步或没有运行）"}
    if ticker not in cards.index:
        return {"ticker": ticker, "as_of": as_of, "error": "这只股票不在当天的风险卡里（风险卡只覆盖候选与持仓）"}
    r = cards.loc[ticker]
    rec = {"evidence_id": str(r.get("evidence_id") or f"calc:risk_card:{ticker}:{as_of}"), "ticker": ticker,
           "beta_252": _num(r.get("beta_252")), "adv20_yuan": _num(r.get("adv20_yuan")),
           "limit_up_close_250": _num(r.get("limit_up_close_250")), "limit_down_close_250": _num(r.get("limit_down_close_250")),
           "industry_tushare": r.get("industry_tushare")}
    units = {"beta_252": "", "adv20_yuan": "元", "limit_up_close_250": "次", "limit_down_close_250": "次"}
    for f in PCT_FIELDS:
        v = _num(r.get(f))
        rec[f"{f}_pct"] = round(v * 100, 4) if v is not None else None
        units[f"{f}_pct"] = "%"
    rec["_units"] = units
    rec["_note"] = "f5c 风险卡（代码计算）；*_pct 字段是原比例 × 100"
    return {"ticker": ticker, "as_of": as_of, "record": rec}


def default_pillars(ticker: str, as_of: str) -> dict:
    from fastapi import HTTPException

    from quantmind.v2.api.pillars import pillars_ticker
    from quantmind.v2.pillars.score import scores_dir
    days = sorted(p.stem for p in scores_dir().glob("2*.parquet") if not p.name.endswith(".veto.parquet") and p.stem <= as_of)
    if not days:
        return {"ticker": ticker, "as_of": as_of, "error": "as_of 之前没有四维评分文件"}
    try:
        x = pillars_ticker(days[-1], ticker)
    except HTTPException as e:
        return {"ticker": ticker, "as_of": as_of, "error": str(e.detail)}
    rec = {"evidence_id": f"calc:pillars:{x['rule_version']}:{ticker}:{x['as_of']}", "ticker": ticker, "score_date": x["as_of"],
           "composite_eqw": x["composite_eqw"], "composite_label": x["composite_label"], "in_pool": x["in_pool"],
           "industry_sw_l1": x.get("industry_sw_l1"), "veto_hits": x["veto"]["hits"]}
    units = {"composite_eqw": "分"}
    for p, v in x["pillars"].items():
        rec[f"score_{p}"] = v["score"]
        rec[f"coverage_{p}"] = v["coverage"]
        rec[f"name_{p}"] = v["name"]
        units[f"score_{p}"] = "分"
    rec["_units"] = units
    rec["_note"] = "四维评分（Alpha，研究臂，未通过前瞻验证）；分数是截面百分位口径，以 composite_label 的说明为准"
    return {"ticker": ticker, "as_of": as_of, "record": rec}


def default_regime(as_of: str) -> dict:
    from fastapi import HTTPException

    from quantmind.v2.api.pillars import regime_day
    try:
        x = regime_day(as_of)
    except HTTPException as e:
        try:
            x = regime_day("latest")
            if x["date"] > as_of:
                return {"as_of": as_of, "error": str(e.detail)}
        except HTTPException:
            return {"as_of": as_of, "error": str(e.detail)}
    rec = {"evidence_id": f"calc:regime:{x['file']}:{x['date']}", "date": x["date"], "state": x["state"],
           "state_cn": x["state_cn"], "days_in_state": x["days_in_state"], "warmup": x["warmup"],
           "rule_hits": x["rule_hits"], "_units": {"days_in_state": "天"},
           "_note": "市场态势（Alpha，规则分类，研究臂）"}
    return {"as_of": as_of, "record": rec}


# ---------------------------------------------------------------------------- 工具清单
_SUP = {"type": "boolean", "description": "true 时也返回被更正 / 取代的旧版本（每条带 _version.superseded_by）；默认只给 as_of 当时的现值"}


ANN_PAGE = 40                    # 公告工具每页条数（原来写死的 limit=40）


def announcements_page(dt, t: str, lookback_days: int = 90, min_importance: str = "watch", offset: int = 0,
                       page: int = ANN_PAGE) -> dict:
    """公告分页（U19 G6，契约 v2）：按时间倒序，从第 offset 条起取一页；结果带 offset / next_offset，模型自己决定是否翻页。"""
    off = max(int(offset), 0)
    r = dt.list_announcements(t, lookback_days=min(int(lookback_days), 365), limit=off + page, min_importance=min_importance)
    rows = (r.get("announcements") or [])[off:off + page]
    total = int(r.get("total") or 0)
    nxt = off + len(rows) if off + len(rows) < total else None
    out = {**r, "announcements": rows, "offset": off, "next_offset": nxt, "truncated": nxt is not None}
    out["note"] = (f"这一页是第 {off + 1}–{off + len(rows)} 条，共 {total} 条；下一页用 offset={nxt}" if nxt is not None
                   else (f"共 {total} 条，已经是最后一页" if total else out.get("note", "")))
    return out


def build_tools(src: Sources, tickers: list[str], *, max_chars_per_call: int | None = None,
                max_chars_per_ask: int | None = None, include_superseded_default: bool = False,
                contract: bool = False) -> list[Tool]:
    """max_chars_per_call / max_chars_per_ask：证据预算（U2），单次工具结果与一次提问全部工具结果序列化后的字数上限；None 不限。
    include_superseded_default：模型没传 include_superseded 时用的默认值（问题在问预告 / 快报 / 修正 / 兑现时 engine 传 True，
    versions.wants_superseded；预登记 U2 第 2 轮 R2.1）。
    contract：工具契约 v2（U19 G6，默认关闭）。打开后公告工具多一个 offset 分页参数（改变发给模型的工具定义），
    关闭时工具清单与原来逐字节相同。"""
    from quantmind.v2.assistant.versions import version_financials, version_forecasts
    allowed = set(tickers)
    sup_schema = dict(_SUP, description=_SUP["description"] + ("；这次提问默认 true（问题在问预告 / 快报 / 修正 / 兑现）"
                                                               if include_superseded_default else ""))

    def sup(v) -> bool:
        return bool(include_superseded_default) if v is None else bool(v)

    def guard(fn):
        def inner(ticker: str, **kw):
            t = str(ticker).strip().upper()
            if t not in allowed:
                return {"error": f"{t} 不在本次提问允许的股票里：{sorted(allowed)}"}
            return fn(t, **kw)
        return inner

    def cards():
        if src.risk_cards_fn is None:
            from quantmind.v2.exits.providers import risk_cards
            return risk_cards(src.as_of)
        return src.risk_cards_fn(src.as_of)

    def prices():
        if src.prices_fn is None:
            from quantmind.v2.holdings.prices import market_prices
            return market_prices()
        return src.prices_fn()

    one = {"type": "object", "properties": {"ticker": _T}, "required": ["ticker"]}
    tools = [
        Tool("financials", "最近几期财报（利润表、资产负债表、现金流量表、财务指标），按公告日取；金额单位元，比率单位 %；"
                           "同一期有更正时只给 as_of 当时生效的一版（_version）",
             {"type": "object", "properties": {"ticker": _T, "periods": {"type": "integer", "minimum": 1, "maximum": 8},
                                               "include_superseded": sup_schema}, "required": ["ticker"]},
             guard(lambda t, periods=4, include_superseded=None: version_financials(
                 src.dt().financial_snapshot(t, periods=min(int(periods), 8)), t, src.as_of, src.vs(), sup(include_superseded)))),
        Tool("forecasts", "业绩预告与业绩快报（as_of 前 400 天）；被修正预告、快报或正式财报取代的默认不给数值",
             {"type": "object", "properties": {"ticker": _T, "include_superseded": sup_schema}, "required": ["ticker"]},
             guard(lambda t, include_superseded=None: version_forecasts(
                 src.dt().forecasts_and_express(t), t, src.as_of, src.vs(), sup(include_superseded)))),
        Tool("audit_pledge", "审计意见与股权质押", one, guard(lambda t: src.dt().audit_and_pledge(t))),
        Tool("announcements", "按时点列出公告标题（带分类、阶段、重要性）",
             {"type": "object", "properties": {"ticker": _T, "lookback_days": {"type": "integer", "minimum": 1, "maximum": 365},
                                               "min_importance": {"type": "string", "enum": ["routine", "watch", "major"]}},
              "required": ["ticker"]},
             guard(lambda t, lookback_days=90, min_importance="watch": src.dt().list_announcements(
                 t, lookback_days=min(int(lookback_days), 365), limit=40, min_importance=min_importance))),
        Tool("event_chains", "事件链：回购、增减持、重组等事项当前处于计划 / 实施 / 完成 / 终止哪一步", one,
             guard(lambda t: src.dt().event_chains(t))),
        Tool("risk_card", "当天的风险卡：beta、波动、动量、成交额、涨跌停次数", one, guard(lambda t: risk_card(cards(), t, src.as_of))),
        Tool("market_snapshot", "最近收盘价与 5 / 20 / 60 / 250 日涨跌幅、250 日高低点", one,
             guard(lambda t: market_snapshot(prices(), t, src.as_of))),
        Tool("pillar_scores", "四维评分（基本面、消息事件、资金情绪、量价）与事件否决", one,
             guard(lambda t: (src.pillars_fn or default_pillars)(t, src.as_of))),
        Tool("market_regime", "当天的市场态势（规则分类）", {"type": "object", "properties": {}},
             lambda: (src.regime_fn or default_regime)(src.as_of)),
    ]
    if contract:                                # U19 G6：公告工具加 offset 分页（原来 limit=40 写死、拿不到第 41 条以后）
        ann = next(t for t in tools if t.name == "announcements")
        ann.description = "按时点列出公告标题（带分类、阶段、重要性），按时间倒序，每页 40 条；用 offset 翻页（结果里的 next_offset）"
        ann.parameters = {"type": "object", "properties": {
            "ticker": _T,
            "lookback_days": {"type": "integer", "minimum": 1, "maximum": 365, "description": "往回看多少天（默认 90）"},
            "min_importance": {"type": "string", "enum": ["routine", "watch", "major"],
                               "description": "最低重要性（默认 watch；routine 包括全部公告）"},
            "offset": {"type": "integer", "minimum": 0, "description": "从第几条开始（0 起；上一页结果里的 next_offset）"}},
            "required": ["ticker"]}
        ann.fn = guard(lambda t, lookback_days=90, min_importance="watch", offset=0: announcements_page(
            src.dt(), t, lookback_days=lookback_days, min_importance=min_importance, offset=offset))
    # 时点过滤确实生效（U5）：每个工具的结果都检查可得时间不晚于 as_of，不通过就整份不返回
    from quantmind.v2.assistant.guards import pit_checked

    used = {"chars": 0}

    def budgeted(name, res):
        """证据预算（U2）：超出单次或整次上限时如实说明，不返回这份结果。"""
        if max_chars_per_call is None and max_chars_per_ask is None:
            return res
        import json
        n = len(json.dumps(res, ensure_ascii=False, default=str))
        if max_chars_per_call is not None and n > max_chars_per_call:
            return {"error": f"{name} 的结果有 {n} 字，超过单次证据上限 {max_chars_per_call} 字；请缩小范围（例如减少 periods）再取"}
        if max_chars_per_ask is not None and used["chars"] + n > max_chars_per_ask:
            return {"error": f"这次提问的证据预算 {max_chars_per_ask} 字已用 {used['chars']} 字，{name} 的结果（{n} 字）放不下；请用已有证据回答"}
        used["chars"] += n
        return res

    def pit(name, fn):
        return lambda **kw: budgeted(name, pit_checked(name, fn(**kw), src.as_of))
    for t in tools:
        t.fn = pit(t.name, t.fn)
    return tools
