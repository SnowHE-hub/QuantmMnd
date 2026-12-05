"""quantmind.v2.exits.diagnose — 每只持仓一个动作（Beta，V2 P2.2 B4）.

动作只取六个值：坚定持有 / 分批止盈 / 止损卖出 / 逻辑证伪清仓 / 弱转强加仓 / 换股调仓。
优先级（高 → 低）：逻辑证伪清仓（事件否决）> 止损卖出 > 分批止盈 > 换股调仓 > 弱转强加仓 > 坚定持有：
- 取触发规则里优先级最高的动作；同一动作有多条规则时，卖出比例取最大的；
- 止损 / 止盈类动作要求至少 diagnose.min_confirming_rules 条规则同时建议这个动作（"共识"风格为 2），
  硬止损（R1）和事件否决（R6 清仓）不受这个限制；不满足时降到下一个动作，并在 skipped 里写明；
- 弱转强加仓只在没有任何卖出类规则触发时才会被选中（优先级最低的非持有动作）；
- 没有规则触发 → 坚定持有，附最近的止损价、止盈价和数据不足的规则。
每个动作附触发规则、数值依据、价位（止损 / 止盈 / 过热区）、建议股数（按申报单位取整）、卖出可执行性（T+1、停牌、跌停）、
换股配对（最优候选与扣双边成本后的预期净增益下界）、证据编号。
评分提供者与态势规则是临时实现（interim），四维评分 / 态势模块交付后替换；所有阈值是待验证的研究臂。
命令行（只在本机，读本机 SQLite）：PYTHONPATH=. python -m quantmind.v2.exits.diagnose --account 名称 --date YYYY-MM-DD [--json]
"""
from __future__ import annotations

import argparse
import json
import sys

import pandas as pd

from quantmind.common import nodump
from quantmind.v2.exits.costs import round_sell_shares
from quantmind.v2.exits.rules import RULES, run_rule
from quantmind.v2.exits.schema import (
    ACTIONS,
    ADD,
    HOLD,
    SELL_ACTIONS,
    STOP,
    SWAP,
    TAKE_PROFIT,
    VETO,
    RuleContext,
    clean,
)

PRECEDENCE = (VETO, STOP, TAKE_PROFIT, SWAP, ADD, HOLD)
PRECEDENCE_DOC = "逻辑证伪清仓 > 止损卖出 > 分批止盈 > 换股调仓 > 弱转强加仓 > 坚定持有"
INTERIM_NOTICE = ("评分（F3 ENS 20 日 / T-030 样本外 ENS20）与市场态势（m_market 临时规则）是临时提供者，四维评分与态势模块交付后替换；"
                  "全部阈值是启发式研究臂，没有经过前瞻验证，正式评估在预登记的赛马里做。")


def run_rules(ctx: RuleContext, cfg: dict) -> list:
    return [run_rule(rid, ctx, cfg["rules"][rid]) for rid in RULES]


def _levels(results: list) -> dict:
    by = {r.rule_id: r for r in results}
    lv = {"stop": None, "take_profit": None, "sell_zone_low": None, "sell_zone_high": None}
    src = {}
    if "R1_atr_stop" in by and by["R1_atr_stop"].price_levels.get("stop") is not None:
        lv["stop"], src["stop"] = by["R1_atr_stop"].price_levels["stop"], "R1_atr_stop"
    if "R3b_tp_ladder" in by and by["R3b_tp_ladder"].price_levels.get("take_profit") is not None:
        lv["take_profit"], src["take_profit"] = by["R3b_tp_ladder"].price_levels["take_profit"], "R3b_tp_ladder"
    r4 = by.get("R4_overextension")
    if r4 is not None and r4.price_levels.get("sell_zone_low") is not None:
        lv["sell_zone_low"], lv["sell_zone_high"] = r4.price_levels["sell_zone_low"], r4.price_levels["sell_zone_high"]
        src["sell_zone"] = "R4_overextension"
    r3 = by.get("R3_drawdown_tp")
    if r3 is not None and r3.price_levels.get("trailing_take_profit") is not None:
        lv["trailing_take_profit"], src["trailing_take_profit"] = r3.price_levels["trailing_take_profit"], "R3_drawdown_tp"
    r2 = by.get("R2_ma_break")
    for k in ("ma20", "ma60"):
        if r2 is not None and r2.price_levels.get(k) is not None:
            lv[k] = r2.price_levels[k]
    lv["sources"] = src
    return lv


def combine(ctx: RuleContext, results: list, cfg: dict) -> dict:
    """规则结果 → 一个动作（按 PRECEDENCE），附价位、股数、成交估算与证据。"""
    need = int(cfg["diagnose"]["min_confirming_rules"])
    trig = [r for r in results if r.triggered and r.suggested_action in ACTIONS]
    skipped, chosen, rs = [], HOLD, []
    for act in PRECEDENCE[:-1]:
        cur = [r for r in trig if r.suggested_action == act]
        if not cur:
            continue
        if act in (STOP, TAKE_PROFIT) and not any(r.bypass_confirmation for r in cur) and len(cur) < need:
            skipped.append({"action": act, "rules": [r.rule_id for r in cur],
                            "why": f"只有 {len(cur)} 条规则建议{act}，{cfg.get('style') or '当前'}风格要求至少 {need} 条"})
            continue
        if act == ADD and any(r.suggested_action in SELL_ACTIONS for r in trig):
            continue
        chosen, rs = act, cur
        break
    pos = ctx.position
    close = float(ctx.bars["raw_close"].iloc[-1]) if not ctx.bars.empty else None
    out = {"ticker": ctx.ticker, "name": ctx.name, "board": ctx.board, "action": chosen,
           "precedence_rank": PRECEDENCE.index(chosen), "triggered_rules": [r.rule_id for r in rs],
           "all_triggered": [{"rule_id": r.rule_id, "action": r.suggested_action, "severity": r.severity} for r in trig],
           "skipped": skipped, "price_levels": _levels(results), "sell_fraction": None, "suggested_shares": None,
           "suggested_shares_note": None, "estimated_sell": None, "execution": None, "swap": None, "add": None,
           "reason": "；".join(f"[{r.rule_id}] {r.explanation}" for r in rs)}
    ids = []
    for r in rs:
        ids += r.evidence.get("evidence_ids", [])
    if chosen in SELL_ACTIONS:
        frac = max((r.sell_fraction or 0.0) for r in rs) if rs else 0.0
        held = float(pos.get("sellable_next_session") or pos["shares"])
        n, note = round_sell_shares(ctx.ticker, frac * held, held)
        out |= {"sell_fraction": frac, "suggested_shares": n, "suggested_shares_note": note,
                "execution": next((r.execution for r in rs if r.execution), None)}
        if ctx.costs is not None and close and n > 0:
            out["estimated_sell"] = ctx.costs.sell(n, close, ctx.next_session or ctx.as_of,
                                                   float(ctx.slip_bp if ctx.slip_bp is not None else ctx.costs.tiers.small_bp),
                                                   div_alloc=float(pos.get("dividends_alloc") or 0.0) * n / max(pos["shares"], 1e-9),
                                                   first_buy=pd.Timestamp(pos["first_buy"]) if pos.get("first_buy") else None)
            out["estimated_sell"]["note"] = "按 as_of 收盘价估算（含佣金、过户费、印花税、模拟冲击成本、红利税），实际成交价会不同"
    if chosen == SWAP:
        out["swap"] = next(r.extra.get("swap") for r in rs if r.extra.get("swap"))
    if chosen == ADD and ctx.costs is not None and close:
        r9 = rs[0]
        cash = float(r9.extra["add_fraction"]) * float(pos["shares"]) * close
        cap, mv = ctx.account.get("capital"), ctx.account.get("total_mv")
        if cap and mv is not None:
            cash = min(cash, max(float(cap) - float(mv), 0.0))
        b = ctx.costs.buy(cash, close, ctx.ticker, ctx.next_session or ctx.as_of,
                          float(ctx.slip_bp if ctx.slip_bp is not None else ctx.costs.tiers.small_bp))
        out["add"] = b | {"budget": cash, "note": r9.extra.get("note"),
                          "cap_note": "受账户本金减去持仓市值的限制" if cap else "账户没设本金，按现有股数的比例估算"}
        if b["shares"] <= 0:
            out["action"], out["reason"] = HOLD, out["reason"] + "；但预算买不起一个申报单位，改为坚定持有"
            out["precedence_rank"] = PRECEDENCE.index(HOLD)
    if out["action"] == HOLD:
        lv = out["price_levels"]
        bits = [f"止损价 {lv['stop']:.2f}（距 {close / lv['stop'] - 1:+.1%}）" if lv.get("stop") and close else None,
                f"下一档止盈 {lv['take_profit']:.2f}" if lv.get("take_profit") else None]
        nd = [r.rule_id for r in results if r.status == "insufficient_data"]
        out["reason"] = (out["reason"] + "；" if out["reason"] else "") + "没有规则触发" + (
            "；" + "、".join(b for b in bits if b) if any(bits) else "") + (f"；数据不足的规则：{', '.join(nd)}" if nd else "")
    for r in results:
        if r.rule_id in out["triggered_rules"]:
            continue
        ids += [i for i in r.evidence.get("evidence_ids", []) if r.triggered]
    out["evidence_ids"] = list(dict.fromkeys(ids + [f"holding:{ctx.ticker}:{ctx.as_of.date()}"]))
    s = ctx.score
    out["score"] = None if s is None else {"pct": s.pct, "score_date": s.score_date, "source": s.source, "interim": s.interim,
                                           "vol_bucket": s.vol_bucket, "beta_bucket": s.beta_bucket}
    out["position"] = {k: pos.get(k) for k in ("shares", "sellable_today", "sellable_next_session", "avg_cost", "diluted_cost",
                                               "close", "close_date", "market_value", "unrealized_pnl", "unrealized_pct",
                                               "open_date", "holding_days", "holding_trading_days", "weight")}
    out["rules"] = [r.to_dict() for r in results]
    out["data_notes"] = list(ctx.notes)
    return clean(out)


def diagnose_context(ctx: RuleContext, cfg: dict) -> dict:
    return combine(ctx, run_rules(ctx, cfg), cfg)


def diagnose_valuation(valuation: dict, account: dict, as_of, cfg: dict, deps) -> dict:
    from quantmind.v2.exits.context import build_contexts
    ctxs, meta = build_contexts(valuation, account, as_of, deps)
    rows = [diagnose_context(c, cfg) for c in ctxs]
    rows.sort(key=lambda r: (r["precedence_rank"], r["ticker"]))
    return clean({"as_of": meta["as_of"], "account": {k: account.get(k) for k in ("id", "name", "style_preference", "boards")},
                  "config_version": cfg.get("version"), "style": cfg.get("style"), "precedence": PRECEDENCE_DOC,
                  "actions": list(ACTIONS), "summary": {a: sum(r["action"] == a for r in rows) for a in ACTIONS},
                  "holdings": rows, "meta": meta, "interim_notice": INTERIM_NOTICE,
                  "valuation_checks": valuation.get("checks")})


def diagnose_account(store, account, as_of, *, deps=None, cfg: dict | None = None) -> dict:
    """本机账本里的一个账户：估值（as_of 收盘）→ 规则 → 动作。账户的风格偏好决定参数覆盖（configs/v2/exits.yaml styles）。"""
    from quantmind.v2.exits.config import load_config
    from quantmind.v2.exits.context import Deps
    acct = store.get_account(account)
    cfg = cfg or load_config(style=acct["style_preference"])
    deps = deps or Deps.default(cfg, ref=store.ref)
    deps.cfg = cfg
    d = pd.Timestamp(as_of).normalize()
    d = store.ref.prev_trading_day(d) if not store.ref.is_trading_day(d) else d
    val = store.valuation(account, d, deps.prices_fn(d))
    return diagnose_valuation(val, acct, d, cfg, deps)


# ---------------------------------------------------------------------------- 命令行
def _fmt(v, f="{:.2f}") -> str:
    return "—" if v is None else f.format(v)


def table(res: dict) -> str:
    lines = [f"持仓诊断 {res['as_of']} · 账户 {res['account'].get('name')}（{res['account'].get('style_preference')}）· 规则 {res['config_version']}",
             f"优先级：{res['precedence']}", res["interim_notice"], ""]
    hdr = f"{'代码':<10}{'名称':<8}{'动作':<8}{'股数':>8}{'收盘':>9}{'浮盈':>8}{'止损价':>9}{'止盈价':>9}  触发规则 / 说明"
    lines.append(hdr)
    for r in res["holdings"]:
        p, lv = r["position"], r["price_levels"]
        lines.append(f"{r['ticker']:<10}{(r['name'] or '')[:6]:<8}{r['action']:<8}{_fmt(p['shares'], '{:.0f}'):>8}"
                     f"{_fmt(p['close']):>9}{_fmt(p['unrealized_pct'], '{:+.1%}'):>8}{_fmt(lv.get('stop')):>9}"
                     f"{_fmt(lv.get('take_profit')):>9}  {','.join(r['triggered_rules']) or '—'}")
        if r["action"] != HOLD:
            lines.append(f"{'':<10}↳ {r['reason'][:160]}")
            if r.get("suggested_shares"):
                lines.append(f"{'':<10}↳ 建议股数 {r['suggested_shares']:.0f}" + (f"（{r['suggested_shares_note']}）" if r.get("suggested_shares_note") else ""))
            if r.get("swap"):
                s = r["swap"]
                lines.append(f"{'':<10}↳ 换成 {s['candidate']} {s['candidate_name']}：预期净增益下界 {s['net_gain_lower']:+.0f} 元（门槛 {s['hurdle']:.0f}）")
    lines.append("")
    lines.append("合计：" + "，".join(f"{k} {v}" for k, v in res["summary"].items() if v))
    return "\n".join(lines)


def main(argv=None) -> None:
    nodump.harden("exits.diagnose")  # 最先做：关掉内存转储；失败只警告（docs/v2/nodump_desktop_api.md 第 3 节）
    from quantmind.v2.holdings.store import HoldingsStore
    ap = argparse.ArgumentParser(description="个人持仓诊断（只在本机运行，读本机 SQLite，不发送任何数据）")
    ap.add_argument("--account", required=True)
    ap.add_argument("--date", default=None, help="YYYY-MM-DD，默认最近一个交易日")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    st = HoldingsStore()
    d = pd.Timestamp(a.date) if a.date else st.ref.prev_trading_day(st.ref.today)
    res = diagnose_account(st, a.account, d)
    sys.stdout.write((json.dumps(res, ensure_ascii=False, indent=1) if a.json else table(res)) + "\n")


if __name__ == "__main__":
    main()
