"""quantmind.v2.postmarket.public — 盘后复盘的公开部分，压成手机导出要读的产物 pr-1（C14，预登记 docs/v2/prereg/C14_review_page.md）.

为什么单独一步：手机导出包受包边界约束（D1 28.5–28.16），不能导入 review.py（它带进持仓、退出规则和接口模块）。
这里调用 review.py 现有的四个函数，只算公开部分：不传账户、不给持仓库（PMDeps.store_fn 恒为空），所以持仓诊断、
持仓相关的明日观察、持仓盈亏归因都不算。结果压成只有状态码、日期、整数、比例和名字的产物，没有任何自由文字的原因
（原因的句子由导出按状态补），写到 <数据根>/v2/postmarket/review/<d>.json。导出只读这份产物（预登记第 0 节）。

命令行（本机，一次性）：PYTHONPATH=. python -m quantmind.v2.postmarket.public --date 2026-11-06 [--data-root 目录]
只打印一行状态（状态、日期、写没写），不打印内容。退出码：0 写成；3 没写成（异常只给类型名）；2 参数或目标目录不对。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from quantmind.v2.decision_ledger.privacy import find_violation
from quantmind.v2.postmarket import review as rv

FORMAT = "pr-1"
SUBDIR = Path("v2/postmarket/review")
PERSONAL = ".local/share/quantmind"
BJ = ZoneInfo("Asia/Shanghai")
RC_OK, RC_CONFIG, RC_FAILED = 0, 2, 3


class PublicError(RuntimeError):
    """产物没有写成。消息是固定的说明，不带内容。"""


def _n(v) -> int | None:
    """计数：整数（含 numpy 整数）原样转成 int；别的一律当作没有，交给导出判形状。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v) if float(v) == int(v) else None
    except (TypeError, ValueError):
        return None


def _counted(blk: dict) -> dict:
    s = blk.get("summary") or {}
    return {"state": "counted", "n": _n(s.get("n")), "hits": _n(s.get("hits"))}


def suggestions_part(sec: dict) -> list[dict]:
    """一、昨日建议的事后对错：每个持有期的精选候选、纸面委托只取计数；持仓诊断不算（没有账户），固定是 personal。"""
    out = []
    for b in sec.get("by_horizon") or []:
        h = {"horizon_td": _n(b.get("horizon_td")), "decided": b.get("decided"), "state": "missing" if b.get("status") == "missing" else "ok",
             "blocks": None}
        if h["state"] == "ok":
            pm, fm = b.get("premarket") or {}, b.get("formal") or {}
            h["blocks"] = {"diagnosis": {"state": "personal"},
                           "premarket": _counted(pm) if pm.get("status") != "missing" and "summary" in pm else {"state": "missing", "n": None, "hits": None},
                           "formal": _counted(fm) if fm.get("status") != "missing" and "summary" in fm else {"state": "empty", "n": None, "hits": None}}
        out.append(h)
    return out


def signals_part(sec: dict) -> dict:
    """二、信号命中：四维（含综合）、红队规则、研究角色，只取计数和研究池基准。"""
    p = sec.get("pillars") or {}
    if p.get("status") == "missing" or "rows" not in p:
        pillars = {"state": "missing", "nearest_score_date": p.get("nearest_earlier_score_date"), "rows": []}
    else:
        pillars = {"state": "counted", "nearest_score_date": None,
                   "rows": [{"name": r.get("pillar"), "n": _n(r.get("n")), "hits": _n(r.get("hits")), "base_n": _n(r.get("base_n")),
                             "base_rate": r.get("base_rate")} for r in p["rows"]]}
    a = sec.get("agents") or {}
    if a.get("status") == "missing" or not isinstance(a.get("rules"), dict):
        rules = {"state": "missing", "rows": []}
    else:
        rules = {"state": "counted", "rows": [{"rule": k, "n": _n(v.get("n")), "hits": _n(v.get("hits"))} for k, v in sorted(a["rules"].items())]}
    f7 = sec.get("f7_by_role")
    roles = {"state": "counted", "rows": [{"role": r.get("role"), "n": _n(r.get("n")), "hits": _n(r.get("hits"))} for r in f7]} \
        if isinstance(f7, list) else {"state": "missing", "rows": []}
    return {"decided": sec.get("decided"), "horizon_td": _n(sec.get("horizon_td")), "pillars": pillars, "rules": rules, "roles": roles}


def regime_part(r) -> dict:
    if isinstance(r, dict) and r.get("state"):
        return {"state": "ok", "code": r.get("state"), "name": r.get("state_cn"), "days_in_state": _n(r.get("days_in_state"))}
    return {"state": "missing", "code": None, "name": None, "days_in_state": None}


def market_part(sec: dict, lookback: int) -> dict:
    """三、市场回顾：指数、广度、涨跌停、态势。不取两融（margin_chg_5d_pct）和证据编号。"""
    b, lm = sec.get("breadth") or {}, sec.get("limits") or {}
    breadth = {"state": "ok", "n": _n(b.get("n")), "up_pct": b.get("up_share_pct"), "above_ma20_pct": b.get("above_ma20_share_pct"),
               "above_ma60_pct": b.get("above_ma60_share_pct"), "new_high_20d": _n(b.get("new_high_20d")), "new_low_20d": _n(b.get("new_low_20d"))} \
        if b.get("status") == "ok" else {"state": "missing", "n": None, "up_pct": None, "above_ma20_pct": None, "above_ma60_pct": None,
                                         "new_high_20d": None, "new_low_20d": None}
    limits = {"state": "ok", "limit_up": _n(lm.get("limit_up_close")), "limit_down": _n(lm.get("limit_down_close")),
              "suspended": _n(lm.get("suspended")), "n": _n(lm.get("n"))} \
        if lm.get("status") == "ok" else {"state": "missing", "limit_up": None, "limit_down": None, "suspended": None, "n": None}
    return {"indices": [{"code": x.get("code"), "name": x.get("name"), "close": x.get("close"), "ret_1d": x.get("ret_1d"),
                         "ret_nd": x.get(f"ret_{lookback}d")} for x in sec.get("indices") or []],
            "breadth": breadth, "limits": limits, "regime": regime_part(sec.get("regime"))}


def watch_part(sec: dict) -> dict:
    """五、明日观察的公开部分：下一交易日、观察窗口、态势。持仓相关的条目没有账户时本来就不算。"""
    return {"next_session": sec.get("next_session"), "window_end": sec.get("window_end"), "regime": regime_part(sec.get("regime"))}


def build(deps: rv.PMDeps, d) -> dict:
    """pr-1 产物。只调用 review.py 现有的四个函数，账户一律不传。"""
    day = rv._trading_day(deps.ref, d)
    cfg = deps.cfg
    lookback = int(cfg["market"]["lookback_td"])
    doc = {"format": FORMAT, "date": str(day.date()), "requested": str(pd.Timestamp(d).date()), "config_version": cfg.get("version"),
           "thresholds": {"suggestions": int(cfg["suggestions"]["min_n_for_rate"]), "signals": int(cfg["hitrates"]["min_n_for_rate"]),
                          "lookback_td": lookback},
           "suggestions": suggestions_part(rv.suggestions_section(deps, None, day)),
           "signals": signals_part(rv.hitrates_section(deps, day)),
           "market": market_part(rv.market_section(deps, day), lookback),
           "watch": watch_part(rv.watch_section(deps, None, day))}
    return rv.clean(doc)


def out_path(root: Path, day: str) -> Path:
    return Path(root) / SUBDIR / f"{day}.json"


def write(root: Path, doc: dict) -> Path:
    """先过隐私闸，再写临时文件、换名。命中隐私闸或写不成：不留下任何文件，抛 PublicError。"""
    if PERSONAL in str(root) or PERSONAL in os.path.realpath(root):
        raise PublicError("数据根不能指向个人目录")
    hit = find_violation(doc)
    if hit is not None:
        raise PublicError("产物没有过隐私闸，不写：" + hit)
    p = out_path(root, doc["date"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1, allow_nan=False).encode("utf-8") + b"\n")
        os.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return p


def default_deps() -> rv.PMDeps:
    """真实数据源，但不给持仓库：store_fn 恒为空（公开部分用不到它，也不该碰它）。"""
    from quantmind.v2.holdings.refdata import load_refdata
    return rv.PMDeps(cfg=rv.load_cfg(), ref=load_refdata())


def run(day: str, root: Path, deps: rv.PMDeps | None = None) -> tuple[int, dict]:
    try:
        doc = build(deps or default_deps(), day)
        p = write(root, doc)
    except PublicError as e:
        msg = str(e)
        return RC_FAILED, {"status": "failed", "date": None, "written": False, "error": "PublicError",
                           "where": msg.split("：", 1)[1] if "：" in msg else None}
    except Exception as e:  # noqa: BLE001  只留类型：消息里可能带数据源的路径
        return RC_FAILED, {"status": "failed", "date": None, "written": False, "error": type(e).__name__}
    return RC_OK, {"status": "ok", "date": doc["date"], "requested": doc["requested"], "written": True, "file": p.name}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="盘后复盘的公开部分（手机导出用的产物 pr-1；不读个人持仓）")
    ap.add_argument("--date", default=None, help="复盘的日期；缺省是今天（北京时间）。非交易日落到之前最近的交易日")
    ap.add_argument("--data-root", default=str(rv.OUT), help="数据根；产物写在 <数据根>/v2/postmarket/review/")
    a = ap.parse_args(argv)
    day = a.date or datetime.now(BJ).date().isoformat()
    rc, st = run(day, Path(a.data_root))
    sys.stdout.write(json.dumps(st, ensure_ascii=False) + "\n")
    return rc


if __name__ == "__main__":
    sys.exit(main())
