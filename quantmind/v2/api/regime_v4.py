"""quantmind.v2.api.regime_v4 — regime-v4 影子版（U4）的只读接口.

- GET /api/v2/regime-v4/meta                 规则版本、6 态与影子路由（仓位上限、A5 代用）、政策利率表、断点表、门槛与当前门槛进度、产物日期
- GET /api/v2/regime-v4/history?start=&end=  逐日紧凑序列（态势、原始态势、资金面、主参照、广度、断点），默认最近 250 个交易日
- GET /api/v2/regime-v4/{date}               date = YYYY-MM-DD 或 latest：D 的收盘标签与特征、D' 盘前叠加层（如已生成）、同日 v3 标签（只读对照）

只读：只读已经算好的文件，不触发计算、下载或任何模型调用。没有个人数据。
所有响应带 shadow = true 与 status = "影子运行 · 待验证"；参与判断但未确认的特征逐项带 status = "待验证"（预登记 §8）。
"""
from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query

router = APIRouter(prefix="/api/v2/regime-v4", tags=["v2-regime-v4"])
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
OVERLAY_HIST_RE = re.compile(r"^overlay_v4_history_\d{4}-\d{2}-\d{2}\.parquet$")   # 精确匹配：不读 .conflict-… 文件
SHADOW = {"shadow": True, "status": "影子运行 · 待验证",
          "note": "regime-v4 只作影子：不进盘前计划、A5 与竞技场；确认之前所有参与判断的新特征都是“待验证”"}
PENDING = "待验证"
HISTORY_COLS = ["state", "raw_state", "days_in_state", "warmup", "exposure_cap_shadow", "funding_tight", "spread_on", "dr001",
                "policy_anchor", "csi_all_ret_10d", "csi_all_ret_20d", "ew_ret_1d", "ew_ret_20d", "down_up_ratio",
                "breadth_collapse_3in5", "above_ma20_share", "limit_down_hard_share", "index_masking", "idx_minus_ew_sh",
                "idx_break_sse_method", "idx_break_sse_member_688825", "policy_anchor_break", "funding_na"]


class Store:
    """读产物文件（测试里用 dependency_overrides 换成指向临时目录的 Store）。"""

    def __init__(self, root=None, v3_root=None):
        from quantmind.v2.regime_v4 import load_cfg
        from quantmind.v2.regime_v4.build import out_dir
        self.cfg = load_cfg()
        self.root = root or out_dir(self.cfg)
        self.v3_root = v3_root

    def label_files(self):
        from quantmind.v2.regime_v4.build import label_files
        return label_files(self.cfg, self.root) if self.root.exists() else []

    def labels(self) -> pd.DataFrame | None:
        fs = self.label_files()
        return pd.read_parquet(fs[-1]) if fs else None

    def overlay(self, d_next: pd.Timestamp) -> pd.DataFrame | None:
        p = self.root / f"overlay_v4_{d_next.date()}.parquet"
        if p.exists():
            return pd.read_parquet(p).assign(_source="live")
        hs = sorted(f for f in self.root.glob("overlay_v4_history_*.parquet") if OVERLAY_HIST_RE.match(f.name))
        if hs:
            h = pd.read_parquet(hs[-1])
            h = h[pd.to_datetime(h["decision_date"]) == d_next]
            if len(h):
                return h.assign(_source="history_backfill")
        return None

    def v3_state(self, d: pd.Timestamp) -> dict | None:
        try:
            from quantmind.v2 import regime as v3
            cfg3 = v3.load_cfg()
            root = self.v3_root or v3.out_dir(cfg3)
            fs = sorted(root.glob("regime_2*.parquet"))
            for f in reversed(fs):
                if pd.Timestamp(f.stem[7:]) >= d:
                    x = pd.read_parquet(f, columns=["state", "state_cn"])
                    if d in x.index:
                        return {"rule_version": cfg3["rule_version"], "state": x.at[d, "state"], "state_cn": x.at[d, "state_cn"],
                                "file": f.name}
            return None
        except Exception:  # noqa: BLE001  对照信息，取不到就不给
            return None


def get_store():
    return Store()


def _clean(v):
    if v is None:
        return None
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return None if not math.isfinite(float(v)) else float(v)
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else str(v.date()) if v == v.normalize() and v.tzinfo is None else v.isoformat()
    if v is pd.NaT:
        return None
    return v


def _row(df: pd.DataFrame, d) -> dict:
    return {k: _clean(v) for k, v in df.loc[d].items()}


def _gates(lab: pd.DataFrame, cfg: dict) -> dict:
    from quantmind.v2.regime_v4.placebo import gate_status
    fw = lab[lab.index >= pd.Timestamp(cfg["forward_start"])]
    return gate_status(fw["state"], cfg)


@router.get("/meta")
def meta(store: Store = Depends(get_store)) -> dict:
    from quantmind.v2.regime_v4 import BREAKS_PATH, load_yaml
    from quantmind.v2.regime_v4.classify import exposure_caps
    from quantmind.v2.regime_v4.features import policy_table
    cfg = store.cfg
    lab = store.labels()
    pt = policy_table()
    pt["effective"] = pt["effective"].dt.strftime("%Y-%m-%d")
    caps = exposure_caps(cfg)
    return {**SHADOW, "rule_version": cfg["rule_version"], "prereg": cfg["prereg"], "forward_start": cfg["forward_start"],
            "states": [{"id": s, "name": cfg["states"][s]["name"], "priority": i + 1, "exposure_cap_shadow": caps[s],
                        "a5_weight_state": cfg["shadow_routing"]["a5_weight_state"].get(s, s),
                        "rules": cfg["states"][s].get("any"), "default": bool(cfg["states"][s].get("default", False))}
                       for i, s in enumerate(cfg["priority"])],
            "hysteresis": cfg["hysteresis"], "funding_rules": cfg["funding"], "overlay_rules": cfg["overlay"],
            "pending_features": [{"name": n, "status": PENDING} for n in cfg["overlay"]["pending_features"]],
            "policy_rate_table": pt.to_dict(orient="records"), "breaks": load_yaml(BREAKS_PATH),
            "gates": cfg["gates"], "gate_progress": _gates(lab, cfg) if lab is not None else None,
            "latest_date": str(lab.index[-1].date()) if lab is not None else None,
            "first_date": str(lab.index[0].date()) if lab is not None else None}


@router.get("/history")
def history(start: str | None = Query(None), end: str | None = Query(None), store: Store = Depends(get_store)) -> dict:
    lab = store.labels()
    if lab is None:
        raise HTTPException(404, "还没有 regime-v4 产物（先运行 python -m quantmind.v2.regime_v4.build --backfill）")
    ts = {}
    for k, v in (("start", start), ("end", end)):
        if v is None:
            continue
        if not DATE.match(v):
            raise HTTPException(400, "start / end 应为 YYYY-MM-DD")
        try:
            ts[k] = pd.Timestamp(v)
        except ValueError:
            raise HTTPException(400, f"{k}={v} 不是合法日期") from None
    x = lab
    if "start" in ts:
        x = x.loc[ts["start"]:]
    if "end" in ts:
        x = x.loc[: ts["end"]]
    if not start and not end:
        x = x.iloc[-250:]
    cols = [c for c in HISTORY_COLS if c in x.columns]
    names = {k: v["name"] for k, v in store.cfg["states"].items()}
    rows = [{"date": str(d.date()), **{c: _clean(r[c]) for c in cols}, "state_cn": names.get(r["state"])} for d, r in x.iterrows()]
    return {**SHADOW, "rule_version": store.cfg["rule_version"], "n": len(rows), "rows": rows}


@router.get("/{date}")
def day(date: str, store: Store = Depends(get_store)) -> dict:
    from quantmind.v2.pillars.common import Calendar
    lab = store.labels()
    if lab is None:
        raise HTTPException(404, "还没有 regime-v4 产物（先运行 python -m quantmind.v2.regime_v4.build --backfill）")
    if date == "latest":
        d = lab.index[-1]
    else:
        if not DATE.match(date):
            raise HTTPException(400, "date 应为 YYYY-MM-DD 或 latest")
        try:
            d = pd.Timestamp(date)
        except ValueError:
            raise HTTPException(400, f"{date} 不是合法日期") from None
        if d not in lab.index:
            raise HTTPException(404, f"{date} 不在 regime-v4 标注里（不是交易日，或还没算到；最新 {lab.index[-1].date()}）")
    row = _row(lab, d)
    cal = Calendar.load()
    d_next = cal.shift(d, 1)
    ov = store.overlay(d_next)
    overlay = None
    if ov is not None:
        o = {k: _clean(v) for k, v in ov.iloc[0].items()}
        src = o.pop("_source", None)
        pend = [{"name": n, "value": o.get(n), "status": PENDING} for n in store.cfg["overlay"]["pending_features"]]
        overlay = {"decision_date": str(d_next.date()), "source": src, "backfilled": bool(o.get("backfilled")),
                   "status": PENDING, "features": o, "pending_features": pend,
                   "note": "叠加层只影响 D' 的叠加标签，不改 D 的收盘标签；确认之前只展示" +
                           ("；本行来自历史回填（事后拉取），只作描述" if o.get("backfilled") else "")}
    names = {k: v["name"] for k, v in store.cfg["states"].items()}
    funding = {k: row.get(k) for k in ("funding_obs_date", "dr001", "dr007", "gc001", "policy_anchor", "policy_rate", "spread_on",
                                        "spread_7d", "dr001_jump_1d", "dr007_jump_3d", "funding_S", "funding_J1", "funding_J3",
                                        "funding_tight", "funding_easy", "calendar_spike", "shibor_on", "shibor_1w")}
    funding["note"] = ("funding_tight 为空（NA）：资金面证据不足，危机不能成立（只能是踩踏）" if row.get("funding_tight") is None else
                       "as_of D 用 D 前一交易日的回购利率")
    breaks = {k: row.get(k) for k in ("idx_break_sse_method", "idx_break_sse_member_688825", "policy_anchor_break", "idx_rebalance",
                                       "funding_na")}
    return {**SHADOW, "rule_version": store.cfg["rule_version"], "as_of": str(d.date()),
            "state": row["state"], "state_cn": names.get(row["state"]), "raw_state": row["raw_state"],
            "raw_state_cn": names.get(row["raw_state"]), "days_in_state": row["days_in_state"], "warmup": row["warmup"],
            "shadow_routing": {"exposure_cap_shadow": row["exposure_cap_shadow"], "a5_weight_state": row["a5_weight_state"],
                               "status": PENDING, "note": "踩踏 0.4 与 A5 代用（高波防御权重）只在影子里生效"},
            "hits": {k[4:]: row[k] for k in row if k.startswith("hit_")},
            "funding": funding, "breaks": breaks, "overlay": overlay, "v3_same_day": store.v3_state(d),
            "features": row}
