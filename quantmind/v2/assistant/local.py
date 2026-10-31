"""quantmind.v2.assistant.local — 本机持仓段落：持仓诊断只在本机运行，由本机代码写成文字拼进回答.

这里的内容（股数、成本、浮盈、账户名、持仓代码）**从不**进入发给外部模型的消息：engine 在模型调用全部结束之后才调用
本模块，结果只放进返回给本机用户的 local_sections。没有任何配置能把它交给模型。
"""
from __future__ import annotations

from collections.abc import Callable


def holdings_section(account: str, as_of: str, *, store_fn: Callable, diagnose_fn: Callable) -> dict:
    """store_fn() → HoldingsStore 或 None（库不存在）；diagnose_fn(store, account, as_of) → 诊断结果（exits.diagnose 的格式）。"""
    store = store_fn()
    if store is None:
        return {"kind": "holdings", "local_only": True, "status": "unavailable", "text": "本机持仓库尚未创建（还没有新建过账户）"}
    from quantmind.v2.assistant.guards import FilterNotAppliedError, lots_of
    try:
        acct = store.get_account(account)
        res = diagnose_fn(store, account, as_of)
    except KeyError as e:                            # NotFoundError 是 KeyError 的子类
        return {"kind": "holdings", "local_only": True, "status": "unavailable", "text": str(e.args[0] if e.args else e)}
    # 过滤条件确实生效（U5）：诊断的是所请求的这个账户，诊断里的每只股票都在这个账户按 account_id 过滤后的持仓里
    try:
        own = {lot["ticker"] for lot in lots_of(store, int(acct["id"]))}
        got = res.get("account") or {}
        if ("id" in got and int(got["id"]) != int(acct["id"])) or ("name" in got and got["name"] != acct["name"]):
            raise FilterNotAppliedError(f"诊断结果的账户（{got.get('id')}）不是所请求的账户（{acct['id']}）")
        extra = sorted({h["ticker"] for h in res.get("holdings") or []} - own)
        if extra:
            raise FilterNotAppliedError(f"诊断结果里有 {len(extra)} 只股票不在这个账户的持仓里")
    except FilterNotAppliedError as e:
        return {"kind": "holdings", "local_only": True, "status": "error",
                "text": f"持仓过滤没有生效，不显示这次的持仓诊断：{e}"}
    lines = [f"本机持仓诊断（{res['as_of']}，账户风格 {res['account'].get('style_preference')}；只在本机计算，没有发送给任何模型）："]
    for h in res["holdings"]:
        p, lv = h["position"], h["price_levels"]
        stop = f"，止损价 {lv['stop']:.2f}" if lv.get("stop") else ""
        tp = f"，下一档止盈 {lv['take_profit']:.2f}" if lv.get("take_profit") else ""
        pct = f"{p['unrealized_pct']:+.1%}" if p.get("unrealized_pct") is not None else "—"
        lines.append(f"- {h['ticker']} {h['name'] or ''}：{h['action']}（浮盈 {pct}{stop}{tp}；触发 "
                     f"{', '.join(h['triggered_rules']) or '无'}）")
    lines.append(res.get("interim_notice", ""))
    return {"kind": "holdings", "local_only": True, "status": "ok", "as_of": res["as_of"], "summary": res["summary"],
            "text": "\n".join(x for x in lines if x), "holdings": [{k: h[k] for k in ("ticker", "name", "action", "triggered_rules",
                                                                                      "price_levels", "position", "reason")}
                                                                     for h in res["holdings"]]}
