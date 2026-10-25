"""quantmind.v2.pillars.score — A3 四维评分：截面百分位 0–100、前 3 个驱动子项、事件否决清单（单独输出）.

规则（rule_version 见 configs/v2/pillars.yaml）：
1. 子项：注册表里 direction != 0 的特征；方向 +1 越高越强，−1 越低越强（含义见 spec.py：常规解读，不是已验证的收益方向）；
2. 子项分 = 参照组里的中位秩百分位（参照组 = 当日研究池；scope=industry 的子项用研究池同一申万一级行业，
   同行少于 industry_min_peers 为空），先按参照组的 winsor_pct / 1−winsor_pct 分位缩尾；方向 −1 取 1 − 百分位；
3. 维度分 = 可用子项的加权平均 × 100（权重缺省全为 1，configs 里可改；A5 之前不按历史表现调权重），
   缺失子项不当作 50 分，而是在可用子项上重新归一；可用权重占比（coverage）< min_coverage 时该维为空；
4. 驱动子项：贡献 = 权重 × (子项分 − 0.5) / 可用权重和 × 100，维度分 − 50 = 各子项贡献之和；按 |贡献| 取前 3；
5. 四维合成 composite_eqw = 可用维度的等权平均，**只是占位**（A5 预登记评估之前没有经过验证的维度权重）；
6. 否决不进任何平均：命中的规则与证据编号单独写一张表；数据不足、无法核查的规则单独列为 unknown。
"""
from __future__ import annotations

import json
import time

import numpy as np
import pandas as pd

from quantmind.v2.pillars.common import (
    PILLARS_OUT,
    cfg_hash,
    git_head,
    load_cfg,
    pct_vs_ref,
    pct_vs_ref_grouped,
    write_json,
    write_new,
)
from quantmind.v2.pillars.features import REGISTRY, SPECS, VETO_COLS, features_dir, load_features
from quantmind.v2.pillars.spec import PILLARS

COMPOSITE_LABEL = "equal_weight_placeholder：四维等权平均，占位，未经验证（A5 预登记后替换）"


def scored_specs(pillar: str) -> list:
    return [s for s in SPECS if s.pillar == pillar and s.direction != 0]


def subscores(feat: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """每个评分子项的方向调整后百分位 ∈ [0, 1]（列名 = 特征名）。"""
    sc = cfg["score"]
    w = float(sc["winsor_pct"])
    ref_mask = feat["in_pool"].astype(bool)
    min_peers = int(cfg["fundamental"]["industry_min_peers"])
    out = pd.DataFrame(index=feat.index)
    for s in SPECS:
        if s.direction == 0:
            continue
        x = pd.to_numeric(feat[s.name], errors="coerce").astype(float)
        ref = x[ref_mask].dropna()
        if len(ref) == 0:
            out[s.name] = np.nan
            continue
        if s.scope == "industry":                     # 行业内：缩尾与百分位都只用同行业研究池股票
            g = feat["industry_sw_l1"]
            xw = x.copy()
            for _, idx in g.groupby(g).groups.items():
                r = x.loc[idx][ref_mask.loc[idx]].dropna()
                if len(r):
                    xw.loc[idx] = x.loc[idx].clip(r.quantile(w), r.quantile(1 - w))
            p = pct_vs_ref_grouped(xw, g, ref_mask, min_peers)
        else:
            xw = x.clip(ref.quantile(w), ref.quantile(1 - w))
            p = pct_vs_ref(xw, xw[ref_mask])
        out[s.name] = p if s.direction > 0 else 1 - p
    return out


def score_frame(feat: pd.DataFrame, cfg: dict | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """返回 (评分表, 否决长表)。评分表每行一只股票：各维分数、覆盖率、可用子项数、前 3 驱动子项（JSON）、合成占位、否决汇总。"""
    cfg = cfg or load_cfg()
    sc = cfg["score"]
    weights = {k: float(v) for k, v in (sc.get("weights") or {}).items()}
    unknown = set(weights) - set(REGISTRY)
    if unknown:
        raise ValueError(f"weights for unknown features: {sorted(unknown)}")
    sub = subscores(feat, cfg)
    out = pd.DataFrame(index=feat.index)
    out["as_of"] = feat["as_of"]
    out["in_pool"] = feat["in_pool"]
    out["industry_sw_l1"] = feat["industry_sw_l1"]
    k = int(sc["top_drivers"])
    for p in PILLARS:
        specs = scored_specs(p)
        names = [s.name for s in specs]
        W = np.array([weights.get(n, 1.0) for n in names])
        S = sub[names].to_numpy(dtype=float)
        avail = np.isfinite(S)
        wa = (avail * W).sum(1)
        cov = wa / W.sum()
        with np.errstate(invalid="ignore", divide="ignore"):
            score = np.where(avail, S * W, 0.0).sum(1) / wa * 100
            contrib = np.where(avail, (S - 0.5) * W, np.nan) / wa[:, None] * 100
        ok = cov >= float(sc["min_coverage"])
        out[f"score_{p}"] = np.where(ok, score, np.nan)
        out[f"coverage_{p}"] = cov
        out[f"n_{p}"] = [f"{int(a)}/{len(names)}" for a in avail.sum(1)]
        drivers = []
        vals = feat[names]
        for r in range(len(out)):
            if not ok[r]:
                drivers.append(None)
                continue
            c = contrib[r]
            order = [j for j in np.argsort(-np.nan_to_num(np.abs(c), nan=-1.0)) if np.isfinite(c[j])][:k]
            drivers.append(json.dumps([{"feature": names[j], "value": _num(vals.iat[r, j]), "subscore": round(float(S[r, j]), 4),
                                        "direction": REGISTRY[names[j]].direction,
                                        "contribution": round(float(c[j]), 2)} for j in order], ensure_ascii=False))
        out[f"drivers_{p}"] = drivers
    sp = out[[f"score_{p}" for p in PILLARS]]
    n_ok = sp.notna().sum(1)
    out["composite_eqw"] = sp.mean(axis=1).where(n_ok >= int(sc["composite_min_pillars"]))
    out["composite_label"] = COMPOSITE_LABEL
    veto_rows, hit, unk = [], [], []
    for t, r in feat[VETO_COLS].iterrows():
        h, u = [], []
        for rule in VETO_COLS:
            v = r[rule]
            if v is None or (isinstance(v, float) and np.isnan(v)):
                u.append(rule)
            elif str(v):
                h.append(rule)
                for eid in str(v).split(";"):
                    veto_rows.append({"ticker": t, "rule": rule, "evidence_id": eid})
        hit.append(",".join(h))
        unk.append(",".join(u))
    out["veto"] = [bool(x) for x in hit]
    out["veto_rules"] = hit
    out["veto_unknown"] = unk
    veto = pd.DataFrame(veto_rows, columns=["ticker", "rule", "evidence_id"])
    veto.insert(0, "as_of", feat["as_of"].iloc[0] if len(feat) else None)
    out.index.name = "ticker"
    return out, veto


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if not np.isfinite(f) else round(f, 6)


def scores_dir(rule_version: str | None = None):
    return PILLARS_OUT / "scores" / (rule_version or load_cfg()["rule_version"])


def build_scores(as_of: str | None = None, all_dates: bool = False, log=print) -> list[str]:
    """读已写出的特征文件，写评分与否决表（已存在的不重写）。"""
    cfg = load_cfg()
    fd, od = features_dir(cfg["rule_version"]), scores_dir(cfg["rule_version"])
    dates = [p.stem for p in sorted(fd.glob("2*.parquet"))] if all_dates else [str(pd.Timestamp(as_of).date())]
    done = []
    for d in dates:
        p = od / f"{d}.parquet"
        if p.exists():
            continue
        feat = load_features(d, cfg["rule_version"])
        sc, veto = score_frame(feat, cfg)
        write_new(p, sc)
        write_new(od / f"{d}.veto.parquet", veto)
        write_json(od / f"{d}.manifest.json", {
            "as_of": d, "rule_version": cfg["rule_version"], "cfg_hash": cfg_hash(cfg), "git_head": git_head(),
            "features_file": str(fd / f"{d}.parquet"), "n_rows": int(len(sc)), "n_pool": int(sc["in_pool"].sum()),
            "n_veto": int(sc["veto"].sum()), "composite": COMPOSITE_LABEL, "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "pillar_coverage_pool": {pp: float(sc.loc[sc["in_pool"], f"score_{pp}"].notna().mean()) for pp in PILLARS}})
        done.append(d)
        log(f"[scores] wrote {p}")
    return done


def load_scores(as_of: str, rule_version: str | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    od = scores_dir(rule_version)
    d = str(pd.Timestamp(as_of).date())
    p = od / f"{d}.parquet"
    if not p.exists():
        raise FileNotFoundError(str(p))
    v = od / f"{d}.veto.parquet"
    return pd.read_parquet(p), (pd.read_parquet(v) if v.exists() else pd.DataFrame(columns=["as_of", "ticker", "rule", "evidence_id"]))
