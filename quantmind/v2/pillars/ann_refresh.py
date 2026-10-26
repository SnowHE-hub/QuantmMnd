"""quantmind.v2.pillars.ann_refresh — 早盘公告增量刷新（D3b）：上一交易日收盘后到当天 09:00 之间新可用的巨潮公告.

为什么单独做：每日运行（D3a）在生产日运行之后（当晚）才处理当天公告；D1 盘前作战需要在开盘前看到
"昨天收盘后到今早 09:00"新出的公告，尤其是立案、退市风险这类事件否决。规则：
1. 只读 qm-t031 / 每日运行写的巨潮元数据分区（data/lake/text/cninfo/_parts/<YYYYMMDD>.parquet），不改抓取；
2. 时点用平台的 announcementTime（毫秒，北京时间；带时分秒，是实测口径、非官方定义）。窗口 = 按 A1 规则 2
   （common.avail_cninfo）"首个可用交易日 = D"的公告，且带时分的必须 <= D 09:00：
   - 上一交易日 15:00 之后、周末 / 节假日、D 当天 09:00 之前的带时分公告 → 进窗口；
   - 只有日期（00:00:00）的公告按"次日可用"：日期在 D 之前 → 可用日 D，进窗口；日期就是 D → 可用日 D+1，不进（另计数）；
3. 只用 09:00 之前已经抓到的记录（fetched_at <= 截止），重跑同一天结果可复现；同一公告多次抓取按 announcementId 去重，
   保留截止前最后一次抓取，抓取次数写在 n_fetches；
4. 分类器与旁路相同（configs/line_a_v2/ann_classifier.json 的 MacBERT，全量、不加预筛）；内存紧（可用内存低于阈值）
   或模型加载失败时用标题规则，产物每行 source 列和清单 classifier 段标明 rule 与原因；规则也失败时仍输出标题，
   分类列为空，清单记录错误、rc 1；
5. 事件否决用与 pillars-v4 完全相同的判定（events.ann_flags：立案、退市风险），另标 ST / 风险警示类（提示，不是否决），
   命中的行另存 veto_<时间>.parquet，供 D1"盘前新公告"显示；
6. 只追加：每次运行写 premarket_ann/<D>/ann_<时间>.parquet、veto_<时间>.parquet、manifest_<时间>.json，从不覆盖。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path

import pandas as pd

from quantmind.v2.pillars.common import (
    LAKE,
    OUT,
    Calendar,
    avail_cninfo,
    file_sig,
    git_head,
    load_cfg,
    write_json,
    write_parquet,
)

PARTS = LAKE / "text/cninfo/_parts"
PREMARKET_OUT = OUT / "premarket_ann"
CUTOFF = "09:00:00"
MIN_MEM_MB_FOR_MODEL = 2000                 # 可用内存低于它时 auto 模式改用标题规则（MacBERT 在 CPU 上约 1 GB）
COLS = ["announcementId", "ticker", "sec_code", "sec_name", "title", "announcement_time_ms", "publish_ts_bj", "has_time",
        "ann_day", "avail", "fetched_at", "n_fetches", "event_type", "types", "stage", "importance", "is_summary_or_meta",
        "source", "veto_investigation", "veto_delisting_risk", "st_warning", "in_pool_prev", "adjunct_url"]


# ---------------------------------------------------------------- 读取与窗口
def bj_naive(ms: pd.Series) -> pd.Series:
    """毫秒时间戳 → 北京时间（不带时区）。"""
    return pd.to_datetime(pd.to_numeric(ms, errors="coerce"), unit="ms", utc=True).dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)


def bj_parse(s: pd.Series) -> pd.Series:
    """带时区的字符串（如 2026-10-23T22:51:46+08:00）→ 北京时间（不带时区）；解析不了为 NaT。"""
    return pd.to_datetime(s, utc=True, errors="coerce", format="ISO8601").dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)


def read_parts(days: list[pd.Timestamp], parts_dir: Path = PARTS) -> tuple[pd.DataFrame, dict]:
    frames, sigs = [], {}
    for d in days:
        p = parts_dir / f"{d:%Y%m%d}.parquet"
        if not p.exists():
            sigs[f"{d:%Y%m%d}"] = None
            continue
        sigs[f"{d:%Y%m%d}"] = file_sig(p)
        frames.append(pd.read_parquet(p))
    return (pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()), sigs


def window(raw: pd.DataFrame, d, cal: Calendar, cutoff: str = CUTOFF, cninfo_cutoff: str = "15:00:00") -> tuple[pd.DataFrame, dict]:
    """规则 2、3：返回窗口内（首个可用交易日 = d，带时分的 <= d cutoff，抓取时间 <= d cutoff）的去重公告，以及计数。"""
    d = pd.Timestamp(d).normalize()
    cut_ts = d + pd.Timedelta(cutoff)
    st = {"rows_read": int(len(raw))}
    if raw.empty:
        return pd.DataFrame(columns=COLS[:12] + ["adjunct_url"]), st | {"after_dedup": 0, "in_window": 0, "latest_fetch_bj": None}
    x = raw.copy()
    for c in ("secCode", "secName", "adjunctUrl", "announcementTime", "publish_ts_bj", "fetched_at"):
        if c not in x:
            x[c] = None
    x["announcementId"] = x["announcementId"].astype(str)
    ts = bj_naive(x["announcementTime"])
    ts = ts.fillna(bj_parse(x["publish_ts_bj"]))           # announcementTime 缺失时退回 publish_ts_bj（同一来源换算）
    x["_ts"] = ts
    x["_fetched"] = bj_parse(x["fetched_at"])
    late = x["_fetched"] > cut_ts
    st["fetched_after_cutoff"] = int(late.sum())
    x = x[~late]
    st["latest_fetch_bj"] = None if x["_fetched"].isna().all() else str(x["_fetched"].max())
    st["fetched_at_missing"] = int(x["_fetched"].isna().sum())
    n = x.groupby("announcementId")["announcementId"].transform("size")
    x = x.assign(n_fetches=n).sort_values(["announcementId", "_fetched"], na_position="first")
    x = x.drop_duplicates("announcementId", keep="last")
    st["after_dedup"] = int(len(x))
    x = x.dropna(subset=["_ts"])
    day, av = avail_cninfo(x["_ts"].dt.strftime("%Y-%m-%dT%H:%M:%S"), cal, cninfo_cutoff)
    has_time = (x["_ts"] - day) > pd.Timedelta(0)
    st["date_only_dated_today_deferred"] = int(((~has_time) & (day == d)).sum())
    st["timed_after_cutoff"] = int((has_time & (x["_ts"] > cut_ts) & (day == d)).sum())
    keep = (av == d) & (~has_time | (x["_ts"] <= cut_ts))
    x = x[keep.to_numpy()].copy()
    x["ann_day"], x["avail"], x["has_time"] = day[keep], av[keep], has_time[keep]
    st["in_window"] = int(len(x))
    from quantmind.line_a.event_monitor import cninfo_ts_code
    out = pd.DataFrame({
        "announcementId": x["announcementId"],
        "ticker": x["secCode"].map(cninfo_ts_code),
        "sec_code": x["secCode"], "sec_name": x["secName"],
        "title": x["announcementTitle"].astype(str).str.strip(),
        "announcement_time_ms": pd.to_numeric(x["announcementTime"], errors="coerce").astype("Int64"),
        "publish_ts_bj": x["_ts"], "has_time": x["has_time"].astype(bool), "ann_day": x["ann_day"], "avail": x["avail"],
        "fetched_at": x["_fetched"], "n_fetches": x["n_fetches"].astype(int), "adjunct_url": x["adjunctUrl"]})
    return out.sort_values(["publish_ts_bj", "announcementId"]).reset_index(drop=True), st


# ---------------------------------------------------------------- 分类
def mem_available_mb() -> float | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024
    except OSError:
        return None
    return None


def make_classifier(mode: str, mem_mb: float | None = None):
    """返回 (分类器, 说明)。mode: auto / model / rule。"""
    from quantmind.line_a.evidence.ann_classifier import ADOPTION, TitleClassifier
    info: dict = {"requested": mode, "mem_available_mb": None if mem_mb is None else round(mem_mb)}
    if mode == "auto" and mem_mb is not None and mem_mb < MIN_MEM_MB_FOR_MODEL:
        info["reason"] = f"MemAvailable {mem_mb:.0f} MB < {MIN_MEM_MB_FOR_MODEL} MB"
        mode = "rule"
    if mode == "rule":
        c = TitleClassifier(None, None)
        c.degraded = info.get("reason", "rule requested")
        return c, info
    os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")
    c = TitleClassifier.from_adoption(ADOPTION)
    info["adoption"] = file_sig(ADOPTION)
    info["version"], info["model_dir"] = c.version, str(c.model_dir)
    return c, info


def classify(df: pd.DataFrame, clf, info: dict) -> tuple[pd.DataFrame, dict]:
    """规则 4、5：分类 + 否决标记。分类器抛错时保留标题、分类列为空，info["error"] 记原因。"""
    out = df.copy()
    try:
        cls = clf.classify(out["title"].tolist()) if len(out) else []
        info["mode"] = "rule" if clf.degraded else "model"
        if clf.degraded:
            info.setdefault("reason", clf.degraded)
        out["event_type"] = [c.event_type for c in cls]
        out["types"] = ["|".join(c.types) for c in cls]
        out["stage"] = [c.stage for c in cls]
        out["importance"] = [c.importance for c in cls]
        out["is_summary_or_meta"] = [bool(c.is_summary_or_meta) for c in cls]
        out["source"] = [c.source for c in cls]
    except Exception as e:  # noqa: BLE001  分类失败：标题照样给 D1，清单记错误
        info["mode"] = "failed"
        info["error"] = f"{type(e).__name__}: {e}"[:1000]
        info["traceback"] = traceback.format_exc(limit=4)[-1500:]
        for c in ("event_type", "types", "stage", "importance", "source"):
            out[c] = None
        out["is_summary_or_meta"] = None
        out["veto_investigation"] = out["veto_delisting_risk"] = out["st_warning"] = None
        return out, info
    from quantmind.v2.pillars.events import ann_flags
    cfg = load_cfg()
    if len(out):
        f = ann_flags(out, cfg)
        types = out["types"].fillna("").astype(str).str.split("|")
        out["veto_investigation"] = f["inv_t"].astype(bool).to_numpy()
        out["veto_delisting_risk"] = f["dl_t"].astype(bool).to_numpy()
        out["st_warning"] = (types.map(lambda ts: "st_change" in ts) & (out["stage"] != "lifted")).to_numpy()
    else:
        out["veto_investigation"] = out["veto_delisting_risk"] = out["st_warning"] = pd.Series(dtype=bool)
    return out, info


# ---------------------------------------------------------------- 主流程
def new_stamp(od: Path) -> str:
    """只追加：时间戳已被占用（同一秒跑两次）就加序号。"""
    ts = time.strftime("%Y%m%dT%H%M%S")
    s, i = ts, 1
    while any(od.glob(f"*_{s}.*")):
        s, i = f"{ts}-{i}", i + 1
    return s


def run(d, *, cutoff: str = CUTOFF, mode: str = "auto", parts_dir: Path = PARTS, out_root: Path | None = None,
        cal: Calendar | None = None, mem_mb: float | None = None, pool_fn=None) -> dict:
    """D（交易日）早盘刷新一次，返回清单（并写盘）。"""
    d = pd.Timestamp(d).normalize()
    cal = cal or Calendar.load()
    prev = cal.shift(d, -1)
    od = (out_root or PREMARKET_OUT) / str(d.date())
    od.mkdir(parents=True, exist_ok=True)
    stamp = new_stamp(od)
    man: dict = {"date": str(d.date()), "prev_trading_day": str(prev.date()), "cutoff_bj": f"{d.date()} {cutoff}",
                 "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "git_head": git_head(), "rc": 0,
                 "rule": "首个可用交易日 = D（A1 规则 2，15:00 盘中截止）且带时分的 <= D 09:00；只用截止前抓到的记录；按 announcementId 去重"}
    try:
        days = list(pd.date_range(prev, d, freq="D"))
        raw, sigs = read_parts(days, parts_dir)
        man["inputs"] = sigs
        df, st = window(raw, d, cal, cutoff)
        man["counts"] = st
        man["latest_fetch_bj"] = st.get("latest_fetch_bj")      # 截止前最后一次抓取：D1 显示"数据截至"
        mem = mem_available_mb() if mem_mb is None else mem_mb
        try:
            clf, info = make_classifier(mode, mem)
        except Exception as e:  # noqa: BLE001  模型配置都读不到：退到规则
            from quantmind.line_a.evidence.ann_classifier import TitleClassifier
            clf, info = TitleClassifier(None, None), {"requested": mode, "reason": f"{type(e).__name__}: {e}"[:300]}
            clf.degraded = info["reason"]
        df, info = classify(df, clf, info)
        man["classifier"] = info
        if info["mode"] == "failed":
            man["rc"] = 1
        try:
            pool = set((pool_fn or _pool)(prev))
            df["in_pool_prev"] = df["ticker"].isin(pool)
            man["pool"] = {"as_of": str(prev.date()), "n": len(pool)}
        except Exception as e:  # noqa: BLE001  研究池拿不到不影响公告本身
            df["in_pool_prev"] = None
            man["pool"] = {"as_of": str(prev.date()), "error": f"{type(e).__name__}: {e}"[:300]}
        df = df.reindex(columns=COLS)
        vmask = df[["veto_investigation", "veto_delisting_risk", "st_warning"]].eq(True).any(axis=1)
        veto = df[vmask].reset_index(drop=True)
        pa, pv = od / f"ann_{stamp}.parquet", od / f"veto_{stamp}.parquet"
        write_parquet(pa, df)
        write_parquet(pv, veto)
        man["outputs"] = {"ann": file_sig(pa), "veto": file_sig(pv)}
        man["n_ann"], man["n_veto_rows"] = int(len(df)), int(len(veto))
        flags = ("veto_investigation", "veto_delisting_risk", "st_warning")
        man["veto_hits"] = [{k: (bool(v) if k in (*flags, "has_time") else None if pd.isna(v) else str(v)) for k, v in r.items()}
                            for r in veto[["ticker", "sec_name", "title", "publish_ts_bj", "has_time", "announcementId",
                                           *flags]].to_dict("records")]
    except Exception as e:  # noqa: BLE001  读取 / 窗口出错：只记录
        man["rc"] = 1
        man["error"] = f"{type(e).__name__}: {e}"[:2000]
        man["traceback"] = traceback.format_exc(limit=4)[-2000:]
    man["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    write_json(od / f"manifest_{stamp}.json", man)
    return man


def _pool(d) -> list[str]:
    from quantmind.v2.pillars.common import research_pool
    return research_pool(d)[0]


def today_bj() -> pd.Timestamp:
    return pd.Timestamp.now(tz="Asia/Shanghai").tz_localize(None).normalize()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="交易日 D（北京时间日期）；缺省 = 今天（北京时间）")
    ap.add_argument("--cutoff", default=CUTOFF)
    ap.add_argument("--classifier", choices=("auto", "model", "rule"), default="auto")
    a = ap.parse_args(argv)
    d = pd.Timestamp(a.date) if a.date else today_bj()
    cal = Calendar.load()
    if not cal.is_open(d):
        print(f"{d.date()} is not a trading day; nothing to do")
        return 0
    m = run(d, cutoff=a.cutoff, mode=a.classifier, cal=cal)
    print(json.dumps({k: m.get(k) for k in ("date", "rc", "n_ann", "n_veto_rows", "counts", "latest_fetch_bj", "error")}
                     | {"classifier": (m.get("classifier") or {}).get("mode")}, ensure_ascii=False, default=str))
    return int(m["rc"])


if __name__ == "__main__":
    sys.exit(main())
