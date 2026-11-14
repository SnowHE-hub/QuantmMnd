"""只追加的哈希链.

每行一条事件，hash = sha256(prev_hash + 规范化 JSON(除 hash 外的全部字段))。
recorded_at、frozen_at、backfilled、reconstructed、late 都在这里、在锁内用系统时钟定下，调用方传不进来。
唯一键 key：同一个 key 只能写一次（freeze:D:段、score:D:段:h、drift:...）。

独占锁里只读链尾一行、查一个键（index/ 下一个键一个小文件），持锁时间不随链长增长（预登记 V12）。
索引只是缓存：链尾的 seq、hash 和 index.json 对不上就整个重建；键文件说“已存在”要回链上核对那一行。
verify 不看索引，自己读整条链查重复键。
"""
from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from quantmind.v2.decision_ledger.privacy import assert_clean
from quantmind.v2.decision_ledger.timing import Calendar, close_of, iso, parse_ts, utcnow

GENESIS = "0" * 64
SCHEMA = 1
KINDS = ("freeze", "drift", "user_action", "score", "view")
PROTECTED = ("seq", "prev_hash", "hash", "recorded_at", "frozen_at", "backfilled", "reconstructed", "late", "schema")


BIG_LINE = 256 * 1024                 # 超过这么长的行不整行解析（见 skeleton）
_HASH_MEMBER = re.compile(rb'"hash":"([0-9a-f]{64})",')
_ITEM_ID = re.compile(rb'"item_id":("(?:[^"\\]|\\.)*")')


class ChainError(RuntimeError):
    pass


class DuplicateKeyError(ChainError):
    pass


class ChainBusyError(ChainError):
    """block=False 时拿不到锁。"""


class TailError(ChainError):
    """链文件的最后一个字节不是换行符（半行，或最后一行少换行符）。不往后接，也不替它补（D1 事后改动 19）。"""


TAIL_BROKEN = "链的最后一行没有以换行符结束（写到一半断电留下的半行，或少了换行符）：没有写入任何事件"


def tail_problem(path: Path) -> str | None:
    """只看最后一个字节。文件不存在或为空返回 None；最后一个字节不是换行符时返回原因（D1 事后改动 19）。"""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                return None
            f.seek(-1, os.SEEK_END)
            return None if f.read(1) == b"\n" else TAIL_BROKEN
    except FileNotFoundError:
        return None


def _fsync_dir(p: Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


LINE_SEPARATORS = (0x2028, 0x2029, 0x0085)        # 行分隔符、段分隔符、下一行：str.splitlines() 会在它们那里断行


def canonical(rec: dict) -> str:
    """规范化写法：键排序、紧凑分隔、不转义中文。

    只有三个字符例外，写成 JSON 的 \\uXXXX 转义（D1 事后改动 18）：它们原样写进一行，读的一方按行切的时候会把这一行切成两截。
    转义之后读回来是同一个字符，内容不变。不含这三个字符的事件，写出来与以前逐字节相同。
    """
    s = json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    for c in LINE_SEPARATORS:
        if chr(c) in s:
            s = s.replace(chr(c), f"\\u{c:04x}")
    return s


def record_hash(prev: str, rec: dict) -> str:
    body = {k: v for k, v in rec.items() if k != "hash"}
    return hashlib.sha256((prev + canonical(body)).encode("utf-8")).hexdigest()


def line_hash_ok(prev: str, line: bytes) -> str | None:
    """不解析，直接在原始字节上复核一行的哈希。对得上返回这一行的 hash，对不上返回 None。

    链上的行是规范化写出的（键排序、紧凑分隔），所以“去掉 hash 之后的规范化原文”就是把这一行里的 "hash":"…", 这一段挖掉。
    嵌套对象里万一也有叫 hash 的键也不怕：每个候选都拿去算一遍，只有顶层那个对得上。
    只用于很长的行（上万个条目的冻结事件），省掉把它解析成对象的那几倍内存。行不是规范化写法时对不上，调用方再退回整行解析。
    """
    mv = memoryview(line)
    for m in _HASH_MEMBER.finditer(line):
        h = hashlib.sha256(prev.encode("utf-8"))
        h.update(mv[:m.start()])
        h.update(mv[m.end():])
        if h.hexdigest().encode() == m.group(1):
            return m.group(1).decode()
    return None


def skeleton(line: bytes) -> dict | None:
    """很长的一行（冻结事件带上万个条目）：把 items 数组挖掉再解析，条目只留编号。认不出结构就返回 None，调用方退回整行解析。

    靠的是规范化写法里键的顺序：顶层的 hash 后面紧跟 items，items 之后的顶层键从 key 或 kind 开始。
    JSON 字符串里的引号一定带反斜杠，所以 ],"key":" 这样的字节序列只可能是结构，不可能出现在某段文字里。
    """
    for m in _HASH_MEMBER.finditer(line):
        if not line.startswith(b'"items":[', m.end()):
            continue
        start = m.end() + len(b'"items":[')
        end = max(line.rfind(b'],"key":"'), line.rfind(b'],"kind":"'))
        if end < start:
            continue
        try:
            r = json.loads(line[:start] + line[end:])
            ids = [json.loads(x) for x in _ITEM_ID.findall(line, start, end)]
        except ValueError:
            continue                          # 这个候选是嵌套对象里的 hash：换下一个
        if isinstance(r, dict) and r.get("hash") == m.group(1).decode() and r.get("items") == [] and r.get("kind") == "freeze":
            r["items"] = [{"item_id": i} for i in ids]
            return r
    return None


def parse_line(line: bytes) -> dict:
    """一行 → 事件。很长的行尽量走 skeleton（条目只有编号），其余整行解析。只给“不需要条目内容”的调用方用。"""
    if len(line) > BIG_LINE:
        r = skeleton(line)
        if r is not None:
            return r
    return json.loads(line)


def _top_only(d: dict):
    return d if "seq" in d and "prev_hash" in d else None


def parse_top(line: bytes) -> dict:
    """一行 → 只有顶层字段的事件：嵌套的对象（条目、上下文、来源）解析完就丢掉，不留在内存里。

    给重建索引和回链核对用：它们只要顶层的 key、seq、hash。不用 skeleton：skeleton 靠规范化写法里键的排序，
    顶层多出一个排在 key 和 kind 之间的数组字段时会把 key 一起挖掉（Judge B3 3.3 节第 3 条）。这里是完整的 JSON 解析，没有那个假设。
    顶层认不出来（没有 seq 或 prev_hash）时退回整行解析，结果不会错。
    """
    r = json.loads(line, object_hook=_top_only)
    return r if isinstance(r, dict) else json.loads(line)


class Chain:
    def __init__(self, root: Path, clock: Callable[[], datetime] = utcnow, kinds: tuple[str, ...] = KINDS):
        """kinds：这条链接受的事件类型。主链和 views/ 链用缺省值；用户链（增补 W1）只收 seen 和 user_action。"""
        self.kinds = tuple(kinds)
        self.root = Path(root)
        self.path = self.root / "chain.jsonl"
        self.head_path = self.root / "head.json"
        self.lock_path = self.root / ".lock"
        self.clock = clock

    def read(self) -> list[dict]:
        """给锁外的调用方：持共享锁读，不会读到写了一半的行。"""
        if not self.root.exists():
            return []
        with open(self.lock_path, "a+", encoding="utf-8") as lk:
            fcntl.flock(lk, fcntl.LOCK_SH)
            return self._read()

    def read_complete(self) -> list[dict]:
        """只读以换行符结束的完整行（事后改动 20.1）：最后那一截（半行，或少换行符的最后一行）不算。给坏尾巴时的 verify 和 status.json 用。"""
        if not self.root.exists() or not self.path.exists():
            return []
        with open(self.lock_path, "a+", encoding="utf-8") as lk:
            fcntl.flock(lk, fcntl.LOCK_SH)
            data = self.path.read_bytes()
        cut = data.rfind(b"\n") + 1
        return [json.loads(x) for x in data[:cut].decode("utf-8").split("\n") if x.strip()]

    def _read(self) -> list[dict]:
        """调用方已经持锁。"""
        if not self.path.exists():
            return []
        # 只按换行符切（D1 事后改动 18）。splitlines() 还会在 U+2028、U+2029、U+0085 等字符处断行，把一行切坏
        return [json.loads(x) for x in self.path.read_text(encoding="utf-8").split("\n") if x.strip()]

    # ------------------------------------------------------------------ 索引（调用方已持独占锁）
    @property
    def index_dir(self) -> Path:
        return self.root / "index"

    @property
    def index_meta(self) -> Path:
        return self.root / "index.json"

    def _tail(self) -> dict | None:
        """链尾一行（最后一个不是空白的行）。从文件末尾往回读到上一个换行，代价只和最后一行的长度有关。

        只按换行符找行的边界（D1 事后改动 18）。很长的最后一行（上万个条目的冻结事件）不整行解析：这里只要 seq、hash、recorded_at，
        走 parse_line，条目只留编号。每块只读一次、最后拼一次，不随行长反复复制。
        """
        if not self.path.exists():
            return None
        chunks: list[bytes] = []                                 # 从后往前收的各块
        seen = False                                             # 已经越过结尾的换行和空白，碰到了内容
        with open(self.path, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            while pos > 0:
                step = min(65536, pos)
                pos -= step
                f.seek(pos)
                c = f.read(step)
                if not seen:
                    c = c.rstrip()
                    if not c:
                        continue
                    seen = True
                i = c.rfind(b"\n")
                if i >= 0:
                    chunks.append(c[i + 1:])
                    break
                chunks.append(c)
        if not seen:
            return None
        return parse_line(b"".join(reversed(chunks)))

    def _key_path(self, key: str) -> Path:
        h = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.index_dir / h[:2] / h

    def _load_meta(self) -> dict | None:
        try:
            m = json.loads(self.index_meta.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        return m if isinstance(m, dict) else None

    def _index_ok(self, tail: dict | None, m: dict | None) -> bool:
        """索引可信：index.json 和链尾对得上、有键数、index/ 是目录、有键时目录不空（预登记 V14）。

        不精确数键文件：那要列整个目录，持锁时间会随键数增长。删掉部分键文件查不出，由 verify 报重复键。
        """
        if m is None or not isinstance(m.get("n_keys"), int) or isinstance(m.get("n_keys"), bool) or m["n_keys"] < 0:
            return False
        if not self.index_dir.is_dir():
            return False
        if m["n_keys"] > 0:
            with os.scandir(self.index_dir) as it:
                if next(it, None) is None:
                    return False
        if tail is None:
            return m.get("seq") == 0
        return m.get("seq") == tail["seq"] and m.get("hash") == tail["hash"]

    def _write_meta(self, seq: int, h: str | None, n_keys: int) -> None:
        """调用方保证这一批的键文件已经落盘（预登记 V15）。index.json 自己也先落盘再改名。"""
        tmp = self.index_meta.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            os.write(fd, json.dumps({"seq": seq, "hash": h, "n_keys": n_keys}).encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.index_meta)

    def _ensure_gitignore(self) -> None:
        """索引是缓存，随时能从链上重建，不进 git：主检出没有忽略 data/line_a_v2/，git add -A 会带上两万个键文件。
        只忽略索引相关的文件；已有 .gitignore（比如 views/ 里忽略全部的那个）不动。chain.jsonl 进不进 git 由用户定。"""
        p = self.root / ".gitignore"
        if not p.exists():
            p.write_text("# 决策账本的键索引是缓存，可以从 chain.jsonl 重建，不进 git\nindex/\nindex.json\nindex.json.tmp\nindex.rebuild.*\nindex.old.*\n",
                         encoding="utf-8")

    def _write_key(self, key: str, seq: int, offset: int) -> set[Path]:
        """写一个键文件并 fsync 它。返回要 fsync 的目录（它所在的目录；新建了子目录时加上一级）：调用方写 index.json 之前统一 fsync（预登记 V15）。"""
        p = self._key_path(key)
        dirs = {p.parent}
        if not p.parent.is_dir():
            p.parent.mkdir(parents=True, exist_ok=True)
            dirs.add(p.parent.parent)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            os.write(fd, f"{seq} {offset}".encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        return dirs

    def _rebuild_index(self) -> None:
        """从链上整个重建。只在索引对不上时走这里（崩溃、丢失、被改），代价随链长增长。"""
        self._ensure_gitignore()
        tmp = self.root / f"index.rebuild.{os.getpid()}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        last = None
        keys: set[str] = set()
        if self.path.exists():
            off = 0
            with open(self.path, "rb") as f:
                for line in f:                                   # 一次只有一行在内存里；二进制读，只在换行符处断行（D1 事后改动 18）
                    if line.strip():
                        r = parse_top(line)                      # 只要顶层的 key、seq、hash；不用 skeleton
                        last = r
                        k = r.get("key")
                        if k is not None:
                            keys.add(k)
                            h = hashlib.sha256(k.encode("utf-8")).hexdigest()
                            p = tmp / h[:2] / h
                            p.parent.mkdir(exist_ok=True)          # 链上有重复键（只能是篡改）时留最后一条，查重结果一样，verify 会报
                            p.write_text(f"{r['seq']} {off}", encoding="utf-8")
                    off += len(line)
        old = self.root / f"index.old.{os.getpid()}.{os.urandom(3).hex()}"     # 每次不同名：被杀之后留下的旧目录不挡下一次重建（Judge B4 3.3）
        if self.index_dir.exists() or self.index_dir.is_symlink():
            os.replace(self.index_dir, old)
        os.replace(tmp, self.index_dir)
        if old.is_dir() and not old.is_symlink():
            shutil.rmtree(old, ignore_errors=True)
        else:
            old.unlink(missing_ok=True)
        os.sync()                                                # 重建出来的键文件全部落盘之后才写 index.json（预登记 V15）；逐个 fsync 太慢
        self._write_meta(last["seq"] if last else 0, last["hash"] if last else None, len(keys))

    def _key_status(self, key: str) -> bool | None:
        """True 链上有；False 没有；None 键文件和链对不上（索引坏了）。"""
        p = self._key_path(key)
        try:
            seq, off = p.read_text(encoding="utf-8").split()
        except FileNotFoundError:
            return False
        except ValueError:
            return None
        try:                                                     # 链文件打不开、偏移越界、那一行坏了，都算索引坏了
            with open(self.path, "rb") as f:
                f.seek(int(off))
                r = parse_top(f.readline())                      # readline 只在换行符处断行；那一行可能很长，只要顶层的 key 和 seq
        except (OSError, ValueError):
            return None
        return True if r.get("key") == key and r.get("seq") == int(seq) else None

    def append(self, event: dict, *, block: bool = True) -> dict:
        """写一条事件，返回完整记录。调用方不能指定受保护字段。

        block=False 给接口请求用：拿不到锁就抛 ChainBusyError，不让页面等锁。
        """
        return self.append_many([event], block=block)[0]

    def append_many(self, events: list[dict], *, block: bool = True) -> list[dict]:
        """同一把锁内写一批事件：要么全写，要么一条不写（增补 W13.2 的合并卡）。整批用同一个时刻，seq 连续。

        全部事件先过检查（受保护字段、事件类型、隐私闸、唯一键），有一条不过就整批不写。
        """
        if not events:
            raise ChainError("没有要写的事件")
        for event in events:
            bad = [k for k in PROTECTED if k in event]
            if bad:
                raise ChainError(f"调用方不能指定：{bad}")
            if event.get("kind") not in self.kinds:
                raise ChainError(f"未知事件类型：{event.get('kind')}")
            assert_clean(event)
        new_keys = [e["key"] for e in events if e.get("key") is not None]
        if len(set(new_keys)) != len(new_keys):
            raise DuplicateKeyError(next(k for k in new_keys if new_keys.count(k) > 1))
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a+", encoding="utf-8") as lk:
            try:
                fcntl.flock(lk, fcntl.LOCK_EX if block else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise ChainBusyError(str(self.root.name)) from e
            tail = self._tail()                                  # 最后是半行：这里抛 JSONDecodeError，不把上一行当链尾
            bad = tail_problem(self.path)                        # 最后一行完整而少换行符：不接在后面（D1 事后改动 19）
            if bad:
                raise TailError(bad)
            meta = self._load_meta()
            if not self._index_ok(tail, meta):
                self._rebuild_index()
                meta = self._load_meta()
            for key in new_keys:                                 # 这一批的每个键各查一次；批内自己的重复在进锁之前已经查过
                st = self._key_status(key)
                if st is None:                                   # 键文件指向的那一行对不上：重建后再查
                    self._rebuild_index()
                    meta = self._load_meta()
                    st = self._key_status(key)
                    if st is None:
                        raise ChainError(f"重建索引后键仍对不上：{key}")
                if st:
                    raise DuplicateKeyError(key)
            now = self.clock()
            if tail and now < parse_ts(tail["recorded_at"]):
                raise ChainError(f"系统时钟倒退：现在 {iso(now)}，上一条 {tail['recorded_at']}")
            seq, prev, recs = (tail["seq"] if tail else 0), (tail["hash"] if tail else GENESIS), []
            for event in events:
                seq += 1
                rec = {"schema": SCHEMA, **event, "seq": seq, "recorded_at": iso(now), "prev_hash": prev}
                if event["kind"] == "freeze":
                    rec["frozen_at"] = rec["recorded_at"]
                    rec["backfilled"] = now >= parse_ts(rec["result_visible_at"])
                    rec["reconstructed"] = bool(rec["backfilled"] and rec.get("computed_at_freeze"))
                elif event["kind"] == "user_action":
                    rec["late"] = now >= parse_ts(rec["act_deadline"])
                rec["hash"] = prev = record_hash(rec["prev_hash"], rec)
                recs.append(rec)
            lines = [(canonical(r) + "\n").encode("utf-8") for r in recs]
            if self.path.is_symlink():
                raise ChainError("chain.jsonl 是符号链接，不往里写")       # 跟着链接写，会写到别处去（Judge B3 的 BL-3 残留）
            if self.path.exists():
                os.chmod(self.path, 0o644)
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise ChainError("chain.jsonl 是符号链接，不往里写") from e
                raise
            data = b"".join(lines)
            try:
                offset = os.fstat(fd).st_size                     # 持独占锁，没人同时追加
                n = os.write(fd, data)                            # 一次 write：整批一起落盘
                os.fsync(fd)
            finally:
                os.close(fd)
                os.chmod(self.path, 0o444)                        # 写失败也回到只读（Judge B4 3.2）
            if n != len(data):
                # 短写（磁盘满时可能）：链尾现在是半行。不写键文件、index.json、head.json，下一次写入会按事后改动 19 停下
                raise ChainError(f"写链只写进了 {n}/{len(data)} 字节，链尾是半行，要站长按事后改动 19 处理")
            last = recs[-1]
            # 顺序：链 → 键文件 → index.json → head.json。任何一步之前崩溃，下次 index.json 和链尾对不上，整个重建
            dirs: set[Path] = set()
            for r, line in zip(recs, lines, strict=True):
                if r.get("key") is not None:
                    dirs |= self._write_key(r["key"], r["seq"], offset)   # 每条记录自己那一行的起始字节：起始偏移加前面各行的长度
                offset += len(line)
            for d in sorted(dirs, key=lambda x: len(x.parts), reverse=True):   # 键文件的目录项落盘之后才写 index.json（预登记 V15）
                _fsync_dir(d)
            self._write_meta(last["seq"], last["hash"], meta["n_keys"] + len(new_keys))
            tmp = self.head_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"seq": last["seq"], "hash": last["hash"], "recorded_at": last["recorded_at"]}), encoding="utf-8")
            os.replace(tmp, self.head_path)
            return recs

    def verify(self, cal: Calendar | None = None, *, ext_items: set | None = None, ext_views: set | None = None) -> dict:
        """逐行复核。cal 给出时再按日历重算 result_visible_at、backfilled、用户动作的截止。持共享锁，不和写入交错。

        ext_items、ext_views 只给用户链用（增补 W5 第 1 条）：用户动作指向的决策在主链和 views/ 链里，不在本链里。
        两个都不给时与原来逐字相同：只认本链。
        """
        if not self.root.exists():
            return self._verify(cal, ext_items, ext_views)
        with open(self.lock_path, "a+", encoding="utf-8") as lk:
            fcntl.flock(lk, fcntl.LOCK_SH)
            return self._verify(cal, ext_items, ext_views)

    def _verify(self, cal: Calendar | None, ext_items: set | None = None, ext_views: set | None = None) -> dict:
        errors: list[str] = []
        warnings: list[str] = []
        try:
            rows = self._read()
        except json.JSONDecodeError as e:
            return {"ok": False, "n": 0, "errors": [f"有一行不是合法 JSON：{e.msg}"], "warnings": [], "head": None}
        prev, last_t = GENESIS, None
        keys: set[str] = set()
        items: set[str] = set()
        views: set[str] = set()
        for i, r in enumerate(rows, 1):
            where = f"第 {i} 行"
            if r.get("seq") != i:
                errors.append(f"{where}：seq = {r.get('seq')}，应为 {i}")
            if r.get("prev_hash") != prev:
                errors.append(f"{where}：prev_hash 对不上")
            if record_hash(r.get("prev_hash", ""), r) != r.get("hash"):
                errors.append(f"{where}：内容与 hash 不符")
            prev = r.get("hash", "")
            t = parse_ts(r["recorded_at"])
            if last_t is not None and t < last_t:
                errors.append(f"{where}：时间倒退")
            last_t = t
            k = r.get("key")
            if k is not None:
                if k in keys:
                    errors.append(f"{where}：重复的唯一键 {k}")
                keys.add(k)
            try:
                assert_clean({a: b for a, b in r.items() if a not in ("hash", "prev_hash")})
            except ValueError as e:
                errors.append(f"{where}：{e}")
            if r.get("kind") == "freeze":
                errors += self._check_freeze(where, r, cal)
                items |= {x["item_id"] for x in r.get("items", [])}
            elif r.get("kind") == "view":
                views.add(r["digest"][:16])
            elif r.get("kind") == "user_action":
                iid = str(r.get("item_id"))
                known_items = items if ext_items is None else ext_items
                known_views = views if ext_views is None else ext_views
                known = iid.split(":")[1] in known_views if iid.startswith("pv:") and iid.count(":") == 2 else iid in known_items
                if not known:
                    errors.append(f"{where}：用户动作指向账本里没有的决策")
                errors += self._check_action(where, r, cal)
        if self.head_path.exists():
            head = json.loads(self.head_path.read_text(encoding="utf-8"))
            n = len(rows)
            if head["seq"] > n:
                errors.append(f"head 在第 {head['seq']} 条，链只有 {n} 条：尾部被截断")
            elif head["seq"] >= 1 and rows[head["seq"] - 1]["hash"] != head["hash"]:
                errors.append("head 的 hash 与链对不上")
            elif head["seq"] < n:
                warnings.append(f"head 落后 {n - head['seq']} 条（上次写完没来得及更新），下次追加会修正")
        elif rows:
            errors.append("链有内容但没有 head.json")
        return {"ok": not errors, "n": len(rows), "errors": errors, "warnings": warnings, "head": rows[-1]["hash"] if rows else None}

    @staticmethod
    def _check_action(where: str, r: dict, cal: Calendar | None) -> list[str]:
        out = []
        due = parse_ts(r["act_deadline"])
        if cal is not None and due != close_of(cal.next_session(r["decision_date"])):
            out.append(f"{where}：act_deadline 与日历不符")
        if bool(r.get("late")) != (parse_ts(r["recorded_at"]) >= due):
            out.append(f"{where}：late 与时间不符")
        return out

    @staticmethod
    def _check_freeze(where: str, r: dict, cal: Calendar | None) -> list[str]:
        out = []
        if r.get("frozen_at") != r.get("recorded_at"):
            out.append(f"{where}：frozen_at 与 recorded_at 不同")
        if r.get("status") == "ok" and r.get("key") != f"freeze:{r.get('decision_date')}:{r.get('section')}":
            out.append(f"{where}：ok 记录的唯一键不对")
        vis = parse_ts(r["result_visible_at"])
        if cal is not None:
            want = cal.result_visible_at(r["decision_date"])
            if vis != want:
                out.append(f"{where}：result_visible_at 与日历不符（应为 {iso(want)}）")
        bf = parse_ts(r["frozen_at"]) >= vis
        if bool(r.get("backfilled")) != bf:
            out.append(f"{where}：backfilled = {r.get('backfilled')}，按时间应为 {bf}")
        if bool(r.get("reconstructed")) != bool(bf and r.get("computed_at_freeze")):
            out.append(f"{where}：reconstructed 与时间不符")
        return out
