"""quantmind.v2.postmarket.review — 盘后复盘（D2）：市场回顾、持仓盈亏归因、昨日建议对错、赛马排名、各维 / 各 Agent 命中率、明日观察.

- 只用 d 当天收盘及以前可得的数据；每个数字带来源字段或证据编号；缺数据写"—"和原因（status = missing / reason）。
- 个人持仓只在本机使用：只读打开本机持仓库，不调用任何外部模型，不写日志、不落盘；没有账户参数时只给公开部分。
- 昨日建议：前一交易日（以及第 h 个交易日之前）的 B4 持仓诊断与 D1 盘前计划都不落盘，按决策日当时的收盘数据重算
  （quantmind.v2.exits.diagnose / quantmind.v2.premarket.build；两者都时点正确），输出里标 recomputed = true 并写明
  "不是当时页面上实际展示的那一版"；D1 只评价精选候选（持仓操作清单就是 B4，不重复计数）；另评价正式日报的委托。
  用 api_analytics.forward 评价（/api/forward 同口径）。严格回看（持久化每天的诊断）见 docs/v2/postmarket.md 的设计说明，未实现。
- 赛马只读 G3 的产物（arena 接口的 leaderboard），只展示、不切换任何规则。
命令行（本机）：PYTHONPATH=. python -m quantmind.v2.postmarket.review --date 2026-10-23 [--account 名称]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import yaml

from quantmind.common import nodump
from quantmind.line_a.sim_account import board_of
from quantmind.v2.exits.schema import clean
from quantmind.v2.postmarket import evaluate as ev
from quantmind.v2.postmarket import market as mk
from quantmind.v2.postmarket.attribution import day_attribution, pillar_grouper, style_grouper
from quantmind.v2.research_root import pick

CFG_PATH = Path(__file__).with_name("postmarket.yaml")
OUT = Path("/home/lenovo/projects/quantmind/data/line_a_v2")
LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
BOARD_CN = {"MAIN": "主板", "CHINEXT": "创业板", "STAR": "科创板", "BSE": "北交所"}


def load_cfg(path: Path = CFG_PATH) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _missing(reason: str) -> dict:
    return {"status": "missing", "reason": reason}


RECOMPUTED = {"recomputed": True, "recomputed_note": "按决策日当时的收盘数据重算，不是当时页面上实际展示的那一版"
              "（诊断 / 计划不落盘；B4 与 D1 都是时点正确的，但之后改过账本、补过数据时结果会不同）"}


# ---------------------------------------------------------------------------- 默认数据源
def default_scores(d) -> tuple[pd.DataFrame | None, str | None]:
    """d 当天或之前最近一份四维评分（研究池）。"""
    from quantmind.v2.pillars.score import load_scores, scores_dir
    days = sorted(p.stem for p in scores_dir().glob("2*.parquet") if not p.name.endswith(".veto.parquet")
                  and p.stem <= str(pd.Timestamp(d).date()))
    if not days:
        return None, None
    sc, _ = load_scores(days[-1])
    return (sc.set_index("ticker") if "ticker" in sc.columns else sc), days[-1]


def default_arena() -> dict:
    from fastapi import HTTPException

    from quantmind.v2.api.arena import leaderboard
    try:
        return leaderboard(batch="latest", aum=None)
    except HTTPException as e:
        return _missing(str(e.detail))


def default_f7(d) -> pd.DataFrame | None:
    """当天研究的 F7 声明核对。读哪个根见 quantmind.v2.research_root：先 data/line_a_v2，后 Claude 临时研究的根
    （只对 2026-11-11 及以后的日期）；来自后者时 attrs["root"] 写根的名字。"""
    pk = pick(str(pd.Timestamp(d).date()), "f7_claims.parquet", OUT)
    if pk.path is None:
        return None
    f7 = pd.read_parquet(pk.path, columns=["ticker", "ref", "check"])
    if not pk.is_primary:
        f7.attrs["root"] = pk.root.name
    return f7


def default_formal(d) -> dict | None:
    p = OUT / "formal" / str(pd.Timestamp(d).date()) / "report.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def default_premarket(d) -> dict:
    """D1 盘前计划不落盘：按 d 当时的数据用 D1 的生成器重算（只要公开部分：不传账户，持仓操作清单就是 B4，已单独评价）。"""
    from quantmind.v2.premarket.build import build_plan, load_inputs
    try:
        inp = load_inputs(str(pd.Timestamp(d).date()))
    except FileNotFoundError as e:
        return {"_missing": f"D1 输入不全：{e}"}
    if inp.scores is None and inp.regime is None:
        return {"_missing": f"{pd.Timestamp(d).date()} 既没有态势标注也没有四维评分，D1 生成不了计划：" + "；".join(inp.notes)}
    return build_plan(inp)


def default_diagnose(store, account, d):
    from quantmind.v2.exits.diagnose import diagnose_account
    return diagnose_account(store, account, d)


@dataclass
class PMDeps:
    cfg: dict
    ref: object                                                      # holdings.refdata.RefData
    forward_fn: Callable | None = None                               # api_analytics.forward(tickers, d, horizons, pool=None)
    index_closes_fn: Callable = mk.lake_index_closes
    m_market_fn: Callable = mk.run_m_market
    f1_fn: Callable = mk.run_f1
    regime_fn: Callable = mk.regime
    scores_fn: Callable = default_scores
    arena_fn: Callable = default_arena
    redteam_fn: Callable | None = None
    f7_fn: Callable = default_f7
    formal_fn: Callable = default_formal
    premarket_fn: Callable | None = None
    store_fn: Callable | None = None                                 # () → HoldingsStore | None（只读打开）
    diagnose_fn: Callable = default_diagnose
    prices_fn: Callable | None = None
    lake: Path = LAKE
    notes: list = field(default_factory=list)
    fingerprint_fn: Callable | None = None                           # () → 输入文件指纹；None = 整页不缓存（注入数据源的测试）

    def forward(self, tickers, d, horizons, pool=None):
        if self.forward_fn is None:
            from quantmind.line_a.api_analytics import forward
            return forward(list(tickers), str(pd.Timestamp(d).date()), horizons=tuple(horizons), pool=pool)
        return self.forward_fn(list(tickers), str(pd.Timestamp(d).date()), tuple(horizons), pool)

    def prices(self):
        if self.prices_fn is None:
            from quantmind.v2.holdings.prices import market_prices
            return market_prices()
        return self.prices_fn()

    def premarket(self, d):
        return (self.premarket_fn or default_premarket)(d)

    def redteam(self, d, source, horizon):
        if self.redteam_fn is None:
            from quantmind.line_a.api_analytics import redteam
            return redteam(str(pd.Timestamp(d).date()), source=source, horizon=horizon)
        return self.redteam_fn(d, source, horizon)


def _trading_day(ref, d) -> pd.Timestamp:
    d = pd.Timestamp(d).normalize()
    return ref.prev_trading_day(d) if not ref.is_trading_day(d) else d


# ---------------------------------------------------------------------------- 各部分
def market_section(deps: PMDeps, d) -> dict:
    d = _trading_day(deps.ref, d)
    c = deps.cfg["market"]
    closes = deps.index_closes_fn(list(c["indices"]))
    return {"date": str(d.date()), "indices": mk.index_moves(closes, c["indices"], d, int(c["lookback_td"])),
            "breadth": mk.breadth(deps.m_market_fn(d), d), "limits": mk.limits(deps.f1_fn(d), d), "regime": deps.regime_fn(d)}


def attribution_section(deps: PMDeps, account: str, d) -> dict:
    ref = deps.ref
    d = _trading_day(ref, d)
    prev = ref.prev_trading_day(d - pd.Timedelta(days=1))
    store = deps.store_fn() if deps.store_fn else None
    if store is None:
        return _missing("本机持仓库尚未创建（还没有新建过账户）")
    try:
        txns = store.txns_by_ticker(account)
    except KeyError as e:
        return _missing(str(e.args[0] if e.args else e))
    prices = deps.prices()
    sc, sdate = deps.scores_fn(prev)
    a = deps.cfg["attribution"]
    from quantmind.v2.exits.config import load_config
    from quantmind.v2.exits.providers import risk_cross_section, tercile_cuts
    pool = list(sc.index[sc["in_pool"]]) if sc is not None and "in_pool" in sc else []
    held = list(txns)
    vol = pd.Series(dtype=float)
    cuts = None
    if pool:
        p = dict(load_config()["scores"]) | {"vol_window": int(a["style_window"])}
        rc = risk_cross_section(prices, prev, list(dict.fromkeys(pool + held)), p)
        vol, cuts = rc["vol"], tercile_cuts(rc["vol"].reindex(pool))
    groupers = {"by_pillar": pillar_grouper(sc, int(a["pillar_buckets"]), sdate), "by_style": style_grouper(vol, cuts),
                "by_board": lambda t: BOARD_CN.get(board_of(t), board_of(t))}
    out = day_attribution(txns, d, prev, prices, ref, groupers=groupers)
    out["pillar_score_date"] = sdate
    out["style_definition"] = f"{a['style_window']} 日年化波动在研究池截面（{prev.date()}）的三分位" if cuts else None
    out["local_only"] = True
    return out


def _diag_items(res: dict) -> list[dict]:
    return [{"ticker": h["ticker"], "action": h["action"], "candidate": (h.get("swap") or {}).get("candidate")}
            for h in res["holdings"]]


def suggestions_section(deps: PMDeps, account: str | None, d) -> dict:
    ref, sc = deps.ref, deps.cfg["suggestions"]
    d = _trading_day(ref, d)
    min_n = int(sc["min_n_for_rate"])
    out = {"date": str(d.date()), "convention": "与 /api/forward 同口径：T 日收盘出建议，T+1 开盘复权买入，第 h 个交易日收盘；"
           "超额 = 个股 − 研究池等权", "rules": {"卖出类": "之后跑输研究池（超额 < 0）算对", "持有 / 加仓": "之后不跑输算对",
                                         "换股": "候选超额 − 持仓超额 > 0 算对", "正式委托": "buy 超额 > 0、sell 超额 < 0 算对"},
           "disclaimer": ev.DISCLAIMER, "by_horizon": []}
    store = deps.store_fn() if deps.store_fn and account else None
    for h in sc["horizons"]:
        h = int(h)
        dh = ref.shift_td(d, -h)
        blk: dict = {"horizon_td": h, "decided": None if dh is None else str(dh.date())}
        if dh is None:
            out["by_horizon"].append(blk | _missing("交易日历不够"))
            continue
        # 本机持仓诊断（按 dh 收盘数据重算）
        if account:
            if store is None:
                blk["holdings"] = _missing("本机持仓库尚未创建")
            else:
                try:
                    items = _diag_items(deps.diagnose_fn(store, account, dh))
                    tk = {i["ticker"] for i in items} | {i["candidate"] for i in items if i.get("candidate")}
                    blk["holdings"] = ev.evaluate_actions(items, deps.forward(sorted(tk), dh, (h,)), h, min_n,
                                                          "B4 持仓诊断") | {"local_only": True} | RECOMPUTED
                except KeyError as e:
                    blk["holdings"] = _missing(str(e.args[0] if e.args else e))
        # D1 盘前计划：不落盘，按当时数据重算；只评价精选候选（买入建议）。持仓操作清单照搬 B4，已在上面评价，不重复计数
        pm = deps.premarket(dh) or {"_missing": "D1 没有返回计划"}
        rows = (pm.get("candidates") or {}).get("rows") or []
        if pm.get("_missing"):
            blk["premarket"] = _missing(pm["_missing"]) | RECOMPUTED
        elif not rows:
            blk["premarket"] = _missing("D1 计划里没有精选候选：" + str((pm.get("candidates") or {}).get("reason") or "—")) | RECOMPUTED
        else:
            orders = [{"side": "buy", "ticker": r["ticker"], "rank": r.get("rank")} for r in rows]
            blk["premarket"] = ev.evaluate_orders(orders, deps.forward(sorted({o["ticker"] for o in orders}), dh, (h,)), h, min_n) \
                | {"source": f"D1 盘前计划的精选候选（{pm.get('version')}）", "rule": "候选当作买入建议：之后超额 > 0 算对"} | RECOMPUTED
        rep = deps.formal_fn(dh)
        orders = [o for t in (rep or {}).get("tiers", {}).values() for o in t.get("orders_next_open", [])]
        orders = list({(o["side"], o["ticker"]): o for o in orders}.values())
        blk["formal"] = ev.evaluate_orders(orders, deps.forward(sorted({o["ticker"] for o in orders}), dh, (h,)), h, min_n) \
            if orders else _missing("这一天没有正式日报委托" if rep else "这一天没有正式日报")
        out["by_horizon"].append(blk)
    return out


def hitrates_section(deps: PMDeps, d) -> dict:
    ref, c = deps.ref, deps.cfg["hitrates"]
    d = _trading_day(ref, d)
    h, min_n = int(c["horizon_td"]), int(c["min_n_for_rate"])
    dh = ref.shift_td(d, -h)
    out = {"date": str(d.date()), "decided": None if dh is None else str(dh.date()), "horizon_td": h, "disclaimer": ev.DISCLAIMER}
    sc, sdate = deps.scores_fn(dh)
    if sc is None or sdate != str(dh.date()):
        out["pillars"] = _missing(f"{dh.date()} 没有四维评分文件（评分不是每天都有）。只用决策日当天的评分、不往前找最近一份："
                                  f"命中率要和 {h} 日持有期的起点对齐，换成更早的评分会把持有期拉长、口径就变了"
                                  if dh is not None else "交易日历不够") | {"nearest_earlier_score_date": sdate}
    else:
        pool = list(sc.index[sc["in_pool"]]) if "in_pool" in sc else list(sc.index)
        fw = deps.forward(pool, dh, (h,), pool)
        out["pillars"] = {"score_date": sdate, "rows": ev.pillar_hits(sc, fw, h, int(c["top_bucket"]), min_n),
                          "definition": f"各维分数前 1/{c['top_bucket']} 的股票，{h} 日超额（对研究池等权）> 0 的比例"}
    try:
        rt = deps.redteam(dh, c["redteam_source"], h)
        out["agents"] = {"source": "api_analytics.redteam（红队规则：大脑标记、旁路重大事件、风险卡）",
                         "rules": {k: ev.rate(int(round((v.get("share_below_0") or 0) * v["n"])), v["n"], min_n) | {"mean_excess": v["mean"]}
                                   for k, v in rt["by_rule"].items()},
                         "definition": "命中 = 被标记的股票之后跑输研究池（超额 < 0）", "missing_inputs": rt.get("missing_inputs")}
    except FileNotFoundError as e:
        out["agents"] = _missing(f"{dh.date()} 没有每日运行：{e}")
    f7 = deps.f7_fn(d)
    out["f7_by_role"] = ev.f7_rates(f7, min_n)
    if f7 is not None and f7.attrs.get("root"):          # 不是主根的研究（Claude 临时研究）：标明来源根
        out["f7_root"] = f7.attrs["root"]
    return out


def arena_section(deps: PMDeps) -> dict:
    lb = deps.arena_fn()
    return {"leaderboard": lb, "note": "G3 赛马的近期排名，只作展示，不自动切换任何正式规则"}


def watch_section(deps: PMDeps, account: str | None, d) -> dict:
    ref, w = deps.ref, deps.cfg["watch"]
    d = _trading_day(ref, d)
    nxt = ref.next_trading_day(d)
    end = ref.shift_td(d, int(w["ahead_td"])) or nxt
    out = {"date": str(d.date()), "next_session": None if nxt is None else str(nxt.date()), "window_end": str(end.date()),
           "regime": deps.regime_fn(d)}
    store = deps.store_fn() if deps.store_fn and account else None
    if not account:
        return out | {"holdings": _missing("没有指定本机账户，只给公开部分")}
    if store is None:
        return out | {"holdings": _missing("本机持仓库尚未创建")}
    try:
        res = deps.diagnose_fn(store, account, d)
    except KeyError as e:
        return out | {"holdings": _missing(str(e.args[0] if e.args else e))}
    held = [h["ticker"] for h in res["holdings"]]
    items = []
    for h in res["holdings"]:
        p, lv = h["position"], h["price_levels"]
        if h["action"] != "坚定持有":
            items.append({"ticker": h["ticker"], "kind": "action", "text": f"今日诊断：{h['action']}（{', '.join(h['triggered_rules'])}）"})
        if lv.get("stop") and p.get("close") and p["close"] <= lv["stop"] * (1 + float(w["near_stop_pct"])):
            below = p["close"] <= lv["stop"]
            items.append({"ticker": h["ticker"], "kind": "below_stop" if below else "near_stop",
                          "text": (f"收盘 {p['close']:.2f} 已低于止损价 {lv['stop']:.2f}" if below else
                                   f"收盘 {p['close']:.2f} 距止损价 {lv['stop']:.2f} 在 {w['near_stop_pct']:.0%} 以内"),
                          "evidence_ids": [f"holding:{h['ticker']}:{d.date()}"]})
    items += upcoming_events(deps.lake, held, d, end)
    return out | {"holdings": {"local_only": True, "items": items, "n_holdings": len(held)}}


def upcoming_events(lake: Path, tickers: list[str], d, end) -> list[dict]:
    """(d, end] 内已公告的解禁、除权除息、定期报告预约披露（公告日 ≤ d，时点正确）。"""
    if not tickers:
        return []
    lo, hi = pd.Timestamp(d).strftime("%Y%m%d"), pd.Timestamp(end).strftime("%Y%m%d")
    out = []

    def latest(api):
        fs = sorted((lake / "events").glob(f"{api}_2*.parquet"))
        return fs[-1] if fs else None
    p = latest("share_float")
    if p is not None:
        x = pd.read_parquet(p, columns=["ts_code", "ann_date", "float_date", "float_ratio"],
                            filters=[("ts_code", "in", tickers), ("float_date", ">", lo), ("float_date", "<=", hi)])
        for t, g in x[x["ann_date"].astype(str).str[:8] <= lo].groupby("ts_code"):
            out.append({"ticker": t, "kind": "unlock", "date": str(g["float_date"].min()),
                        "text": f"{g['float_date'].min()} 起解禁合计 {pd.to_numeric(g['float_ratio'], errors='coerce').sum():.2f}%",
                        "evidence_ids": [f"tushare:share_float:{t}:{lo}:to{hi}"]})
    p = latest("dividend")
    if p is not None:
        x = pd.read_parquet(p, columns=["ts_code", "end_date", "ann_date", "div_proc", "ex_date", "cash_div_tax", "stk_div"],
                            filters=[("ts_code", "in", tickers), ("ex_date", ">", lo), ("ex_date", "<=", hi)])
        for r in x[x["ann_date"].astype(str).str[:8] <= lo].drop_duplicates(["ts_code", "ex_date"]).itertuples():
            out.append({"ticker": r.ts_code, "kind": "ex_dividend", "date": r.ex_date,
                        "text": f"{r.ex_date} 除权除息（每股税前 {r.cash_div_tax} 元、送转 {r.stk_div}；{r.div_proc}）",
                        "evidence_ids": [f"tushare:dividend:{r.ts_code}:{r.end_date}:{r.ex_date}"]})
    p = latest("disclosure_date")
    if p is not None:
        x = pd.read_parquet(p, columns=["ts_code", "ann_date", "end_date", "pre_date", "actual_date"],
                            filters=[("ts_code", "in", tickers), ("pre_date", ">", lo), ("pre_date", "<=", hi)])
        for r in x[x["ann_date"].astype(str).str[:8] <= lo].drop_duplicates(["ts_code", "end_date"]).itertuples():
            out.append({"ticker": r.ts_code, "kind": "disclosure", "date": r.pre_date,
                        "text": f"{r.pre_date} 预约披露 {r.end_date} 定期报告",
                        "evidence_ids": [f"tushare:disclosure_date:{r.ts_code}:{r.end_date}"]})
    return out


def full_review(deps: PMDeps, d, account: str | None = None) -> dict:
    d = _trading_day(deps.ref, d)
    res = {"date": str(d.date()), "config_version": deps.cfg.get("version"), "market": market_section(deps, d),
           "suggestions": suggestions_section(deps, account, d), "arena": arena_section(deps),
           "hitrates": hitrates_section(deps, d), "watch": watch_section(deps, account, d),
           "privacy": "个人持仓只在本机计算，不调用任何外部模型，不写日志、不落盘", "disclaimer": ev.DISCLAIMER}
    res["attribution"] = attribution_section(deps, account, d) if account else _missing("没有指定本机账户")
    return clean(res)


def default_deps() -> PMDeps:
    """真实数据源。load_refdata 按数据湖文件指纹缓存（refdata._load 的 lru_cache），这里每次构造只是一个轻量包装；
    整页结果按 (交易日, 账户, 输入文件指纹) 缓存（cache.py，U14）。"""
    from quantmind.v2.holdings.refdata import load_refdata
    from quantmind.v2.holdings.store import HoldingsStore, db_path
    from quantmind.v2.postmarket.cache import input_stamp
    return PMDeps(cfg=load_cfg(), ref=load_refdata(), store_fn=HoldingsStore.open_existing,
                  fingerprint_fn=lambda: input_stamp(db_path()))


def main(argv=None) -> None:
    nodump.harden("postmarket.review")  # 最先做：关掉内存转储；失败只警告（docs/v2/nodump_desktop_api.md 第 3 节）
    ap = argparse.ArgumentParser(description="盘后复盘（只在本机运行；持仓不外发）")
    ap.add_argument("--date", required=True)
    ap.add_argument("--account", default=None)
    a = ap.parse_args(argv)
    sys.stdout.write(json.dumps(full_review(default_deps(), a.date, a.account), ensure_ascii=False, indent=1, default=str) + "\n")


if __name__ == "__main__":
    main()
