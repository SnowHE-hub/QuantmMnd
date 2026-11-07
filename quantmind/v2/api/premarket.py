"""quantmind.v2.api.premarket — 盘前作战（Delta D1）的只读接口.

- GET /api/v2/premarket/meta                                   规则参数（态势 → 风格映射、候选过滤、仓位与挂单公式的参数）与最新可用日期
- GET /api/v2/premarket/{date}?account=                        决策日 date（YYYY-MM-DD 或 latest）的盘前计划（本金放在请求头 X-QM-Capital，不进查询串）：
      态势定调、推荐风格、持仓操作清单（account 指定时，来自 B4 持仓诊断）、精选候选（四维拆解、买入逻辑、风险、建议仓位、挂单区间）

决策账本旁路：QM_DECISION_VIEW_LOG=1 时，带账户且有持仓的页面在本机记一条只含摘要的事件（decision_ledger/views.py），默认关闭。
只读：只读已经算好的文件（regime-v3 标注、pillars-v4 评分 / 否决 / 特征、ENS 评分、历史超额映射、涨跌停价）与本机持仓库，
不触发计算、下载或模型调用（不调用 DeepSeek / 任何外部模型）。个人持仓只在本机：整个接口只接受本机请求（与 /api/v2/holdings 同一个检查），
本金是个人数据：只从请求头 X-QM-Capital 读（不进 URL、浏览器历史、页面出处脚注和访问日志）；
带账户或本金的响应（含 400 / 404 / 422 错误）Cache-Control: no-store（holdings.AccountNoStoreRoute，U14）；访问日志里的查询参数（账户 id）脱敏成 ***。
"""
from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict

import pandas as pd
from fastapi import APIRouter, Depends, Header, HTTPException, Query

from quantmind.v2.api.holdings import AccountNoStoreRoute, require_local
from quantmind.v2.decision_ledger.views import stamp


def redact_path(p: str) -> str:
    """访问日志脱敏：/api/v2/premarket 的查询参数（账户 id、本金）换成 ***；其他路径原样返回。"""
    if not p.startswith("/api/v2/premarket"):
        return p
    base, sep, _ = p.partition("?")
    return base + ("?***" if sep else "")


class _RedactAccessLog(logging.Filter):
    """uvicorn.access 的记录格式是 '%s - "%s %s HTTP/%s" %d'，第 3 个参数是带查询串的路径。只改写，不额外记录任何东西。"""

    def filter(self, record: logging.LogRecord) -> bool:
        a = record.args
        if isinstance(a, tuple) and len(a) >= 3 and isinstance(a[2], str):
            record.args = (*a[:2], redact_path(a[2]), *a[3:])
        return True


_ACCESS = logging.getLogger("uvicorn.access")
if not any(isinstance(f, _RedactAccessLog) for f in _ACCESS.filters):
    _ACCESS.addFilter(_RedactAccessLog())

router = APIRouter(prefix="/api/v2/premarket", tags=["v2-premarket"], dependencies=[Depends(require_local)],
                   route_class=AccountNoStoreRoute)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ACCOUNT = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_CACHE: OrderedDict = OrderedDict()           # (date, 输入文件指纹) → PlanInputs；只缓存公共输入，不缓存持仓
_LOCK = threading.Lock()
_CACHE_MAX = 4


def _scores_dir():
    from quantmind.v2.pillars.common import load_cfg as pillars_cfg
    from quantmind.v2.pillars.score import scores_dir
    from quantmind.v2.premarket.build import load_cfg
    return scores_dir(load_cfg()["inputs"].get("pillars_rule_version") or pillars_cfg()["rule_version"])


def _dates() -> list[str]:
    base = _scores_dir()
    if not base.exists():
        return []
    return sorted(p.stem for p in base.glob("2*.parquet") if not p.name.endswith(".veto.parquet"))


def _resolve(date: str) -> str:
    if date == "latest":
        ds = _dates()
        if not ds:
            raise HTTPException(404, "还没有任何一天的四维评分，无法生成盘前计划")
        return ds[-1]
    if not DATE.match(date):
        raise HTTPException(400, "date 应为 YYYY-MM-DD 或 latest")
    try:
        d = pd.Timestamp(date)
    except ValueError:
        raise HTTPException(400, f"{date} 不是合法日期") from None
    if d.normalize() > pd.Timestamp.today().normalize():
        raise HTTPException(400, f"{date} 晚于今天：盘前计划只用决策日及以前的数据")
    return str(d.date())


def _fingerprint(d: str) -> tuple:
    """输入文件的 mtime：文件重建后缓存自动失效。"""
    base = _scores_dir()
    out = []
    for p in (base / f"{d}.parquet", base / f"{d}.veto.parquet"):
        out.append(p.stat().st_mtime if p.exists() else None)
    return tuple(out)


def get_inputs(d: str):
    """公共输入（不含任何个人数据）；测试里用 dependency_overrides 换成合成输入。"""
    from quantmind.v2.premarket.build import load_inputs
    key = (d, _fingerprint(d))
    with _LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    inp = load_inputs(d)
    with _LOCK:
        _CACHE[key] = inp
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return inp


def get_inputs_dep():
    return get_inputs


def get_account_diag_dep():
    from quantmind.v2.premarket.build import account_diag
    return account_diag


@router.get("/meta")
def meta() -> dict:
    from quantmind.v2.premarket.build import load_cfg
    cfg = load_cfg()
    ds = _dates()
    return {"version": cfg["version"], "style_by_regime": cfg["style_by_regime"], "style_label": cfg["style_label"],
            "candidates": cfg["candidates"], "sizing": cfg["sizing"], "entry": cfg["entry"],
            "latest_date": ds[-1] if ds else None, "n_dates": len(ds),
            "source": "configs/v2/premarket.yaml",
            "privacy": "持仓只在本机使用（本机 SQLite），不发给任何外部模型；盘前计划不调用 LLM"}


@router.get("/{date}")
def plan(date: str, account: str | None = Query(None),
         x_qm_capital: float | None = Header(None, gt=0, lt=1e10),
         loader=Depends(get_inputs_dep), diag_fn=Depends(get_account_diag_dep)) -> dict:
    from quantmind.v2.premarket.build import build_plan
    if account is not None and not ACCOUNT.match(account):
        raise HTTPException(400, "account 只能是字母、数字、下划线、短横线（≤ 64 个字符）")
    capital = x_qm_capital
    d = _resolve(date)
    inp = loader(d)
    if inp.scores is None and inp.regime is None:
        raise HTTPException(404, f"{d} 既没有态势标注也没有四维评分（不是交易日，或还没算）：" + "；".join(inp.notes))
    acct = diag = None
    hold_reason = None
    if account:
        acct, diag, hold_reason = diag_fn(account, inp.as_of)
        if acct is None and hold_reason and "尚未创建" not in hold_reason:
            raise HTTPException(404, hold_reason)
    out = build_plan(inp, account=acct, diag=diag, capital=capital, holdings_reason=hold_reason)
    if acct is not None:
        out["account"] = {"id": acct.get("id"), "name": acct.get("name"), "style_preference": acct.get("style_preference"),
                          "capital": acct.get("capital"), "boards": acct.get("boards")}
    out["capital_source"] = ("请求头 X-QM-Capital" if capital is not None else
                             "账户本金" if acct is not None and acct.get("capital") else None)
    rows = (out.get("holdings") or {}).get("rows") or []
    # 只带本金头或账户没有持仓时不记：页面的个人信息只有本金，不值得记
    return stamp("premarket", out["as_of"], out, rows) if acct is not None and rows else out
