"""quantmind.v2.postmarket.cache — 盘后复盘整页接口的进程内缓存（U14，来源 Judge P4.2-D2 §6.3、P4.3-F4 §8.6）.

为什么：整页一次要跑 3 次 B4 诊断 + 2 次 D1 重算 + 多次 forward（真实 3 只持仓 5–9 s、单次峰值约 1 GB）；
前端每次进页面、换日期、换账户都要整页重算，长时间 E2E 下后端常驻内存涨到 1.8 GB、在 2G 上限下被 OOM 杀过。

键 = (所请求的交易日, 账户参数, 今天的日期, 数据文件指纹)：
- 数据文件指纹（input_stamp）：整页读到的输入文件的 (相对路径, mtime_ns, 字节数)，按根目录汇总成 (文件数, 最大 mtime_ns, 总字节数)：
  本机持仓库（含 -wal / -shm：任何一次录入、修改、删除都会变）、数据湖顶层与 events/ 的 parquet、
  巨潮公告（lake/text/cninfo/_parts，按公告日分文件、事后会补写；exits/events.py 读）、价格面板（data/raw 顶层）、
  每日运行 / 正式日报 / 研究产物 / V2 各模块产物（data/line_a_v2 整棵树）、Claude 临时研究的每日产物
  （data/line_a_v2_claude/research/daily，review.default_f7 从 2026-11-11 起也读）、配置（configs/v2/*.yaml、postmarket.yaml）。
  文件被重建、新增、删除都会改变指纹；指纹一变，旧条目全部丢掉（不留过期的个人数据）。
- 另设存活时间 ttl_s（postmarket.yaml cache）：万一有指纹没覆盖到的输入，最多旧这么久。
- 只缓存整页的结果（clean 之后的 dict），同一个键返回的是同一份结果，序列化后逐字节相同。
- 个人数据只在本进程内存里，不落盘、不写日志；条目数有上限（max_entries，LRU）。
"""
from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import date
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
DATA = Path("/home/lenovo/projects/quantmind/data")
CFG_PATH = Path(__file__).with_name("cache.yaml")


def load_cache_cfg(path: Path = CFG_PATH) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _agg(paths) -> tuple[int, int, int]:
    n = mx = tot = 0
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        n += 1
        mx = max(mx, st.st_mtime_ns)
        tot += st.st_size
    return n, mx, tot


def _walk(root: Path) -> tuple[int, int, int]:
    """整棵目录树的 (文件数, 最大 mtime_ns, 总字节数)；目录不存在为 (0, 0, 0)。"""
    n = mx = tot = 0
    stack = [str(root)]
    while stack:
        try:
            it = os.scandir(stack.pop())
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif e.is_file():
                        st = e.stat()
                        n += 1
                        mx = max(mx, st.st_mtime_ns)
                        tot += st.st_size
                except OSError:
                    continue
    return n, mx, tot


def _top(root: Path, pattern: str) -> tuple[int, int, int]:
    return _agg(sorted(root.glob(pattern))) if root.exists() else (0, 0, 0)


def input_stamp(holdings_db: Path | None, data: Path = DATA, repo: Path = REPO) -> tuple:
    """整页输入文件的指纹（见模块说明）。holdings_db：本机持仓库路径（None = 不看持仓库）。"""
    db = () if holdings_db is None else _agg([holdings_db, Path(f"{holdings_db}-wal"), Path(f"{holdings_db}-shm")])
    return (("holdings", db),
            ("lake", _top(data / "lake", "*.parquet")), ("lake_events", _top(data / "lake" / "events", "*.parquet")),
            ("cninfo", _top(data / "lake" / "text" / "cninfo" / "_parts", "*.parquet")),
            ("raw", _top(data / "raw", "*.parquet")), ("line_a_v2", _walk(data / "line_a_v2")),
            ("research_claude", _walk(data / "line_a_v2_claude" / "research" / "daily")),   # 复盘从 2026-11-11 起也读这里的 f7_claims
            ("configs", _top(repo / "configs" / "v2", "*.yaml")),
            ("postmarket_cfg", _agg([repo / "quantmind" / "v2" / "postmarket" / "postmarket.yaml"])))


class PageCache:
    """(键 → 整页结果) 的 LRU；指纹变了就清空。compute 在锁外运行（不同键可以并行算）。"""

    def __init__(self, max_entries: int, ttl_s: float, clock: Callable[[], float] = time.monotonic):
        self.max_entries, self.ttl_s, self.clock = int(max_entries), float(ttl_s), clock
        self._d: OrderedDict = OrderedDict()
        self._fp = None
        self._lock = threading.Lock()
        self.hits = self.misses = 0

    def get_or_compute(self, d: str, account: str | None, fingerprint: tuple, compute: Callable[[], dict]) -> tuple[dict, bool]:
        key = (d, account, str(date.today()))
        now = self.clock()
        with self._lock:
            if fingerprint != self._fp:                 # 数据变了：旧条目全部作废（也不留旧的个人数据）
                self._d.clear()
                self._fp = fingerprint
            hit = self._d.get(key)
            if hit is not None and now - hit[0] <= self.ttl_s:
                self._d.move_to_end(key)
                self.hits += 1
                return hit[1], True
        res = compute()
        with self._lock:
            if fingerprint == self._fp:                 # 算的过程中数据又变了：结果不入缓存
                self._d[key] = (now, res)
                self._d.move_to_end(key)
                while len(self._d) > self.max_entries:
                    self._d.popitem(last=False)
            self.misses += 1
        return res, False

    def clear(self) -> None:
        with self._lock:
            self._d.clear()
            self._fp = None
