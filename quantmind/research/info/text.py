"""研报摘要与公告标题的文本分：字符 n-gram TF-IDF + 岭回归，逐年走步训练。

不用任何预训练语言模型打分：大模型读过后来发生的事，拿它给过去的文本判好坏会偷看答案。这里的模型只见过测试年之前的文本和收益。
文本里去掉股票简称、把数字换成占位符，避免模型记住"哪只股票涨过"。
"""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd

from quantmind.research.a1min.lake_nonprice import to_ymd
from quantmind.research.info.analyst import _mean
from quantmind.research.info.panel import Panel

MAX_CHARS = 300
MAX_TRAIN_DOCS = 300_000
WINDOWS = {"report": (20, 60), "filing": (5, 20)}           # 研报慢、公告快；单位：交易日
FEATURES: dict[str, str] = {
    "txt_rep_20": "近 20 日研报摘要的文本分均值", "txt_rep_60": "近 60 日研报摘要的文本分均值",
    "txt_ann_5": "近 5 日公告标题的文本分均值", "txt_ann_20": "近 20 日公告标题的文本分均值", "nann_20": "近 20 日有公告的天数",
}


def clean(text: pd.Series, name: pd.Series) -> pd.Series:
    """去掉股票简称（含去空格写法），数字归一成 0，只留汉字、0、% 与正负号，截到 ``MAX_CHARS``。"""
    out = []
    for t, n in zip(text.fillna("").astype(str), name.fillna("").astype(str), strict=True):
        t = t[:MAX_CHARS * 2].replace(" ", "")
        for k in {n.replace(" ", ""), n.replace(" ", "").lstrip("*ST")} - {""}:
            t = t.replace(k, "")
        out.append(t)
    x = pd.Series(out, index=text.index, dtype="string")
    x = x.str.replace(r"[0-9０-９][0-9０-９.,，]*", "0", regex=True).str.replace(r"[^\u4e00-\u9fff0%+\-]", "", regex=True)
    return x.str.slice(0, MAX_CHARS)


def compact_report_text(t: pd.DataFrame) -> pd.DataFrame:
    """研报列表（title、abstr）→ code, date, text；没有股票代码的行业、宏观报告丢掉。"""
    code = pd.to_numeric(t["ts_code"].astype("string").str.slice(0, 6), errors="coerce")
    d = pd.DataFrame({"code": code, "date": to_ymd(t["trade_date"]), "text": clean(t["title"].fillna("") + "。" + t["abstr"].fillna(""), t["name"])})
    return _finish(d)


def compact_filing_titles(parts: Sequence[pd.DataFrame]) -> pd.DataFrame:
    """每日公告元数据 → 每只股票每天一行，当天的标题拼在一起。"""
    out = []
    for t in parts:
        code = t["secCode"].astype("string")
        t = t[code.str.match(r"^(00|30|60|68)\d{4}$").fillna(False).astype(bool)]
        if t.empty:
            continue
        d = pd.DataFrame({"code": t["secCode"].astype(int), "date": to_ymd(t["publish_ts_bj"].astype("string").str.slice(0, 10)),
                          "text": clean(t["announcementTitle"], t["secName"])})
        out.append(d.drop_duplicates().groupby(["code", "date"], as_index=False)["text"].agg(lambda x: "；".join(x)[:MAX_CHARS]))
    return _finish(pd.concat(out, ignore_index=True))


def _finish(d: pd.DataFrame) -> pd.DataFrame:
    d = d[d["code"].notna() & (d["date"] > 0) & (d["text"].str.len() >= 4)].drop_duplicates(["code", "date", "text"])
    return d.astype({"code": "int32", "date": "int32", "text": str}).sort_values(["date", "code"]).reset_index(drop=True)


def walk_forward_text(d: pd.DataFrame, target: np.ndarray, p: Panel, years: Sequence[int], horizon: int = 20, seed: int = 0) -> pd.DataFrame:
    """每年用此前标签已走完的文本训练，给当年的文本打分。``target``：[日 × 股票] 的前瞻收益分位（已减 0.5）。

    返回 a（可用日行号）、s（列号）、score，按 a 升序；没有模型可用的年份（首年）不出分。"""
    from sklearn.feature_extraction.text import HashingVectorizer, TfidfTransformer
    from sklearn.linear_model import Ridge
    a, s = p.next_row(d["date"].to_numpy()), p.cols(d["code"].to_numpy())
    k = (s >= 0) & (a < len(p.dates))
    d, a, s = d[k], a[k], s[k]
    docs = d["text"].to_numpy(object)
    vec = HashingVectorizer(analyzer="char", ngram_range=(2, 3), n_features=2**18, alternate_sign=False, norm=None, binary=True, dtype=np.float32)
    y, year, rng = target[a, s], p.dates[a] // 10000, np.random.default_rng(seed)
    score = np.full(len(d), np.nan, "float32")
    for yr in years:
        tr = np.flatnonzero((a + 1 + horizon < np.searchsorted(p.dates, yr * 10000)) & np.isfinite(y))
        te = np.flatnonzero(year == yr)
        if len(tr) < 1000 or not len(te):
            continue
        if len(tr) > MAX_TRAIN_DOCS:
            tr = np.sort(rng.choice(tr, MAX_TRAIN_DOCS, replace=False))
        tf = TfidfTransformer(sublinear_tf=True)
        m = Ridge(alpha=20.0, solver="lsqr", tol=1e-3).fit(tf.fit_transform(vec.transform(docs[tr])), y[tr])
        for b in np.array_split(te, max(len(te) // 200_000, 1)):                      # 分批向量化：公告有几百万篇，一次放不进内存
            score[b] = m.predict(tf.transform(vec.transform(docs[b])))
    out = pd.DataFrame({"a": a, "s": s, "score": score})
    return out[np.isfinite(out["score"])].sort_values(["a", "s"], kind="mergesort").reset_index(drop=True)


def text_features(kind: str, scored: pd.DataFrame, p: Panel, rows: np.ndarray) -> dict[str, np.ndarray]:
    n, tag = len(p.codes), {"report": "rep", "filing": "ann"}[kind]
    a, s, v = (scored[c].to_numpy() for c in ("a", "s", "score"))
    hi = np.searchsorted(a, rows, side="right")
    out = {}
    for w in WINDOWS[kind]:
        lo = np.searchsorted(a, rows - w, side="right")
        out[f"txt_{tag}_{w}"] = np.stack([_mean(s[i:j], v[i:j].astype("float64"), n) for i, j in zip(lo, hi, strict=True)]).astype("float32")
    if kind == "filing":
        lo = np.searchsorted(a, rows - 20, side="right")
        c = np.stack([np.bincount(s[i:j], minlength=n) for i, j in zip(lo, hi, strict=True)]).astype("float32")
        out["nann_20"] = np.where(c > 0, c, np.nan)
    return out


__all__ = ["FEATURES", "clean", "compact_filing_titles", "compact_report_text", "text_features", "walk_forward_text"]
