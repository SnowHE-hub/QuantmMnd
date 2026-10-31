"""quantmind.v2.regime_v4.ext_data — regime-v4 的公开数据拉取与读取（只写 market_ext/ 新文件）.

接口（主控 2026-10-31 实测可用）：repo_daily、shibor、index_daily（000985.CSI）、index_global、fx_daily、new_share。
规则（预登记 §1、§2.4，主控指令）：
1. token 只经 `scripts.backfill_tushare._load_token_into_env()` 注入环境变量，绝不打印；导入 provider 之后立刻移除 loguru 的全部 sink；
2. 限速：每一次请求（含重试）都先经过本模块的限速器：61 秒（60 秒 + 1 秒余量）滑动窗口内最多 MAX_CALLS_PER_MIN = 12 次。
   直接调 DataApi，不经 provider 的 `_call`（它自带限速与重试，请求时刻不经过这里，记录对不上，见预登记 §11.11）；
   每次请求的北京时间（毫秒）、单调时钟时刻、限速器等了多久、放行前窗口里已有几次，都写进取数清单 `_runs/fetch_<时刻>.json`；
3. 网络遇到 TLS / 证书校验失败：抛 TLSFailure，整次拉取停止并报告；代码里没有任何关闭证书校验的开关；
4. 外盘与汇率（index_global、fx_daily）在北京时间 00:00–05:30 之间拒绝拉取（美股收盘后才拉）；
5. 全部或全不：一次运行里任何一个序列失败（TLS、网络、截断、时间门），这次运行**不写任何快照**，只写清单并以非 0 退出；
   全部成功才逐个写新文件 `<series>/<series>__<拉取时刻>.parquet`（每行带 fetched_at，北京时间，毫秒），已存在就报错，不覆盖；
   读取时把所有快照拼起来，同一主键取最晚拉到的一条（`as_of_fetch` 给定时只看那之前拉到的）。
6. 只读探针（--probe）也写一份清单 `_runs/probe_<时刻>.json`。
退出码：0 成功；1 取数错误（没写快照）；2 TLS 失败（没写快照）；3 时间门（05:30 之前，没写快照）。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import ssl
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from quantmind.v2.pillars.common import OUT, Calendar, to_ts, write_json

BJ = ZoneInfo("Asia/Shanghai")
MARKET_EXT = Path(os.environ.get("QM_V2_MARKET_EXT", str(OUT / "market_ext")))
TOKEN_ROOT = "/home/lenovo/projects/quantmind"          # api_key.txt 所在目录（只读；_load_token_into_env 读它）
MAX_CALLS_PER_MIN = 12
RATE_WINDOW_S = 61.0                                      # 60 秒 + 1 秒余量
EXT_EARLIEST_BJ = "05:30"                                 # 外盘 / 汇率最早拉取时刻（北京时间）
HISTORY_START = "2019-01-01"                              # 预登记 §7：历史回填 2019 起（与 v3 数据起点一致）
DAILY_LOOKBACK_DAYS = 20

# series → (api, 日期字段, 主键, 每次请求的最长跨度（年）, 固定参数列表)
SERIES = {
    "index_daily": {"api": "index_daily", "date": "trade_date", "key": ["ts_code", "trade_date"], "years": 8,
                    "params": [{"ts_code": "000985.CSI"}]},
    "repo_daily": {"api": "repo_daily", "date": "trade_date", "key": ["ts_code", "trade_date"], "years": 4,
                   "params": None},                       # ts_code 列表由 cfg["funding"]["repo_codes"] 给出（探针核对后写定）
    "shibor": {"api": "shibor", "date": "date", "key": ["date"], "years": 4, "params": [{}]},
    "index_global": {"api": "index_global", "date": "trade_date", "key": ["ts_code", "trade_date"], "years": 4,
                     "params": None},
    "fx_daily": {"api": "fx_daily", "date": "trade_date", "key": ["ts_code", "trade_date"], "years": 1,
                 "params": None},
    "new_share": {"api": "new_share", "date": "ipo_date", "key": ["ts_code"], "years": 2, "params": [{}]},
}
EXT_SERIES = {"index_global", "fx_daily"}
TRANSIENT = ("频率", "rate", "limit", "timeout", "timed out", "connection", "temporarily", "502", "503", "504", "socket",
             "reset by peer", "broken pipe", "remote end closed")
RC = {"ok": 0, "error": 1, "tls": 2, "early": 3}


class TLSFailure(RuntimeError):  # noqa: N818
    """证书 / TLS 校验失败：停止拉取并报告（绝不关闭校验重试）。"""


class EarlyFetch(RuntimeError):  # noqa: N818
    """北京时间 05:30 之前不拉外盘 / 汇率。"""


def is_tls_error(exc: BaseException) -> bool:
    seen = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, ssl.SSLError):
            return True
        msg = str(e).lower()
        if "certificate verify failed" in msg or "certificate_verify_failed" in msg or "sslerror" in msg or "ssl:" in msg:
            return True
        e = e.__cause__ or e.__context__
    return False


class RateLimiter:
    """滑动窗口内最多 max_calls 次（clock / sleep 可注入，测试用假时钟）。窗口缺省 61 秒 = 60 秒 + 1 秒余量。
    wait() 返回这次放行的决策记录（单调时钟时刻、等了多久、放行前窗口里已有几次），写进取数清单。"""

    def __init__(self, max_calls: int = MAX_CALLS_PER_MIN, window: float = RATE_WINDOW_S, clock=time.monotonic, sleep=time.sleep):
        self.max_calls, self.window, self.clock, self.sleep = int(max_calls), float(window), clock, sleep
        self.ts: deque = deque()

    def wait(self) -> dict:
        waited = 0.0
        while True:
            now = self.clock()
            while self.ts and now - self.ts[0] >= self.window:
                self.ts.popleft()
            if len(self.ts) < self.max_calls:
                before = len(self.ts)
                self.ts.append(now)
                return {"monotonic": round(float(now), 3), "limiter_waited_s": round(waited, 3), "calls_in_window_before": before}
            s = self.window - (now - self.ts[0]) + 0.01
            waited += s
            self.sleep(s)


def now_bj() -> datetime:
    return datetime.now(BJ)


def ext_fetch_allowed(t: datetime) -> bool:
    """外盘 / 汇率：北京时间当日 05:30 之后才允许拉取。"""
    t = t.astimezone(BJ)
    hh, mm = (int(x) for x in EXT_EARLIEST_BJ.split(":"))
    return (t.hour, t.minute) >= (hh, mm)


def _tushare_api():
    """返回 (api, **kw) → DataFrame 的直接调用（DataApi，provider 设的 HTTP 超时）；不经 provider 的 _call。
    token 只经 _load_token_into_env 进环境变量；导入 provider 后移除 loguru sink（它在导入时会重新注册）。"""
    import scripts.backfill_tushare as bt  # 导入时已 logging.disable(INFO) 并移除 loguru sink
    bt.REPO_ROOT = TOKEN_ROOT
    bt._load_token_into_env()
    from quantmind.data import tushare_provider as tp
    try:
        from loguru import logger as _lg
        _lg.remove()
    except Exception:  # noqa: BLE001
        pass
    pro = tp._get_tushare_pro()
    return lambda api, **kw: getattr(pro, api)(**kw)


class Fetcher:
    """每一次请求（含重试）都先经过限速器；记录每次请求的北京时间（毫秒）、单调时钟时刻与限速决策。"""

    def __init__(self, call=None, limiter: RateLimiter | None = None, clock_bj=now_bj, max_attempts: int = 4, sleep=time.sleep):
        self._call = call
        self.limiter = limiter or RateLimiter()
        self.clock_bj = clock_bj
        self.max_attempts = int(max_attempts)
        self.sleep = sleep
        self.log: list[dict] = []

    def call(self, api: str, **kw) -> pd.DataFrame:
        if self._call is None:
            self._call = _tushare_api()
        last: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            dec = self.limiter.wait()
            t = self.clock_bj().isoformat(timespec="milliseconds")
            rec = {"api": api, "params": kw, "attempt": attempt, "request_at": t, **dec}
            try:
                df = self._call(api, **kw)
            except Exception as e:  # noqa: BLE001
                rec["error"] = f"{type(e).__name__}: {str(e)[:160]}"
                self.log.append(rec)
                if is_tls_error(e):
                    raise TLSFailure(f"{api}: TLS / certificate failure; stopped (verification is never disabled): "
                                     f"{type(e).__name__}") from e
                msg = str(e).lower()
                transient = isinstance(e, (TimeoutError, socket.timeout)) or any(k in msg for k in TRANSIENT)
                if transient and attempt < self.max_attempts:
                    self.sleep(2 ** attempt)
                    last = e
                    continue
                raise
            df = pd.DataFrame() if df is None else df
            rec["rows"] = int(len(df))
            self.log.append(rec)
            return df.assign(fetched_at=t)
        raise RuntimeError(f"{api}: failed after {self.max_attempts} attempts") from last

    def rate_info(self) -> dict:
        return {"max_calls": self.limiter.max_calls, "window_s": self.limiter.window, "max_attempts": self.max_attempts,
                "rule": "每一次请求（含重试）先经过限速器；request_at = 限速器放行后、发请求前的北京时间（毫秒）"}


def _chunks(start: str, end: str, years: int) -> list[tuple[str, str]]:
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    out = []
    while s <= e:
        hi = min(e, s + pd.DateOffset(years=years) - pd.Timedelta(days=1))
        out.append((s.strftime("%Y%m%d"), hi.strftime("%Y%m%d")))
        s = hi + pd.Timedelta(days=1)
    return out


def series_params(series: str, cfg: dict) -> list[dict]:
    p = SERIES[series]["params"]
    if p is not None:
        return p
    if series == "repo_daily":
        return [{"ts_code": c} for c in cfg["funding"]["repo_codes"].values()]
    if series == "index_global":
        return [{"ts_code": c} for c in cfg["overlay"]["global_codes"].values()]
    if series == "fx_daily":
        return [{"ts_code": cfg["overlay"]["fx_code"]}]
    raise KeyError(series)


def fetch_series(series: str, start: str, end: str, cfg: dict, fx: Fetcher) -> pd.DataFrame:
    spec = SERIES[series]
    if series in EXT_SERIES and not ext_fetch_allowed(fx.clock_bj()):
        raise EarlyFetch(f"{series}: Beijing time is before {EXT_EARLIEST_BJ}; external data is fetched after the US close")
    parts = []
    for prm in series_params(series, cfg):
        for lo, hi in _chunks(start, end, spec["years"]):
            df = fx.call(spec["api"], start_date=lo, end_date=hi, **prm)
            if len(df):
                d = to_ts(df[spec["date"]])
                # 截断检查：Tushare 超过单次行数上限时只返回最近的行。区间很长、而返回的最早日期离起点超过 31 天 → 报错，不静默
                # （这几个序列每月都有记录；真的没有更早数据时由人核对后缩短区间重拉）
                span = (pd.Timestamp(hi) - pd.Timestamp(lo)).days
                if span > 120 and d.min() > pd.Timestamp(lo) + pd.Timedelta(days=31):
                    raise RuntimeError(f"{series} {prm} {lo}-{hi}: earliest row {d.min().date()} — possible row-limit truncation")
                parts.append(df.assign(_req=json.dumps({**prm, "start_date": lo, "end_date": hi})))
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def write_snapshot(series: str, df: pd.DataFrame, fetch_tag: str, root: Path | None = None) -> Path:
    root = Path(root or MARKET_EXT)
    p = root / series / f"{series}__{fetch_tag}.parquet"
    if p.exists():
        raise FileExistsError(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp.parquet")
    df.to_parquet(tmp, index=False)
    tmp.replace(p)
    return p


def load_series(series: str, root: Path | None = None, as_of_fetch: datetime | str | None = None) -> pd.DataFrame:
    """所有快照拼接；同一主键取最晚拉到的一条。as_of_fetch（北京时间）给定时只用那之前拉到的记录。"""
    root = Path(root or MARKET_EXT)
    fs = sorted((root / series).glob(f"{series}__*.parquet"))
    fs = [f for f in fs if ".tmp" not in f.name]
    if not fs:
        return pd.DataFrame()
    df = pd.concat([pd.read_parquet(f) for f in fs], ignore_index=True)
    df["fetched_at"] = pd.to_datetime(df["fetched_at"], utc=True, format="ISO8601").dt.tz_convert(BJ)
    if as_of_fetch is not None:
        cut = pd.Timestamp(as_of_fetch)
        cut = cut.tz_localize(BJ) if cut.tzinfo is None else cut.tz_convert(BJ)
        df = df[df["fetched_at"] <= cut]
    spec = SERIES[series]
    df = df.sort_values("fetched_at", kind="stable").drop_duplicates(spec["key"], keep="last")
    return df.drop(columns=["_req"], errors="ignore").reset_index(drop=True)


def run(series: list[str], start: str, end: str, cfg: dict, fx: Fetcher | None = None, root: Path | None = None, log=print) -> dict:
    """全部或全不：所有序列都取成功才写快照；任何失败 → 不写快照，只写清单（status ≠ ok）。"""
    fx = fx or Fetcher()
    root = Path(root or MARKET_EXT)
    tag = fx.clock_bj().strftime("%Y%m%dT%H%M%S")
    res = {"fetch_tag": tag, "start": start, "end": end, "series": {}, "rate_limit": fx.rate_info(), "status": "ok"}
    frames: dict[str, pd.DataFrame] = {}
    for s in series:
        try:
            frames[s] = fetch_series(s, start, end, cfg, fx)
        except TLSFailure as e:
            res["series"][s] = {"error": str(e)}
            res["status"] = "tls"
            break
        except EarlyFetch as e:
            res["series"][s] = {"error": str(e)}
            res["status"] = "early"
            break
        except Exception as e:  # noqa: BLE001
            res["series"][s] = {"error": f"{type(e).__name__}: {str(e)[:300]}"}
            res["status"] = "error"
            break
    res["written"] = res["status"] == "ok"
    if res["written"]:
        for s, df in frames.items():
            if df.empty:
                res["series"][s] = {"rows": 0}
                continue
            p = write_snapshot(s, df, tag, root)
            d = to_ts(df[SERIES[s]["date"]])
            res["series"][s] = {"rows": int(len(df)), "path": str(p), "min_date": str(d.min().date()), "max_date": str(d.max().date())}
            if "ts_code" in df:
                res["series"][s]["codes"] = sorted(map(str, df["ts_code"].unique()))[:20]
            log(f"[ext] {s}: {res['series'][s]}")
    else:
        for s in frames:
            res["series"].setdefault(s, {"fetched_not_written": True})
        log(f"[ext] status={res['status']}: nothing written ({res['series']})")
    res["calls"] = fx.log
    write_json(root / "_runs" / f"fetch_{tag}.json", res)
    return res


def probe(cfg: dict, fx: Fetcher | None = None, root: Path | None = None) -> dict:
    """只读探针：每个接口一次小请求，返回列名、代码与日期范围（不看收益、不算任何特征）。也写一份清单 _runs/probe_<时刻>.json。"""
    fx = fx or Fetcher()
    tag = fx.clock_bj().strftime("%Y%m%dT%H%M%S")
    out = {}
    reqs = {
        "repo_daily": {"trade_date": "20261030"},
        "shibor": {"start_date": "20261026", "end_date": "20261030"},
        "index_daily": {"ts_code": "000985.CSI", "start_date": "20190101", "end_date": "20190110"},
        "index_global": {"start_date": "20261029", "end_date": "20261030"},
        "fx_daily": {"ts_code": "USDCNH.FXCM", "start_date": "20261028", "end_date": "20261030"},
        "new_share": {"start_date": "20261001", "end_date": "20261030"},
    }
    for api, kw in reqs.items():
        try:
            df = fx.call(api, **kw)
        except TLSFailure as e:
            out[api] = {"error": str(e)}
            break
        except Exception as e:  # noqa: BLE001
            out[api] = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
            continue
        info = {"rows": int(len(df)), "columns": [c for c in df.columns if c != "fetched_at"]}
        if "ts_code" in df:
            info["ts_code"] = sorted(map(str, df["ts_code"].unique()))[:80]
        out[api] = info
    write_json(Path(root or MARKET_EXT) / "_runs" / f"probe_{tag}.json",
               {"kind": "probe (read-only field check)", "probe_tag": tag, "result": out, "rate_limit": fx.rate_info(), "calls": fx.log})
    return out


def main(argv=None) -> int:
    from quantmind.v2.regime_v4 import load_cfg
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--series", nargs="*", default=list(SERIES))
    ap.add_argument("--start", default=None, help=f"缺省：--daily 时 = end − {DAILY_LOOKBACK_DAYS} 个自然日，否则 {HISTORY_START}")
    ap.add_argument("--end", default=None, help="缺省 = 北京时间今天")
    ap.add_argument("--daily", action="store_true", help=f"每日增量：start 缺省 = end − {DAILY_LOOKBACK_DAYS} 个自然日")
    a = ap.parse_args(argv)
    bad = [s for s in a.series if s not in SERIES]
    if bad:
        print(f"unknown series {bad}; choose from {list(SERIES)}")
        return RC["error"]
    cfg = load_cfg()
    if a.probe:
        print(json.dumps(probe(cfg), ensure_ascii=False, indent=1))
        return 0
    end = a.end or now_bj().strftime("%Y-%m-%d")
    start = a.start or ((pd.Timestamp(end) - pd.Timedelta(days=DAILY_LOOKBACK_DAYS)).strftime("%Y-%m-%d") if a.daily else HISTORY_START)
    Calendar.load()                                # 早失败：日历不可读就不拉
    res = run(a.series, start, end, cfg)
    print(json.dumps({k: v for k, v in res.items() if k != "calls"}, ensure_ascii=False, indent=1))
    print(f"calls={len(res['calls'])} status={res['status']} written={res['written']}")
    return RC[res["status"]]


if __name__ == "__main__":
    sys.exit(main())
