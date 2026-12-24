"""从冷备份包（``*.tar.zst``）里流式取出需要的表。包有几百 MB 到 1 GB，不整包解压。"""
from __future__ import annotations

import subprocess
import tarfile
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import IO

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from quantmind.features.analyst_revision import _RATING_MAP
from quantmind.research.a1min.lake_nonprice import to_ymd

#: 包名 → {输出名: 包内路径的结尾（单个文件），或以 / 结尾的目录}
MEMBERS: dict[str, dict[str, str]] = {
    "B04_purchased_derived.tar.zst": {"report_rc": "events_purchased/xianyu_20261022/report_rc_extended.parquet",
                                      "report_text": "events_purchased/xianyu_20261022/research_report.parquet"},
    "B05_lake_pit.tar.zst": {k: f"data/lake_pit/{k}.parquet" for k in ("income", "balancesheet", "cashflow", "fina_indicator")},
    "B01_events_parts.tar.zst": {"express": "events/_parts/express/", "forecast": "events/_parts/forecast/"},
    "B02_lake_text.tar.zst": {"filing_text": "lake/text/cninfo/_parts/"},
}
#: 备份时生成的校验值（与包同目录的 .sha256 文件一致）
SHA256: dict[str, str] = {
    "B01_events_parts.tar.zst": "17f28f0a3d2f8844688a2c1d3bc06c2cf6e732a0dc9b3d2ad1d3759ef41a529f",
    "B02_lake_text.tar.zst": "b8a8ad4938cc47bd0a5dbe1882c5c983f38a066945122d39ad8b65fe09bf1a98",
    "B04_purchased_derived.tar.zst": "51472911b521a615fdbc299eee9233ebf34bd65292f75cf162bb79acafd79382",
    "B05_lake_pit.tar.zst": "4b11297293ef59b48e69f76848b31c493581e7ab588f836cdffce78bc5520087",
}
RC_COLS = ["ts_code", "report_date", "org_name", "quarter", "np", "eps", "rating", "max_price", "min_price", "version_conflict"]
REPORT_TEXT_COLS = ["ts_code", "name", "trade_date", "title", "abstr"]
FILING_COLS = ["secCode", "secName", "announcementTitle", "publish_ts_bj"]


def open_zst(path: Path) -> IO[bytes]:
    """有 zstandard 包就用它，否则用系统的 zstd 命令。"""
    try:
        import zstandard
    except ImportError:
        return subprocess.Popen(["zstd", "-dc", "--long=31", str(path)], stdout=subprocess.PIPE).stdout
    return zstandard.ZstdDecompressor(max_window_size=2**31).stream_reader(open(path, "rb"))


def extract(pack: Path, members: Mapping[str, str], out: Path) -> dict[str, list[Path]]:
    """取出 ``members`` 指定的文件；目录型的取其下全部 parquet。单个文件缺失就报错。取齐后立即停止读包。"""
    got: dict[str, list[Path]] = {k: [] for k in members}
    single = {k for k, v in members.items() if not v.endswith("/")}
    with open_zst(pack) as f, tarfile.open(fileobj=f, mode="r|") as tar:
        for m in tar:
            hit = next((k for k, v in members.items() if (m.name.endswith(v) if k in single else v in m.name)), None)
            if hit is None:
                if all(got.values()):                     # 包内按路径排序：该有的都有了，又走到别的目录，就不必再读
                    break
                continue
            if not (m.isfile() and m.name.endswith(".parquet")):
                continue
            p = out / hit / Path(m.name).name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(tar.extractfile(m).read())
            got[hit].append(p)
    missing = [k for k, v in got.items() if not v]
    if missing:
        raise FileNotFoundError(f"{Path(pack).name}: {missing} not found")
    return got


def compact_reports(t: pd.DataFrame) -> pd.DataFrame:
    """研报盈利预测 → 训练要用的列。去掉版本冲突的行（同一报告有多个版本，无法判断当时是哪个）。

    ``fy``：预测的会计年度，只认年度预测（YYYYQ4）；没有盈利预测的报告记 0，只用于计数和评级。"""
    t = t[~t["version_conflict"].astype(bool)]
    q = t["quarter"].astype("string").fillna("")
    fy = pd.to_numeric(q.str.slice(0, 4).where(q.str.endswith("Q4")), errors="coerce").fillna(0)
    hi, lo = (pd.to_numeric(t[c], errors="coerce") for c in ("max_price", "min_price"))
    tp = pd.concat([hi.where(hi > 0), lo.where(lo > 0)], axis=1).mean(axis=1)
    out = pd.DataFrame({"code": pd.to_numeric(t["ts_code"].astype("string").str.slice(0, 6), errors="coerce"), "date": to_ymd(t["report_date"]),
                        "org": t["org_name"].astype("string").fillna("").astype("category"), "fy": fy,
                        "np": pd.to_numeric(t["np"], errors="coerce"), "eps": pd.to_numeric(t["eps"], errors="coerce"),
                        "rating": t["rating"].astype("string").str.strip().map(_RATING_MAP), "tp": tp})
    out = out[out["code"].notna() & (out["date"] > 0) & (out["org"] != "")]
    y = out["date"] // 10000
    out.loc[~out["fy"].between(y - 1, y + 3), ["fy", "np", "eps"]] = [0, np.nan, np.nan]
    out = out.astype({"code": "int32", "date": "int32", "fy": "int16", "np": "float32", "eps": "float32", "rating": "float32", "tp": "float32"})
    return out.sort_values(["date", "code"]).reset_index(drop=True)


def read_columns(files: Iterable[Path], cols: list[str]) -> Iterator[pd.DataFrame]:
    """逐个读 ``cols``；没有公告的日子可能存成无列的空文件，跳过；有行却缺列就报错。"""
    for f in files:
        meta = pq.read_metadata(f)
        if meta.num_rows:
            yield pd.read_parquet(f, columns=cols)


def write_parts(d: pd.DataFrame, folder: Path, name: str, max_mb: float = 7.0) -> list[Path]:
    """写成若干个不超过 ``max_mb`` 的 parquet（Drive 接口有单文件上限）。"""
    folder.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        files = [folder / f"{name}_{i:02d}of{n:02d}.parquet" for i in range(n)]
        for f, idx in zip(files, np.array_split(np.arange(len(d)), n), strict=True):
            d.iloc[idx].to_parquet(f, index=False, compression="zstd")
        big = max(f.stat().st_size for f in files) / 1e6
        if big <= max_mb:
            return files
        for f in files:
            f.unlink()
        n = int(np.ceil(n * big / max_mb * 1.05))


def read_parts(folder: Path, name: str) -> pd.DataFrame:
    files = sorted(Path(folder).glob(f"{name}_*of*.parquet"))
    if not files or len(files) != int(files[0].stem.rsplit("of", 1)[1]):
        raise FileNotFoundError(f"{folder}/{name}: {len(files)} parts")
    return pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)


__all__ = ["FILING_COLS", "MEMBERS", "RC_COLS", "REPORT_TEXT_COLS", "SHA256", "compact_reports", "extract", "read_columns", "read_parts", "write_parts"]
