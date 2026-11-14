"""只读地打开个人持仓库（预登记 W19.2 第 8 条）.

HoldingsStore 的构造函数会建目录、改权限、跑迁移；这里一样都不做：SQLite 只读模式加 query_only，
版本与代码不一致就失败退出，不替它升级。写操作一律拒绝。
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from quantmind.v2.holdings.store import SCHEMA_VERSION, HoldingsStore, db_path


class ReadOnlyError(PermissionError):
    pass


class ReadOnlyStore(HoldingsStore):
    def __init__(self, path: str | Path | None = None, *, refdata=None):
        self.path = db_path(path)                     # 测试里指向真实默认路径会在这里被拒（db_path 自己的保护）
        self._ref = refdata
        self.prices = None
        if not self.path.is_file():
            raise FileNotFoundError("本机持仓库尚未创建")
        with self._conn() as c:
            self.version = c.execute("PRAGMA user_version").fetchone()[0]
        if self.version != SCHEMA_VERSION:
            raise ReadOnlyError("持仓库的版本与代码不一致；只读任务不做迁移")

    @contextmanager
    def _conn(self):
        c = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA query_only = ON")
        try:
            yield c
        finally:
            c.close()

    @contextmanager
    def _tx(self):
        raise ReadOnlyError("这个任务只读持仓库，不写")
        yield                                          # pragma: no cover
