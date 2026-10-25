"""quantmind.v2.pillars.ann_events — 巨潮公告的逐条分类缓存（消息事件维的输入）.

为什么要缓存：旁路（event_monitor）只在每日运行时分类当天的公告，没有历史；四维特征要回填到 2021 年，
需要 2020 年以来每一条公告的类型。做法：
1. 分类器就是旁路用的 MacBERT v2.2（quantmind.line_a.evidence.ann_classifier.TitleClassifier，阈值来自
   configs/line_a_v2/ann_classifier.json），14 类以外的类型与阶段仍用标题规则（与旁路完全相同的 classify 逻辑）；
2. CPU 上模型约 30 条 / 秒，全量不可行，所以加一层高召回关键词预筛（configs/v2/pillars.yaml ann.prefilter）：
   标题不含任何预筛词时，模型的 14 类视为全否；预筛在 X4 金标准上的召回由 prefilter_check 实测并写进清单；
3. 模型不可用（降级到标题规则）时直接报错，不悄悄用规则回填历史；
4. 输出按天一个文件 ann_events/<分类器版本>/<YYYYMMDD>.parquet，已存在的不重写（换版本就换目录）。
分类只是标题 → 类型的确定性映射，不涉及收益；用 2026 年训练的分类器给 2021 年的标题分类不构成收益前视，
但模型可能学到了后来才出现的措辞，这一点在 docs/v2/pillars.md 里说明。
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

import pandas as pd

from quantmind.v2.pillars.common import (
    LAKE,
    file_sig,
    load_cfg,
    write_json,
    write_parquet,
)

CNINFO_PARTS = LAKE / "text/cninfo/_parts"
GOLD = Path("/home/lenovo/projects/quantmind/data/line_a_v2/p4/x4_v22")
KEEP_KEYWORD = re.compile(r"立案")          # 否决用的标题关键词交叉核对：分类为 other 的行只要含它也保留


def prefilter_pattern(cfg: dict | None = None) -> re.Pattern:
    lex = (cfg or load_cfg())["ann"]["prefilter"]
    return re.compile("|".join(f"(?:{v})" for v in lex.values()))


def make_classifier(cfg: dict | None = None):
    """旁路同一个 MacBERT 分类器，外面套一层预筛。模型分支只对命中预筛的标题调用。"""
    from quantmind.line_a.evidence.ann_classifier import ADOPTION, TitleClassifier
    cfg = cfg or load_cfg()
    pat = prefilter_pattern(cfg)
    batch = int(cfg["ann"]["batch"])

    class PrefilteredClassifier(TitleClassifier):
        def model_types(self, titles, batch_size: int = batch):
            cand = sorted((t for t in dict.fromkeys(titles) if pat.search(t)), key=len)   # 按长度排序，少补齐
            self.n_candidates = getattr(self, "n_candidates", 0) + len(cand)
            res = TitleClassifier.model_types(self, cand, batch_size) if cand else []
            if res is None:
                return None
            m = dict(zip(cand, res, strict=True))
            return [m.get(t, ()) for t in titles]

    base = TitleClassifier.from_adoption(ADOPTION)
    clf = PrefilteredClassifier(base.model_dir, base.thr, version=base.version, device="cpu", cache_size=10 ** 8)
    clf.prefilter_version = cfg["ann"]["prefilter_version"]
    return clf


def version_tag(clf) -> str:
    return f"{clf.version}+{clf.prefilter_version}"


def out_dir(tag: str) -> Path:
    from quantmind.v2.pillars import common
    return common.ANN_BASE / tag.replace(":", "_")


def _universe() -> set[str]:
    sb = sorted(LAKE.glob("stock_basic_full_merged_2*.parquet"))
    return set(pd.read_parquet(sb[-1], columns=["ts_code"])["ts_code"])


def _read_parts(days: list[str], universe: set[str]) -> pd.DataFrame:
    from quantmind.line_a.event_monitor import cninfo_ts_code
    frames = []
    for ymd in days:
        p = CNINFO_PARTS / f"{ymd}.parquet"
        if not p.exists():
            continue
        df = pd.read_parquet(p, columns=["announcementId", "secCode", "announcementTitle", "publish_ts_bj"])
        df["part"] = ymd
        frames.append(df)
    if not frames:
        return pd.DataFrame(columns=["announcementId", "ticker", "title", "publish_ts_bj", "part"])
    df = pd.concat(frames, ignore_index=True).drop_duplicates("announcementId", keep="last")
    df["ticker"] = df["secCode"].map(cninfo_ts_code)
    df = df[df["ticker"].isin(universe)].copy()
    df["announcementId"] = df["announcementId"].astype(str)
    df["title"] = df["announcementTitle"].astype(str).str.strip()
    return df[["announcementId", "ticker", "title", "publish_ts_bj", "part"]]


def classify_frame(df: pd.DataFrame, clf) -> pd.DataFrame:
    cls = clf.classify(df["title"].tolist())
    if clf.degraded:
        raise RuntimeError(f"announcement classifier degraded ({clf.degraded}); refusing to backfill with title rules")
    out = df.copy()
    out["event_type"] = [c.event_type for c in cls]
    out["types"] = ["|".join(c.types) for c in cls]
    out["stage"] = [c.stage for c in cls]
    out["importance"] = [c.importance for c in cls]
    out["type_rule"] = [c.type_rule for c in cls]
    out["is_summary_or_meta"] = [c.is_summary_or_meta for c in cls]
    out["source"] = [c.source for c in cls]
    keep = (out["event_type"] != "other") | out["title"].str.contains(KEEP_KEYWORD)
    return out[keep].reset_index(drop=True)


def build(start: str, end: str, log=print) -> dict:
    """把 [start, end] 每一天的巨潮公告分类并落盘（已有的跳过）。返回清单。"""
    cfg = load_cfg()
    os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")
    import torch
    torch.set_num_threads(int(cfg["ann"]["torch_threads"]))
    clf = make_classifier(cfg)
    tag = version_tag(clf)
    od = out_dir(tag)
    days = sorted(p.stem for p in CNINFO_PARTS.glob("*.parquet") if start.replace("-", "") <= p.stem <= end.replace("-", ""))
    todo = [d for d in days if not (od / f"{d}.parquet").exists()]
    log(f"[ann] {tag}: {len(days)} days in range, {len(todo)} to classify -> {od}")
    universe = _universe()
    written, n_rows, n_titles = [], 0, 0
    by_month: dict[str, list[str]] = {}
    for d in todo:
        by_month.setdefault(d[:6], []).append(d)
    for m, ds in sorted(by_month.items()):
        t0 = time.time()
        df = _read_parts(ds, universe)
        c0 = getattr(clf, "n_candidates", 0)
        res = classify_frame(df, clf) if len(df) else df
        for d in ds:
            part = res[res["part"] == d].drop(columns=["part"]) if len(res) else res
            write_parquet(od / f"{d}.parquet", part.reset_index(drop=True))
            written.append(d)
        n_rows += len(df)
        n_titles += df["title"].nunique() if len(df) else 0
        log(f"[ann] {m}: {len(df)} anns, {getattr(clf, 'n_candidates', 0) - c0} model candidates, kept {len(res)}, "
            f"{time.time() - t0:.0f}s")
    man = {"tag": tag, "classifier_version": clf.version, "model_dir": str(clf.model_dir), "thresholds": clf.thr,
           "prefilter_version": clf.prefilter_version, "prefilter": cfg["ann"]["prefilter"],
           "range": [start, end], "days_written": len(written), "first": written[:1], "last": written[-1:],
           "rows_read": n_rows, "unique_titles": n_titles,
           "adoption": file_sig(Path(__file__).resolve().parents[3] / "configs/line_a_v2/ann_classifier.json"),
           "kept_rows": "event_type != other，或标题含'立案'（否决交叉核对）"}
    if written:                                  # 没有新写的日文件（每日增量的常见情况）就不留空清单
        write_json(od / f"_manifest_{time.strftime('%Y%m%dT%H%M%S')}.json", man)
    return man


def prefilter_check(model_sample: int = 0, seed: int = 0, log=print) -> dict:
    """预筛召回：X4 金标准正例被预筛保留的比例；可选再抽样 model_sample 条被预筛排除的标题，
    用完整模型判断，估计"被预筛挡掉的模型正例"比例（如实写进清单）。"""
    import glob
    cfg = load_cfg()
    pat = prefilter_pattern(cfg)
    res: dict = {"prefilter_version": cfg["ann"]["prefilter_version"]}
    for f in ("predictions_gold_v2.parquet", "predictions_gold_hard.parquet"):
        g = pd.read_parquet(GOLD / f)
        keep = g["title"].astype(str).map(lambda t: bool(pat.search(t)))
        res[f] = {"gold_pos": int(g["y"].sum()), "gold_pos_kept": int((keep & g["y"]).sum()),
                  "model_pos": int(g["M21"].sum()), "model_pos_kept": int((keep & g["M21"]).sum())}
    parts = sorted(glob.glob(str(CNINFO_PARTS / "202*.parquet")))[::15]
    t = pd.concat([pd.read_parquet(p, columns=["announcementTitle"]) for p in parts])["announcementTitle"].astype(str)
    u = pd.Series(list(dict.fromkeys(t)))
    k = u.map(lambda x: bool(pat.search(x)))
    res["sample_unique_titles"] = int(len(u))
    res["kept_share_unique"] = float(k.mean())
    if model_sample:
        os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")
        import torch
        torch.set_num_threads(int(cfg["ann"]["torch_threads"]))
        from quantmind.line_a.evidence.ann_classifier import ADOPTION, TitleClassifier
        full = TitleClassifier.from_adoption(ADOPTION)
        ex = u[~k].sample(min(model_sample, int((~k).sum())), random_state=seed).tolist()
        mt = full.model_types(sorted(ex, key=len), batch=64)
        if mt is None:
            raise RuntimeError(f"classifier degraded: {full.degraded}")
        pos = [(t, ty) for t, ty in zip(sorted(ex, key=len), mt, strict=True) if ty]
        res["excluded_sample"] = {"n": len(ex), "model_positive": len(pos), "examples": pos[:30]}
    log(res)
    return res
