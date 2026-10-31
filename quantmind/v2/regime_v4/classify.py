"""quantmind.v2.regime_v4.classify — 6 态规则与滞后（预登记 §3）.

条件判断复用 v3 的 `rule_hits`（同一套"任一组、组内全部满足、缺失 = 不成立"语义）；滞后在 v3 的机制上补两个抢占态之间的规则：
- 抢占态（危机、踩踏）1 天确认即可切换，无视非抢占态的最短持续；
- 抢占态之间：优先级更高的可以立即抢占（踩踏 → 危机）；优先级更低的（危机 → 踩踏）要等当前态势满 preempt_min_hold_days；
- 抢占态满 preempt_min_hold_days 之后才能切回普通态势（普通态势仍需 confirm_days 天确认）。
滞后只依赖过去的原始态势，所以 D 的标注只依赖 D 及以前的特征。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantmind.v2.regime import rule_hits


def hysteresis(raw: list | np.ndarray, cfg: dict) -> tuple[list, list]:
    H = cfg["hysteresis"]
    rank = {s: i for i, s in enumerate(cfg["priority"])}
    conf, hold = int(H["confirm_days"]), int(H["min_hold_days"])
    pre_set, pconf, phold = set(H["preempt"]), int(H["preempt_confirm_days"]), int(H["preempt_min_hold_days"])
    state, days = [], []
    cur, cur_n, cand, cand_n = None, 0, None, 0
    for r in raw:
        if cur is None:
            cur, cur_n = r, 1
            state.append(cur)
            days.append(cur_n)
            continue
        if r == cur:
            cand, cand_n = None, 0
        else:
            cand_n = cand_n + 1 if r == cand else 1
            cand = r
        need_hold = phold if cur in pre_set else hold
        if cand is None:
            switch = False
        elif cand in pre_set:
            if cur in pre_set and rank[cand] > rank[cur]:          # 低优先级的抢占态：等当前抢占态满最短持续
                switch = cand_n >= pconf and cur_n >= phold
            else:
                switch = cand_n >= pconf
        else:
            switch = cand_n >= conf and cur_n >= need_hold
        if switch:
            cur, cur_n, cand, cand_n = cand, 1, None, 0
        else:
            cur_n += 1
        state.append(cur)
        days.append(cur_n)
    return state, days


def exposure_caps(cfg: dict, premarket_cfg: dict | None = None) -> dict:
    """影子路由的仓位上限：前五态取 premarket.yaml，踩踏取 config 的 exposure_cap_extra。"""
    if premarket_cfg is None:
        import yaml

        from quantmind.v2.pillars.common import REPO
        premarket_cfg = yaml.safe_load((REPO / cfg["shadow_routing"]["exposure_cap_source"]).read_text(encoding="utf-8"))
    caps = {k: float(v["exposure_cap"]) for k, v in premarket_cfg["style_by_regime"].items()}
    caps.update({k: float(v) for k, v in cfg["shadow_routing"]["exposure_cap_extra"].items()})
    missing = [s for s in cfg["priority"] if s not in caps]
    if missing:
        raise KeyError(f"no exposure cap for {missing}")
    return caps


def classify(m: pd.DataFrame, cfg: dict, caps: dict | None = None) -> pd.DataFrame:
    m = m.copy()
    pri = cfg["priority"]
    stress = list(cfg["stress_states"])
    pre = rule_hits(m.assign(recent_stress=0.0), {**cfg, "priority": [p for p in pri if p in stress]})
    flag = pre[stress].any(axis=1).astype(float)
    m["recent_stress"] = flag.rolling(int(cfg["windows"]["stress_lookback"]), min_periods=1).max()
    hits = rule_hits(m, cfg)
    raw = hits[pri].idxmax(axis=1)
    state, days = hysteresis(raw.to_numpy(), cfg)
    names = {k: v["name"] for k, v in cfg["states"].items()}
    out = m
    out["raw_state"] = raw.to_numpy()
    out["state"] = state
    out["state_cn"] = [names[s] for s in state]
    out["raw_state_cn"] = [names[s] for s in raw]
    out["days_in_state"] = days
    out["warmup"] = m[cfg["warmup_metrics"]].isna().any(axis=1).to_numpy()
    for st in pri:
        out[f"hit_{st}"] = hits[st].to_numpy()
    caps = caps if caps is not None else exposure_caps(cfg)
    out["exposure_cap_shadow"] = [caps[s] for s in state]
    proxy = cfg["shadow_routing"]["a5_weight_state"]
    out["a5_weight_state"] = [proxy.get(s, s) for s in state]
    return out
