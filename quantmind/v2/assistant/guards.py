"""quantmind.v2.assistant.guards — "过滤条件确实生效"的断言（U5）.

教训（docs/v2/upgrade_plan_20261031.md）：LanceDB 曾经静默丢掉 where 条件，查询照样返回结果，只是没有过滤。
助手依赖两类过滤，条件一旦被丢掉，代码不会报错，结果却是错的：
1. **时点过滤**：工具只能返回 as_of 当天或之前可得的记录（财报按公告日、公告按发布时间、行情按交易日）。丢了条件 → 未来数据进模型。
   `pit_checked` 逐条检查工具结果里的可得时间字段，有任何一条晚于 as_of，整个结果不返回，改为错误说明（并且不会进证据池）。
2. **持仓过滤**：按账户取持仓 / 流水 / 自选。丢了条件 → 别的账户的持仓混进来（本机诊断出错；隐私对账范围不对）。
   `lots_of` / `txns_of` / `watch_of` 检查每一行的 account_id 等于所请求的账户；`all_lots` 再查各账户之间的记录编号不重叠
   （条件被丢时每个账户都会拿到全部记录）。不通过就抛 FilterNotAppliedError，调用方拒绝继续（fail closed）。
这些断言只做检查、不改数据。
"""
from __future__ import annotations

import re

# 表示"这条记录什么时候可以看到"的字段（end_date、pre_date 不在内：报告期末、预约披露日可以晚于 as_of，是合法的）
AVAIL_KEYS = ("ann_date", "f_ann_date", "trade_date", "score_date", "date", "actual_date", "available_at", "publish_ts_bj",
              "opened_at", "updated_at", "effective_from")


class FilterNotAppliedError(RuntimeError):
    """过滤条件没有生效（返回了不满足条件的行）。"""


def _ymd(v) -> str | None:
    s = re.sub(r"[^\d]", "", str(v))[:8]
    return s if len(s) == 8 and s[:2] in ("19", "20") else None


def pit_violations(obj, as_of: str, _path: str = "") -> list[tuple[str, str]]:
    """结果里晚于 as_of 的可得时间：[(路径, 值)]。as_of 为 YYYY-MM-DD 或 YYYYMMDD。"""
    cut = _ymd(as_of)
    out: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{_path}.{k}" if _path else str(k)
            if k in AVAIL_KEYS and isinstance(v, (str, int)) and not isinstance(v, bool):
                d = _ymd(v)
                if d and cut and d > cut:
                    out.append((p, str(v)))
            else:
                out += pit_violations(v, as_of, p)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += pit_violations(v, as_of, f"{_path}[{i}]")
    return out


def pit_checked(tool: str, result, as_of: str):
    """工具结果过一遍时点断言；不通过时返回错误说明（不带任何记录），通过时原样返回。"""
    bad = pit_violations(result, as_of)
    if bad:
        # 不写出那个未来的日期本身：它也是 as_of 之后才知道的信息
        fields = sorted({p.rsplit(".", 1)[-1] for p, _ in bad})
        return {"error": f"时点过滤没有生效：{tool} 返回了 {len(bad)} 个晚于 as_of {as_of} 的可得时间（字段 {', '.join(fields)}），"
                         "为避免使用未来数据，这次不返回任何记录", "pit_check": {"violations": len(bad)}}
    return result


def _checked_rows(rows: list[dict], aid: int, what: str) -> list[dict]:
    missing = [r for r in rows if "account_id" not in r]
    if missing:
        raise FilterNotAppliedError(f"{what}：{len(missing)} 行没有 account_id，无法确认按账户过滤生效")
    other = [r for r in rows if int(r["account_id"]) != int(aid)]
    if other:
        raise FilterNotAppliedError(f"持仓过滤没有生效：{what}({aid}) 返回了 {len(other)} 行其他账户的记录")
    return rows


def lots_of(store, aid: int) -> list[dict]:
    return _checked_rows(store.list_lots(aid), aid, "list_lots")


def txns_of(store, aid: int) -> list[dict]:
    return _checked_rows(store.list_transactions(aid), aid, "list_transactions")


def watch_of(store, aid: int) -> list[dict]:
    return _checked_rows(store.list_watch(aid), aid, "list_watch")


def all_lots(store) -> dict[int, list[dict]]:
    """全部账户的持仓，逐账户检查条件生效，并检查各账户之间的持仓记录编号不重叠。"""
    out: dict[int, list[dict]] = {}
    seen: dict[int, int] = {}
    for a in store.list_accounts():
        aid = int(a["id"])
        rows = lots_of(store, aid)
        for r in rows:
            if "id" in r:
                if r["id"] in seen and seen[r["id"]] != aid:
                    raise FilterNotAppliedError(f"持仓过滤没有生效：持仓记录 {r['id']} 同时出现在账户 {seen[r['id']]} 和 {aid}")
                seen[r["id"]] = aid
        out[aid] = rows
    return out
