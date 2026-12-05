"""quantmind.v2.holdings.synthetic — 合成（测试用）持仓库的标记和生成函数（docs/v2/nodump_desktop_api.md 第 11 节）. 导入时不做任何事.

替身后端 frontend/scripts/assistant_mock_backend.py 不关内存转储而放行个人持仓路由，所以它只接受合成库：库文件在临时目录下，并且带这里的标记。

标记记在 SQLite 文件头的 application_id（文件第 68–71 字节，大端）。持仓库的正式代码（store.py）从不写这个字段，真实库里它是 0。
核对标记只读文件开头的 100 个字节（SQLite 的库头，没有任何表的内容），不建 sqlite 连接，所以“核对”本身不会把持仓读进内存。
打开用 O_NONBLOCK，打开后先 fstat：不是普通文件（FIFO、目录、设备……）就判为没有标记，一个字节都不读，所以 FIFO 不会让它卡住（第 11.7 节 L-1）。

create() 只在临时目录下、只在路径还不存在时建库，所以不能拿它给一个已有的库补标记。

“临时目录”是 tempfile.gettempdir()：依次看环境变量 TMPDIR、TEMP、TMP，都没有才是 /tmp。把 TMPDIR 设成家目录，家目录就成了“临时目录”；
这时库仍然必须带标记（只有 create() 新建的库才有），替身后端另有一条检查先拒绝个人持仓目录之下的路径（第 11.7 节 L-3）。
"""
from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
from pathlib import Path

APPLICATION_ID = 0x514D5359                       # ASCII “QMSY”
_MAGIC = b"SQLite format 3\x00"
_HEADER_BYTES = 100


def temp_root() -> Path:
    """本进程的临时目录（解析符号链接之后）。"""
    return Path(tempfile.gettempdir()).resolve()


def in_temp(path) -> bool:
    """path（展开 ~、解析符号链接之后）是不是在临时目录之下。临时目录本身不算。"""
    p = Path(path).expanduser().resolve()
    root = temp_root()
    return p != root and p.is_relative_to(root)


def is_marked(path) -> bool:
    """库文件带不带合成库标记。只读文件头的 100 个字节，不建 sqlite 连接；读不了、不是普通文件、太短、不是 SQLite 文件都算没有。"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)              # 非阻塞：FIFO 没有写端也不会卡在 open 上
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):                     # 不是普通文件：不读
            return False
        head = os.read(fd, _HEADER_BYTES)                              # 普通文件：一次只读库头的 100 个字节
    except OSError:
        return False
    finally:
        os.close(fd)
    return len(head) == _HEADER_BYTES and head[:16] == _MAGIC and int.from_bytes(head[68:72], "big") == APPLICATION_ID


def create(path, *, refdata=None, prices=None):
    """在临时目录下新建一个带标记的空持仓库，返回 HoldingsStore。路径不在临时目录下、或者已经存在，都拒绝。"""
    from quantmind.v2.holdings.store import HoldingsStore
    p = Path(path).expanduser().resolve()
    if not in_temp(p):
        raise ValueError(f"合成库只能建在临时目录 {temp_root()} 之下")
    if p.exists():
        raise FileExistsError(f"{p} 已经存在：合成库只能新建，不能给已有的库补标记")
    store = HoldingsStore(p, refdata=refdata, prices=prices)
    con = sqlite3.connect(p, isolation_level=None)
    try:
        con.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    finally:
        con.close()
    if not is_marked(p):
        raise RuntimeError("合成库标记没有写进去")
    return store
