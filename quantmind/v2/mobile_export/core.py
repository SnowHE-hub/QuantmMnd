"""通用外层结构、隐私闸、清单与哈希、原子发布、复核.

目录形状：
  <out_root>/_gen/<数据日>/<代>/{index.json, judge/, research/, ops/}   每次导出一代，写好之后不再改
  <out_root>/<数据日>  → _gen/<数据日>/<代>                              符号链接，原子替换
  <out_root>/latest.json                                                 指向最新数据日，原子替换
  <out_root>/.tmp/、.failed/                                             没发布成的留在这里，不删
哈希链：latest.json 记 index.json 的 sha256；index.json 记每棵树 manifest.json 的 sha256；manifest.json 记每个文件的 sha256。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path

from quantmind.v2.decision_ledger.privacy import find_violation
from quantmind.v2.decision_ledger.timing import iso

SCHEMA = 1
GENERATOR = "mobile_export/1"
TREES = ("judge", "research", "ops", "users/u01")       # users/u01 只有站长的记录状态，没有任何持仓内容
STATUSES = ("ok", "stale", "missing", "failed", "unknown", "insufficient")
BLOCKED_REASON = "导出前的隐私检查拦下了这份文件，没有写出内容"


class ExportError(RuntimeError):
    pass


def clean(x):
    """变成 JSON 能表示的东西：非有限浮点数变 None，numpy 标量变 Python 标量。"""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, (str, int, bool)) or x is None:
        return x
    if hasattr(x, "item"):
        return clean(x.item())
    return str(x)


def envelope(status: str, *, as_of: str | None, expected_as_of: str, generated_at: str, source: str, data=None, reason: str | None = None,
             labels=(), notes=()) -> dict:
    """《接口与权限契约》第 3 节的通用状态字段。状态由导出任务写好，手机不推断。"""
    if status not in STATUSES:
        raise ExportError(f"未知状态：{status}")
    if status != "ok" and not reason:
        raise ExportError("状态不是 ok 时必须给原因")
    if status in ("missing", "failed", "unknown"):
        data = None                       # 没有数据就是没有，不放占位，也不拿更早的顶替
    return {"status": status, "reason": reason, "as_of": as_of, "expected_as_of": expected_as_of, "generated_at": generated_at,
            "source": source, "labels": list(labels), "notes": list(notes), "data": clean(data)}


def with_staleness(doc: dict) -> dict:
    """内容本身没问题但数据日落后于应到日：标 stale，写明两个日期。"""
    if doc["status"] == "ok" and doc["as_of"] and doc["as_of"] < doc["expected_as_of"]:
        return doc | {"status": "stale", "reason": f"应为 {doc['expected_as_of']}，现为 {doc['as_of']}",
                      "labels": [*doc["labels"], f"陈旧（截至 {doc['as_of']}）"]}
    return doc


def dumps(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8")


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def gate(doc: dict) -> tuple[dict, str | None]:
    """写出前的隐私闸：禁用键名或金额样式的文字，命中就整份换成 failed，内容一个字不写。返回 (文件, 命中的路径)。"""
    hit = find_violation(doc)
    if hit is None:
        return doc, None
    return envelope("failed", as_of=doc.get("as_of"), expected_as_of=doc["expected_as_of"], generated_at=doc["generated_at"],
                    source=doc.get("source") or "", reason=BLOCKED_REASON), hit


def tree_hash(files: list[dict]) -> str:
    return sha256("\n".join(f"{f['path']}\t{f['sha256']}\t{f['bytes']}" for f in sorted(files, key=lambda f: f["path"])).encode("utf-8"))


def content_key(trees: dict) -> str:
    """去掉生成时刻之后的内容指纹：两次导出内容相同就不发新的一代。"""
    body = {t: {p: {k: v for k, v in d.items() if k != "generated_at"} for p, d in docs.items()} for t, docs in trees.items()}
    return sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def _write(p: Path, data: bytes) -> None:
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(p: Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _replace_file(p: Path, data: bytes) -> None:
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{secrets.token_hex(3)}")
    _write(tmp, data)
    os.replace(tmp, p)
    _fsync_dir(p.parent)


def write_generation(dirpath: Path, data_date: str, trees: dict, meta: dict) -> dict:
    """把一代快照完整写进 dirpath（还没发布）。返回 index。"""
    index = {"schema": SCHEMA, "generator": GENERATOR, "data_date": data_date, **meta, "content_key": content_key(trees), "trees": {}}
    for t in TREES:
        files = []
        for rel, doc in sorted(trees[t].items()):
            b = dumps(doc)
            _write(dirpath / t / rel, b)
            files.append({"path": rel, "sha256": sha256(b), "bytes": len(b), "status": doc["status"]})
        man = {"schema": SCHEMA, "generator": GENERATOR, "tree": t, "data_date": data_date, **meta, "files": files, "tree_sha256": tree_hash(files)}
        mb = dumps(man)
        _write(dirpath / t / "manifest.json", mb)
        _fsync_dir(dirpath / t)
        index["trees"][t] = {"manifest": f"{t}/manifest.json", "manifest_sha256": sha256(mb), "tree_sha256": man["tree_sha256"], "n_files": len(files)}
    _write(dirpath / "index.json", dumps(index))
    for d in [dirpath, *(p for p in dirpath.rglob("*") if p.is_dir())]:      # 中间一级目录（users/）也要 700
        os.chmod(d, 0o700)
    _fsync_dir(dirpath)
    return index


def verify_snapshot(dirpath: Path) -> dict:
    """从 index.json 往下逐级复算哈希；清单之外多出来的文件也算错。"""
    errors: list[str] = []
    n = 0
    try:
        index = json.loads((dirpath / "index.json").read_bytes())
    except (OSError, ValueError):
        return {"ok": False, "errors": ["读不到 index.json"], "n_files": 0}
    for t in TREES:
        ent = index.get("trees", {}).get(t)
        if ent is None:
            errors.append(f"{t}：index.json 里没有这棵树")
            continue
        try:
            mb = (dirpath / t / "manifest.json").read_bytes()
            man = json.loads(mb)
        except (OSError, ValueError):
            errors.append(f"{t}：读不到 manifest.json")
            continue
        if sha256(mb) != ent["manifest_sha256"]:
            errors.append(f"{t}：manifest.json 与 index.json 记的哈希不符")
        if tree_hash(man["files"]) != man.get("tree_sha256") or man.get("tree_sha256") != ent["tree_sha256"]:
            errors.append(f"{t}：tree_sha256 复算不符")
        listed = set()
        for f in man["files"]:
            listed.add(f["path"])
            try:
                b = (dirpath / t / f["path"]).read_bytes()
            except OSError:
                errors.append(f"{t}/{f['path']}：清单里有，文件没有")
                continue
            n += 1
            if sha256(b) != f["sha256"] or len(b) != f["bytes"]:
                errors.append(f"{t}/{f['path']}：内容与清单的哈希不符")
        on_disk = {str(p.relative_to(dirpath / t)) for p in (dirpath / t).rglob("*") if p.is_file()} - {"manifest.json"}
        for extra in sorted(on_disk - listed):
            errors.append(f"{t}/{extra}：清单里没有这个文件")
    return {"ok": not errors, "errors": errors, "n_files": n, "data_date": index.get("data_date"), "content_key": index.get("content_key")}


def verify_latest(out_root: Path) -> dict:
    """从 latest.json 起查：它记的 index.json 哈希、哪一代，要和链接实际指向的那一代一致；再往下逐级复算。"""
    try:
        latest = json.loads((out_root / "latest.json").read_bytes())
        d, gen = latest["data_date"], latest["generation"]
    except (OSError, ValueError, KeyError):
        return {"ok": False, "errors": ["读不到 latest.json，或它缺字段"], "n_files": 0}
    errors = []
    link = out_root / str(d)
    try:
        target = os.readlink(link)
    except OSError:
        target = None
    if target != os.path.join("_gen", str(d), str(gen)):
        errors.append("latest.json 记的这一代与数据日链接指向的不一致")
    try:
        ib = (out_root / "_gen" / str(d) / str(gen) / "index.json").read_bytes()
    except OSError:
        return {"ok": False, "errors": [*errors, "latest.json 指的这一代不存在"], "n_files": 0}
    if sha256(ib) != latest.get("index_sha256"):
        errors.append("index.json 与 latest.json 记的哈希不符")
    v = verify_snapshot(out_root / "_gen" / str(d) / str(gen))
    return v | {"ok": v["ok"] and not errors, "errors": errors + v["errors"], "generation": gen}


def write_last_run(out_root: Path, rec: dict) -> None:
    """每次运行都留一行痕迹（不进哈希链）：导出跑了但没变化，和导出没跑，从这里分得出来。"""
    out_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(out_root, 0o700)
    _replace_file(out_root / "last_run.json", dumps(rec))


def current_index(out_root: Path, data_date: str) -> dict | None:
    try:
        return json.loads((out_root / data_date / "index.json").read_bytes())
    except (OSError, ValueError):
        return None


def publish(out_root: Path, data_date: str, trees: dict, meta: dict, now: datetime) -> dict:
    """写临时目录 → 复核 → 改名成一代 → 换符号链接 → 换 latest.json。任何一步之前失败，已发布的内容都不变。"""
    key = content_key(trees)
    cur = current_index(out_root, data_date)
    if cur is not None and cur.get("content_key") == key:
        return {"published": False, "unchanged": True, "data_date": data_date, "generation": os.path.basename(os.path.realpath(out_root / data_date))}
    gen = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    tmp_parent = out_root / ".tmp"
    tmp_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = tmp_parent / f"{data_date}.{gen}.{os.getpid()}.{secrets.token_hex(3)}"
    tmp.mkdir(mode=0o700)
    try:
        index = write_generation(tmp, data_date, trees, meta)
        v = verify_snapshot(tmp)
        if not v["ok"]:
            raise ExportError("写完复核不通过：" + "；".join(v["errors"][:3]))
    except BaseException:
        failed = out_root / ".failed"
        failed.mkdir(exist_ok=True, mode=0o700)
        os.rename(tmp, failed / tmp.name)          # 只隔离不删除
        raise
    dest_parent = out_root / "_gen" / data_date
    dest_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest, n = dest_parent / gen, 1
    while dest.exists():
        n += 1
        dest = dest_parent / f"{gen}-{n}"
    for d in (out_root, out_root / "_gen", dest_parent, tmp_parent):      # mkdir(parents=True) 只给最末一级设权限，这里补齐
        os.chmod(d, 0o700)
    os.rename(tmp, dest)
    _fsync_dir(dest_parent)
    lnk = out_root / f".{data_date}.lnk.{os.getpid()}.{secrets.token_hex(3)}"
    os.symlink(os.path.join("_gen", data_date, dest.name), lnk)
    os.replace(lnk, out_root / data_date)
    _fsync_dir(out_root)
    latest_p = out_root / "latest.json"
    try:
        latest = json.loads(latest_p.read_bytes())
    except (OSError, ValueError):
        latest = None
    moved = latest is None or str(latest.get("data_date", "")) <= data_date      # 补导旧日子不把 latest 往回拨
    if moved:
        _replace_file(latest_p, dumps({"schema": SCHEMA, "data_date": data_date, "generation": dest.name, "path": data_date,
                                       "index_sha256": sha256((dest / "index.json").read_bytes()), "generated_at": iso(now)}))
    return {"published": True, "unchanged": False, "data_date": data_date, "generation": dest.name, "latest_moved": moved,
            "n_files": sum(x["n_files"] for x in index["trees"].values()), "content_key": key}
