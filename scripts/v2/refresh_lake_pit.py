"""scripts/v2/refresh_lake_pit.py — 刷新 lake_pit（带版本字段的财报全量），只写新的快照目录（V2 U15）.

lake_pit（data/lake_pit/）是 2026-10-22 用 scripts/data_pipeline/fetch_fin_versions.py 一次性拉取的：
Tushare 公开接口 income / balancesheet / cashflow / fina_indicator，每只股票每个接口一次（ts_code、start_date=20190101、
end_date=当年 12-31，按公告日过滤），接口返回的每一行原样保存。之后的财报更正都看不到。本脚本用**同一套接口、字段与合成方式**
（直接复用 fetch_fin_versions 的 SPEC / universe / consolidate，不改那个脚本）重新拉一份，写到

    <data-root>/data/lake_pit_snapshots/<YYYYMMDD>/      （raw/<api>/<代码>.parquet、<api>.parquet、manifest.json、universe.json、_provenance.json）

规则：
- **不覆盖**：目标快照目录已存在就退出（rc 2）；从不写 data/lake_pit/，也不动"当前快照"指针（切换见 scripts/v2/lake_pit_pointer.py）；
- **全部取完才发布**：先拉到隐藏的暂存目录 lake_pit_snapshots/.staging_<日期>/（任何读取方都不读它；断了可以续跑），
  全部股票、全部接口都拿到、合成、通过完整性检查之后，才一次 rename 成 <日期>/。缺任何一份就不发布（rc 3），一条都不进快照目录；
- **限速**：每分钟 ≤ --rate-per-min 次（默认 12；provider 的全局最小间隔设为 60/rate 秒，单线程；重试也计在内）；
- **TLS 错误就停**：任何一次调用出现证书 / TLS 错误，立即停止（rc 4），不重试、不关证书校验、不发布；
- **给生产让路（禁跑时段）**：本机网络只扛得住约 12～15 次/分钟的 Tushare 调用，生产任务在这些时段调 Tushare：
  生产影子 cron_daily_shadow 00:30～03:00、V2 每日增量 04:30 / 07:30、v4 close 07:45 / 09:45、v4 premarket 10:30、早盘公告 11:50（AEDT）。
  --blackout（默认 BLACKOUT_DEFAULT，时区 --blackout-tz，默认 Australia/Sydney）里的时段不发起新的调用：
  每次调用之前检查，正在进行的那一次照常做完，进入时段就 sleep 到时段结束再继续；--blackout none 关闭；
- token：scripts.backfill_tushare._load_token_into_env() 从 api_key.txt 注入环境变量，不打印；导入 provider 后移除 loguru 输出。

用法：
  python scripts/v2/refresh_lake_pit.py --data-root /home/lenovo/projects/quantmind [--date 20261101] [--rate-per-min 12]
  python scripts/v2/refresh_lake_pit.py --data-root ... --max-tickers 5 --no-publish     # 试跑：只写暂存目录
  停止：在暂存目录里放一个 STOP 文件（touch .staging_<日期>/STOP），当前股票取完之后停（rc 7）；同一日期再运行即续拉。
退出码：0 已发布；2 目标已存在；3 没取完（未发布）；4 TLS 错误（未发布）；5 完整性检查不过（未发布）；6 试跑完成（未发布）；7 按请求停止（未发布）。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import ssl
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

# 同一套 SPEC / universe / consolidate（只 import，不改 fetch_fin_versions）
from scripts.data_pipeline import fetch_fin_versions as ffv  # noqa: E402,I001

SNAP_DIR = "data/lake_pit_snapshots"
CURRENT = "data/lake_pit"
TLS_WORDS = ("certificate_verify_failed", "certificate verify failed", "sslerror", "ssl:", "[ssl", "tlsv1", "wrong version number",
             "self signed certificate", "self-signed certificate", "hostname mismatch", "unable to get local issuer")
TRANSIENT_WORDS = ("频率", "rate", "limit", "timeout", "timed out", "connection", "temporarily", "503", "504", "502", "socket",
                   "remote end closed", "reset by peer", "broken pipe")


BLACKOUT_DEFAULT = "00:15-03:30,04:20-05:30,07:20-08:15,09:35-10:05,10:20-11:00,11:40-12:30"
BLACKOUT_TZ = "Australia/Sydney"


STOP_FILE = "STOP"      # 暂存目录里放这个文件：当前股票取完之后停（rc 7），暂存保留；下次运行开始时删掉它


def say(msg: str) -> None:
    """进度行：立即写出。capped.sh 把输出重定向到文件，print 默认块缓冲，几十小时的运行里日志会一直看不到进度。"""
    print(msg, flush=True)


class TLSStopError(RuntimeError):
    """证书 / TLS 错误：整次刷新停止。"""


class StopRequestedError(RuntimeError):
    """暂存目录里有 STOP 文件：人工请求停止。"""


def parse_blackout(spec: str) -> list[tuple[int, int]]:
    """"HH:MM-HH:MM,..." → [(起始分钟, 结束分钟)]（当天 0 点起算；起始 > 结束表示跨午夜）。"none" / 空 → 不设禁跑。"""
    if not spec or spec.strip().lower() == "none":
        return []
    out = []
    for part in spec.split(","):
        a, b = part.strip().split("-")
        ma, mb = (int(x.split(":")[0]) * 60 + int(x.split(":")[1]) for x in (a, b))
        if not (0 <= ma < 1440 and 0 <= mb < 1440) or ma == mb:
            raise ValueError(f"禁跑时段写法不对：{part}")
        out.append((ma, mb))
    return out


def blackout_wait(now: datetime, windows: list[tuple[int, int]]) -> float:
    """now（带时区）落在某个禁跑时段里时，返回要等到时段结束的秒数；不在时段里返回 0。相邻 / 重叠的时段连着等。"""
    total = 0.0
    t = now
    for _ in range(len(windows) + 1):
        m = t.hour * 60 + t.minute + t.second / 60 + t.microsecond / 6e7
        hit = None
        for a, b in windows:
            inside = a <= m < b if a < b else (m >= a or m < b)
            if inside:
                end = b if (a < b or m < b) else b + 1440
                hit = (end - m) * 60
                break
        if hit is None:
            return total
        total += hit
        t = t + timedelta(seconds=hit)
    return total


class Gate:
    """每次调用之前调用 wait()：在禁跑时段里就 sleep 到时段结束（clock / sleep 可在测试里替换）。"""

    def __init__(self, windows: list[tuple[int, int]], tz: str = BLACKOUT_TZ, clock=None, sleep=time.sleep, log=say):
        from zoneinfo import ZoneInfo
        self.windows, self.tz = windows, ZoneInfo(tz)
        self.clock = clock or (lambda: datetime.now(self.tz))
        self.sleep, self.log = sleep, log
        self.slept_s, self.pauses = 0.0, 0

    def wait(self) -> None:
        if not self.windows:
            return
        s = blackout_wait(self.clock(), self.windows)
        if s > 0:
            self.pauses += 1
            self.slept_s += s
            self.log(f"[refresh_lake_pit] 进入禁跑时段（{self.clock().strftime('%H:%M')} {self.tz.key}），暂停 {s / 60:.1f} 分钟，给生产任务让路")
            self.sleep(s)


def is_tls_error(e: BaseException) -> bool:
    """异常链里有 ssl.SSLError / requests 的 SSLError，或消息里有证书 / TLS 失败字样。"""
    seen = set()
    x: BaseException | None = e
    while x is not None and id(x) not in seen:
        seen.add(id(x))
        if isinstance(x, ssl.SSLError) or type(x).__name__ in ("SSLError", "SSLCertVerificationError"):
            return True
        msg = str(x).lower()
        if any(w in msg for w in TLS_WORDS):
            return True
        x = x.__cause__ or x.__context__
    return False


def is_transient(e: BaseException) -> bool:
    return isinstance(e, (TimeoutError,)) or any(w in str(e).lower() for w in TRANSIENT_WORDS)


def git_head() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def current_manifest(root: Path) -> dict | None:
    p = root / CURRENT / "manifest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def check_complete(man: dict, prev: dict | None, min_ratio: float = 0.98) -> list[str]:
    """完整性检查：每张表都有行；与当前快照比，股票数、行数都不少于 min_ratio（财报只会增加，大幅减少说明没取全）。"""
    bad = []
    for api in ffv.SPEC:
        t = man["tables"].get(api)
        if not t or t["rows"] <= 0:
            bad.append(f"{api}: 没有行")
            continue
        if prev and api in prev.get("tables", {}):
            p = prev["tables"][api]
            if t["tickers"] < min_ratio * p["tickers"]:
                bad.append(f"{api}: 股票数 {t['tickers']} < {min_ratio} × 当前快照 {p['tickers']}")
            if t["rows"] < min_ratio * p["rows"]:
                bad.append(f"{api}: 行数 {t['rows']} < {min_ratio} × 当前快照 {p['rows']}")
    return bad


class Fetcher:
    """逐只、逐接口拉取到暂存目录；call(api, **kw) 是一次接口调用（测试里替换）。"""

    def __init__(self, staging: Path, call, has: dict[str, set[str]], start: str, end: str, retries: int, retry_wait: float,
                 sleep=time.sleep, log=say, gate: Gate | None = None):
        self.staging, self.call, self.has, self.start, self.end = staging, call, has, start, end
        self.retries, self.retry_wait, self.sleep, self.log = retries, retry_wait, sleep, log
        self.gate = gate
        self.stat = {"calls": 0, "written": 0, "empty": 0, "empty_suspect": 0, "failed": 0}
        self.fails: list[dict] = []
        self.suspects: set[tuple[str, str]] = set()

    def path(self, api: str, ts: str) -> Path:
        return self.staging / "raw" / api / f"{ts}.parquet"

    def todo(self, ts: str) -> list[str]:
        return [api for api in ffv.SPEC if not self.path(api, ts).exists()]

    def write(self, api: str, ts: str, df: pd.DataFrame) -> None:
        p = self.path(api, ts)
        p.parent.mkdir(parents=True, exist_ok=True)
        df = df.reset_index(drop=True)
        df["_row"] = np.arange(len(df))
        df["_fetched_at"] = datetime.now().isoformat(timespec="seconds")
        tmp = p.with_name(p.name + ".tmp")
        df.to_parquet(tmp, index=False)
        tmp.replace(p)

    def one(self, ts: str, last_pass: bool) -> None:
        for api in self.todo(ts):
            if self.gate is not None:
                self.gate.wait()                    # 禁跑时段：不发起新的调用，等到时段结束
            self.stat["calls"] += 1
            try:
                df = self.call(api, ts_code=ts, start_date=self.start, end_date=self.end, fields=ffv.SPEC[api])
            except Exception as e:  # noqa: BLE001
                if is_tls_error(e):
                    raise TLSStopError(f"{api} {ts}: {type(e).__name__}") from e
                self.stat["failed"] += 1
                self.fails.append({"ts_code": ts, "api": api, "error": repr(e)[:160], "transient": is_transient(e),
                                   "at": datetime.now().isoformat(timespec="seconds")})
                continue
            df = df if df is not None else pd.DataFrame(columns=ffv.SPEC[api].split(","))
            if len(df):
                self.write(api, ts, df)
                self.stat["written"] += 1
            elif ts not in self.has[api] or last_pass:
                self.write(api, ts, pd.DataFrame(columns=ffv.SPEC[api].split(",")))
                self.stat["empty"] += 1
                if ts in self.has[api]:
                    self.suspects.add((api, ts))
            else:                                   # 数据湖里有行、接口却空：先不写，留到重试轮
                self.stat["empty_suspect"] += 1
                self.suspects.add((api, ts))

    def run(self, tickers: list[str]) -> list[tuple[str, str]]:
        t0 = time.time()
        for r in range(self.retries + 1):
            todo = [t for t in tickers if self.todo(t)]
            if not todo:
                break
            if r:
                self.log(f"[retry{r}] {len(todo)} 只待补；等待 {self.retry_wait:.0f}s")
                self.sleep(self.retry_wait)
            for i, t in enumerate(todo, 1):
                if (self.staging / STOP_FILE).exists():   # 人工请求停止：当前股票取完之后停（暂存保留，可续拉）
                    raise StopRequestedError(f"{STOP_FILE} 存在，在 {t} 之前停止")
                self.one(t, last_pass=r == self.retries)
                if i % 100 == 0 or i == len(todo):
                    self.log(f"  [pass{r}] {i}/{len(todo)} {self.stat} ({time.time() - t0:.0f}s)")
        return [(t, api) for t in tickers for api in self.todo(t)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-root", type=Path, required=True)
    ap.add_argument("--date", default=datetime.now().strftime("%Y%m%d"), help="快照日期（目录名），默认今天")
    ap.add_argument("--rate-per-min", type=float, default=12.0)
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--retry-wait", type=float, default=120.0)
    ap.add_argument("--max-tickers", type=int, default=0, help="试跑：只拉前 N 只（必须同时给 --no-publish）")
    ap.add_argument("--no-publish", action="store_true", help="只写暂存目录，不发布")
    ap.add_argument("--blackout", default=BLACKOUT_DEFAULT, help=f"禁跑时段 HH:MM-HH:MM,...（默认 {BLACKOUT_DEFAULT}）；none = 不设")
    ap.add_argument("--blackout-tz", default=BLACKOUT_TZ)
    ap.add_argument("--note", default=None, help="写进这次运行记录的说明（例如中途停过、为什么）")
    a = ap.parse_args(argv)
    windows = parse_blackout(a.blackout)
    if a.rate_per_min <= 0 or a.rate_per_min > 12:
        raise SystemExit("--rate-per-min 必须在 (0, 12]")
    if a.max_tickers and not a.no_publish:
        raise SystemExit("--max-tickers 只用于试跑，必须同时给 --no-publish（不完整的快照不发布）")
    root = a.data_root
    snaps = root / SNAP_DIR
    dest, staging = snaps / a.date, snaps / f".staging_{a.date}"
    if dest.exists():
        print(f"[refresh_lake_pit] 快照 {dest} 已存在，不覆盖", flush=True)
        return 2
    staging.mkdir(parents=True, exist_ok=True)
    stop_was_set = (staging / STOP_FILE).exists()
    if stop_was_set:
        (staging / STOP_FILE).unlink()             # 上一次的停止请求已经生效，这次重新开始续拉
    lake = root / "data/lake"
    end = f"{a.date[:4]}1231"
    up = staging / "universe.json"
    if up.exists():
        tickers = json.loads(up.read_text(encoding="utf-8"))["tickers"]
    else:
        tickers, counts = ffv.universe(lake)
        up.write_text(json.dumps({"built": datetime.now().isoformat(timespec="seconds"), **counts, "tickers": tickers},
                                 ensure_ascii=False, indent=1), encoding="utf-8")
    if a.max_tickers:
        tickers = tickers[:a.max_tickers]
    has = ffv.lake_has_rows(lake)

    logging.disable(logging.INFO)
    import scripts.backfill_tushare as bf
    bf.REPO_ROOT = str(root)
    bf._load_token_into_env()                       # token 进环境变量，不打印
    from quantmind.data import tushare_provider as tp
    try:
        from loguru import logger as _lg
        _lg.remove()
    except Exception:  # noqa: BLE001
        pass
    tp._MIN_INTERVAL = max(tp._MIN_INTERVAL, 60.0 / a.rate_per_min)

    def call(api, **kw):
        return tp._call(api, max_attempts=1, **kw)   # 重试由本脚本做：先判断是不是 TLS 错误

    run = {"started": datetime.now().isoformat(timespec="seconds"), "snapshot_date": a.date, "git_head": git_head(),
           "method": "scripts/v2/refresh_lake_pit.py（接口、字段、合成与 scripts/data_pipeline/fetch_fin_versions.py 相同）",
           "params": {"start_date": ffv.START, "end_date": end, "fields": ffv.SPEC, "rate_per_min": a.rate_per_min,
                      "min_interval_s": tp._MIN_INTERVAL, "workers": 1, "endpoint": "tushare official",
                      "retries": a.retries, "max_tickers": a.max_tickers or None,
                      "blackout": a.blackout, "blackout_tz": a.blackout_tz},
           "note": a.note, "resumed_with_existing_raw_files": sum(len(list((staging / "raw" / api).glob("*.parquet")))
                                                                 for api in ffv.SPEC if (staging / "raw" / api).exists()),
           "stop_file_cleared_at_start": stop_was_set}
    gate = Gate(windows, a.blackout_tz)
    f = Fetcher(staging, call, has, ffv.START, end, a.retries, a.retry_wait, gate=gate)
    print(f"[refresh_lake_pit] {len(tickers)} 只 × {len(ffv.SPEC)} 个接口；最小间隔 {tp._MIN_INTERVAL:.1f}s；"
          f"禁跑时段 {a.blackout}（{a.blackout_tz}）；暂存 {staging}", flush=True)
    rc = 0
    try:
        missing = f.run(tickers)
    except TLSStopError as e:
        run["tls_stop"] = str(e)
        missing, rc = None, 4
        print(f"[refresh_lake_pit] TLS 错误，停止，不发布：{e}", flush=True)
    except StopRequestedError as e:
        run["stopped_by_request"] = str(e)
        missing, rc = None, 7
        print(f"[refresh_lake_pit] 按请求停止（暂存保留，可续拉）：{e}", flush=True)
    run.update({"blackout_pauses": gate.pauses, "blackout_slept_s": round(gate.slept_s, 1)})
    run.update({"ended": datetime.now().isoformat(timespec="seconds"), "stat": f.stat, "fails": f.fails[-200:],
                "n_fails": len(f.fails), "missing": None if missing is None else len(missing),
                "empty_but_lake_has_rows": sorted(f"{api}:{ts}" for api, ts in f.suspects if f.path(api, ts).exists())})
    runs_p = staging / "_runs.json"
    runs = json.loads(runs_p.read_text(encoding="utf-8"))["runs"] if runs_p.exists() else []
    runs_p.write_text(json.dumps({"runs": [*runs, run]}, ensure_ascii=False, indent=1), encoding="utf-8")
    if rc:
        return rc
    if missing:
        print(f"[refresh_lake_pit] 还缺 {len(missing)} 份，不发布（暂存保留，可再次运行续拉）", flush=True)
        return 3
    if a.no_publish:
        print("[refresh_lake_pit] 试跑完成，不发布", flush=True)
        return 6
    man = ffv.consolidate(staging)
    bad = check_complete(man, current_manifest(root))
    if bad:
        print(f"[refresh_lake_pit] 完整性检查不过，不发布：{bad}", flush=True)
        return 5
    prev = current_manifest(root)
    (staging / "_provenance.json").write_text(json.dumps({
        "snapshot_date": a.date, "runs": [*runs, run],
        "previous_current": {"path": CURRENT, "built": (prev or {}).get("built"),
                             "sha256": {k: v.get("sha256") for k, v in (prev or {}).get("tables", {}).items()}}},
        ensure_ascii=False, indent=1), encoding="utf-8")
    os.rename(staging, dest)                        # 同一文件系统内原子发布
    print(f"[refresh_lake_pit] 已发布 {dest}（未切换当前快照）", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
