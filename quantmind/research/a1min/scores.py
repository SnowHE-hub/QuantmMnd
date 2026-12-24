"""冻结分数 → 引擎输入（as_of, ticker, score），以及留出期门禁。

分数文件的列：``code``（整数，去掉前导零）、``date``（整数 YYYYMMDD）、``score``（uint8，0–250，当日全市场分位）。
分数文件不进仓库，仓库里只登记 sha256；对不上就报错，不评估。

留出期：``as_of ≥ 2025-07-01`` 的任何数据（分数、价格）在这里一律拒绝。解锁只有一条路：
``load_authorisation`` 读到用户本人签过字、并写明分数与价格文件 sha256 的登记文件，且结果文件还不存在。
"""
from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import yaml

HOLDOUT_FROM = pd.Timestamp("2025-07-01")

#: v1（配置冻结于 2026-12-24T07:22:17Z，只在 2016–2020 上选定）的分数文件
V1_FILES: dict[str, str] = {
    "v1_scores_2016_2019.parquet": "fefe59854061d3f7cd1c92ea971a14e1a36e8446d9b2ab13d709035dc1ad6ae8",
    "v1_scores_2020_2022.parquet": "b8152afbdcbfff2e2afccfb38ecfcc2f48b8af531edbde102a0e050f2b80fcf7",
    "v1_scores_2023_2025H1.parquet": "cc9eb92db6ef38cc6f818ade29174eb7d4040b457f943afaa3e811672d593d23",
}


class HoldoutLockedError(RuntimeError):
    """数据落在留出期，而没有有效的签字登记。"""


class ChecksumError(RuntimeError):
    """文件与登记的 sha256 不一致。"""


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def to_ts_code(code: int | str) -> str:
    """6 位代码（可缺前导零）→ Tushare 代码：6 开头 .SH；4 / 8 / 92 开头 .BJ；其余 .SZ。"""
    c = str(code).strip().zfill(6)
    if len(c) != 6 or not c.isdigit():
        raise ValueError(f"not a 6-digit stock code: {code!r}")
    if c[0] == "6":
        return c + ".SH"
    if c[0] in "48" or c[:2] == "92":
        return c + ".BJ"
    return c + ".SZ"


def assert_before_holdout(dates: Iterable, what: str) -> None:
    """``dates`` 里只要有一天 ≥ 留出期起点就拒绝。"""
    d = pd.to_datetime(pd.Series(list(dates)))
    if len(d) and d.max() >= HOLDOUT_FROM:
        raise HoldoutLockedError(f"{what} reaches {d.max().date()}, holdout starts {HOLDOUT_FROM.date()}")


def _to_timestamp(yyyymmdd: pd.Series) -> pd.Series:
    u = pd.unique(yyyymmdd)
    m = dict(zip(u, pd.to_datetime(pd.Series(u).astype(str), format="%Y%m%d"), strict=True))
    return yyyymmdd.map(m)


def read_score_file(path: Path | str, sha256: str | None, start: pd.Timestamp, end: pd.Timestamp,
                    *, column: str = "score") -> pd.DataFrame:
    """读一个分数文件里 [start, end] 的行。先核对 sha256，再确认整份文件都在留出期之前。"""
    path = Path(path)
    if sha256 is not None and (got := sha256_file(path)) != sha256:
        raise ChecksumError(f"{path.name}: sha256 {got[:16]}… is not the registered {sha256[:16]}…")
    dates = pq.read_table(path, columns=["date"]).column(0).to_numpy()
    if len(dates) and int(dates.max()) >= int(HOLDOUT_FROM.strftime("%Y%m%d")):
        raise HoldoutLockedError(f"{path.name} contains {int(dates.max())}, holdout starts {HOLDOUT_FROM.date()}")
    lo, hi = int(start.strftime("%Y%m%d")), int(end.strftime("%Y%m%d"))
    d = pq.read_table(path, columns=["code", "date", column],
                      filters=[("date", ">=", lo), ("date", "<=", hi)]).to_pandas()
    codes = {c: to_ts_code(c) for c in pd.unique(d["code"])}
    out = pd.DataFrame({"as_of": _to_timestamp(d["date"]), "ticker": d["code"].map(codes),
                        "score": d[column].astype("float64")})
    return out.dropna(subset=["score"])


def load_scores(folder: Path | str, files: Mapping[str, str | None], start, end, *,
                column: str = "score") -> pd.DataFrame:
    """按登记的文件清单读分数；同一 (as_of, ticker) 重复即报错。"""
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    assert_before_holdout([end], "requested score window")
    parts = [read_score_file(Path(folder) / n, h, start, end, column=column) for n, h in files.items()]
    out = pd.concat([p for p in parts if len(p)], ignore_index=True)
    if out.duplicated(["as_of", "ticker"]).any():
        raise ValueError("duplicate (as_of, ticker) rows across score files")
    return out.sort_values(["as_of", "ticker"], ignore_index=True)


def rank_average(members: Mapping[str, pd.DataFrame]) -> pd.DataFrame:
    """各成员先做当日截面分位，再等权平均；只保留所有成员都有分数的行。"""
    s = []
    for name, d in members.items():
        r = d.groupby("as_of")["score"].rank(pct=True)
        s.append(pd.Series(r.to_numpy(), index=pd.MultiIndex.from_frame(d[["as_of", "ticker"]]), name=name))
    m = pd.concat(s, axis=1, join="inner")
    return m.mean(axis=1).rename("score").reset_index().sort_values(["as_of", "ticker"], ignore_index=True)


# ---------------------------------------------------------------- 留出期：签字登记
_SIGN_FIELDS = ("approved_by", "approved_on", "model_id", "variant", "window_start", "window_end")


def load_authorisation(path: Path | str, *, score_files: Iterable[Path | str], price_file: Path | str,
                       result_file: Path | str) -> dict:
    """读留出期登记文件开头的 YAML 段（两行 ``---`` 之间）并逐项核对；任何一项不满足都抛 HoldoutLockedError。

    - 必填项都有值（未签字的草稿是空值，会被拒绝）；
    - 分数文件与价格文件的 sha256 与登记一致；
    - ``result_file`` 还不存在：留出期只用一次。
    """
    text = Path(path).read_text(encoding="utf-8")
    parts = text.split("---", 2)
    if len(parts) < 3 or parts[0].strip():
        raise HoldoutLockedError(f"{Path(path).name}: no YAML header")
    meta = yaml.safe_load(parts[1]) or {}
    empty = [k for k in _SIGN_FIELDS if meta.get(k) in (None, "")]
    if empty:
        raise HoldoutLockedError(f"{Path(path).name}: not signed, empty fields {empty}")
    if Path(result_file).exists():
        raise HoldoutLockedError(f"{Path(result_file).name} already exists: the holdout is used once")
    want = {str(k): str(v) for k, v in (meta.get("score_sha256") or {}).items()}
    got = {Path(p).name: sha256_file(p) for p in score_files}
    if want != got:
        raise HoldoutLockedError("score files differ from the signed registration")
    if str(meta.get("price_sha256")) != sha256_file(price_file):
        raise HoldoutLockedError("price file differs from the signed registration")
    lo, hi = pd.Timestamp(str(meta["window_start"])), pd.Timestamp(str(meta["window_end"]))
    if not (HOLDOUT_FROM <= lo < hi):
        raise HoldoutLockedError(f"window {lo.date()}..{hi.date()} is not inside the holdout")
    return {**meta, "window_start": lo, "window_end": hi}


__all__ = ["HOLDOUT_FROM", "V1_FILES", "ChecksumError", "HoldoutLockedError", "assert_before_holdout",
           "load_authorisation", "load_scores", "rank_average", "read_score_file", "sha256_file", "to_ts_code"]
