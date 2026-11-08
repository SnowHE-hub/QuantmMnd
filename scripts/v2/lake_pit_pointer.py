"""scripts/v2/lake_pit_pointer.py — lake_pit 的"当前快照"指针（V2 U15）：查看与切换。切换由人工或主控决定，本脚本不自动切。

指针就是路径 data/lake_pit 本身。所有读取方（四维 pillars/sources、pit_fundamentals、arena、助手 versions / pit_versions、
Line A DataTools.pit_versions、T-039 build_fnd_pit）都按固定路径 data/lake_pit/<表>.parquet 读，**不改任何读取代码**：
- 现在（默认）：data/lake_pit 是 2026-10-22 那次拉取的真实目录 = 当前快照是 20261022；
- 切换：data/lake_pit 变成指向 data/lake_pit_snapshots/<日期>/ 的符号链接（原子替换）。读取方看到的路径字符串不变；
  第一次切换时，原来的真实目录整体移到 data/lake_pit_snapshots/<它的 manifest 构建日期>/（同一文件系统内 rename，
  不复制、不删除，文件的字节和 mtime 都不变），再建链接；
- 回退：switch 20261022。
为什么用符号链接而不是配置项：四维的输入签名（pillars/sources._pit_fina 的 inputs_sig）记录了路径、大小与 mtime，
只要路径字符串不变、数据相同，读取方的输出就逐字节不变（tests/v2/test_lake_pit_refresh.py 与 scripts/v2/lake_pit_switch_check.py 对照）。

用法：
  python scripts/v2/lake_pit_pointer.py --data-root /home/lenovo/projects/quantmind status
  python scripts/v2/lake_pit_pointer.py --data-root ... switch 20261101 [--dry-run]
  python scripts/v2/lake_pit_pointer.py --data-root ... switch 20261022            # 回退
  python scripts/v2/lake_pit_pointer.py --data-root ... switch 20261101 --force-busy "<为什么现在必须切>"   # 有读取方也切（记日志）
切换记一行到 data/lake_pit_snapshots/_pointer_log.jsonl。

切换前检查（U15 Judge 跟进）：可能有人在读 lake_pit 时**拒绝切换**，读取方按路径反复打开 data/lake_pit（pit_versions._read、
pillars/sources），中途切换会让一次计算前后读到两份快照，事后看不出来：
- 在运行的 qm-* systemd 用户单元，命令里有读 lake_pit 的任务名（U16 t054、四维 pillars、daily_v2、regime、arena、助手、回填等，READER_RE）；
- 在运行的进程（python / sh），命令行同样匹配 READER_RE（不经 systemd 手工起的）；
- heavy_run 的全局锁（/home/lenovo/c3_scratch/heavy.lock）被占着：拿不到就拒绝；拿到就**一直拿着直到切换完成**，切换期间不会有新的重任务开始；
- 任何进程在 data/lake_pit 下有打开的文件、mmap 或工作目录（扫 /proc/*/fd、maps、cwd；只看得到本用户的进程）。
查不清（systemctl 不可用等）也按"可能在读"算。--force-busy "<原因>" 越过检查，原因和当时的检查结果写进日志。
第一次切换不留空档：先建临时链接，用 renameat2(RENAME_EXCHANGE) 把它和真实目录原子对调（data/lake_pit 一直存在），
再把换下来的真实目录改名到 lake_pit_snapshots/<日期>/；之后的切换用 os.replace 原子替换链接。
"""
from __future__ import annotations

import argparse
import ctypes
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SNAP_DIR = "data/lake_pit_snapshots"
CURRENT = "data/lake_pit"
HEAVY_LOCK = Path(os.environ.get("QM_HEAVY_LOCK", "/home/lenovo/c3_scratch/heavy.lock"))
# 读 lake_pit 的任务：U16 / T-054、四维、每日运行、v4 状态（regime 进程里常带着四维）、竞技场、助手、各类回填、lake_pit 自己的脚本
READER_RE = re.compile(r"t054|u16|pillars|daily_v2|cron_daily|regime|arena|assistant|backfill|pit_fundamentals|pit_versions|"
                       r"refresh_lake_pit|lake_pit_switch_check|build_fnd_pit|versions_eval")


def _ancestors() -> set[int]:
    """本进程和它的祖先（启动本脚本的 shell 命令行里也有这些字样，不能算读取方）。"""
    out, pid = set(), os.getpid()
    while pid > 1 and pid not in out:
        out.add(pid)
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return out


def busy_units(run=subprocess.run) -> list[str]:
    """在运行的 qm-* 用户单元里，命令匹配 READER_RE 的；查不了 systemd 也返回一条（按"可能在读"算）。"""
    env = {**os.environ}
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={env['XDG_RUNTIME_DIR']}/bus")
    try:
        r = run(["systemctl", "--user", "list-units", "qm-*", "--state=active", "--plain", "--no-legend"],
                capture_output=True, text=True, timeout=30, env=env)
        if r.returncode != 0:
            return [f"systemd：查不了在运行的单元（rc {r.returncode}）"]
        out = []
        for unit in (ln.split()[0] for ln in r.stdout.splitlines() if ln.strip()):
            s = run(["systemctl", "--user", "show", unit, "-p", "ExecStart", "--value"], capture_output=True, text=True, timeout=30, env=env)
            if s.returncode != 0 or READER_RE.search(unit) or READER_RE.search(s.stdout):
                out.append(f"systemd 单元 {unit} 在运行")
        return out
    except (OSError, subprocess.SubprocessError) as e:
        return [f"systemd：查不了在运行的单元（{type(e).__name__}）"]


def busy_processes(lake_pit: Path, proc: Path = Path("/proc")) -> list[str]:
    """命令行匹配 READER_RE 的 python / sh 进程，以及在 lake_pit 下有打开文件、mmap、工作目录的进程。"""
    real = os.path.realpath(lake_pit)
    roots = {real.rstrip("/") + "/", str(lake_pit).rstrip("/") + "/"}
    mine, out = _ancestors(), []

    def under(p: str) -> bool:
        p = p.split(" (deleted)")[0]
        return any((p + "/").startswith(r) for r in roots)
    for d in proc.iterdir():
        if not d.name.isdigit() or int(d.name) in mine:
            continue
        try:
            argv = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        cmd = " ".join(a.decode("utf-8", "replace") for a in argv if a)
        exe = os.path.basename(argv[0].decode("utf-8", "replace")) if argv and argv[0] else ""
        if (exe.startswith("python") or exe in ("bash", "sh") or ".py" in cmd) and READER_RE.search(cmd):
            out.append(f"进程 {d.name}：{cmd[:160]}")
            continue
        hit = None
        try:
            if under(os.readlink(d / "cwd")):
                hit = "工作目录"
            for fd in (d / "fd").iterdir() if hit is None else ():
                try:
                    if under(os.readlink(fd)):
                        hit = f"打开的文件 {os.readlink(fd)}"
                        break
                except OSError:
                    continue
            if hit is None:
                for ln in (d / "maps").read_text(errors="replace").splitlines():
                    parts = ln.split(None, 5)
                    if len(parts) == 6 and under(parts[5]):
                        hit = f"mmap {parts[5]}"
                        break
        except OSError:
            continue                                       # 别人的进程或已退出：看不到
        if hit:
            out.append(f"进程 {d.name} 在 lake_pit 下有{hit}：{cmd[:120]}")
    return out


def readers_busy(root: Path) -> list[str]:
    """所有"可能有人在读 lake_pit"的理由；空 = 可以切。heavy 锁另在 switch() 里拿。"""
    return busy_units() + busy_processes(root / CURRENT)


def take_heavy_lock(path: Path | None):
    """拿 heavy_run 的全局锁（不等待）。返回 (文件对象或 None, 拿不到的理由或 None)。"""
    if path is None:
        return None, None
    f = open(path, "a")                                     # noqa: SIM115  切换结束才关
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None, f"heavy_run 锁 {path} 被占着（有重任务在跑或在排队）"
    return f, None


def exchange(a: Path, b: Path) -> None:
    """renameat2(RENAME_EXCHANGE)：两个路径原子对调（Linux 3.15+，ext4 支持）。"""
    libc = ctypes.CDLL(None, use_errno=True)
    fn = libc.renameat2
    fn.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    if fn(-100, os.fsencode(str(a)), -100, os.fsencode(str(b)), 2) != 0:     # AT_FDCWD = -100，RENAME_EXCHANGE = 2
        e = ctypes.get_errno()
        raise OSError(e, f"renameat2 RENAME_EXCHANGE 失败：{os.strerror(e)}", str(a))


def _sha(p: Path) -> str | None:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None


def built_date(d: Path) -> str | None:
    """快照目录的日期：_provenance.json 的 snapshot_date；没有就用 manifest.json 的 built（10-22 那次只有 built）。"""
    prov = d / "_provenance.json"
    if prov.exists():
        s = json.loads(prov.read_text(encoding="utf-8")).get("snapshot_date")
        if s:
            return str(s)
    man = d / "manifest.json"
    if man.exists():
        b = json.loads(man.read_text(encoding="utf-8")).get("built", "")
        return b[:10].replace("-", "") or None
    return None


def status(root: Path) -> dict:
    cur = root / CURRENT
    snaps = root / SNAP_DIR
    real = cur.resolve() if cur.exists() else None
    out = {"current_path": str(cur), "is_symlink": cur.is_symlink(), "resolves_to": str(real) if real else None,
           "current_snapshot": built_date(real) if real else None,
           "current_manifest_sha256": _sha(cur / "manifest.json"),
           "snapshots": sorted(p.name for p in snaps.iterdir() if p.is_dir() and not p.name.startswith(".")) if snaps.exists() else [],
           "staging": sorted(p.name for p in snaps.iterdir() if p.name.startswith(".staging_")) if snaps.exists() else []}
    if cur.exists() and not cur.is_symlink():
        out["note"] = f"data/lake_pit 是真实目录（快照 {out['current_snapshot']}），第一次 switch 时会把它移到 {SNAP_DIR}/{out['current_snapshot']}/"
    return out


def switch(root: Path, date: str, dry_run: bool = False, log=print, *, check=readers_busy, heavy_lock: Path | None = HEAVY_LOCK,
           force: str | None = None) -> dict:
    """切换 data/lake_pit 到 lake_pit_snapshots/<date>。可能有人在读就拒绝（SystemExit），除非 force 给了原因。
    check(root) → 理由列表；heavy_lock 拿到后一直拿着直到切换结束（None = 不拿，只给测试用）。"""
    cur, snaps = root / CURRENT, root / SNAP_DIR
    target = snaps / date
    actions = []
    first = cur.exists() and not cur.is_symlink()
    if first:                                                     # 第一次：原真实目录收进快照目录（rename，不复制不删除）
        own = built_date(cur)
        if not own:
            raise SystemExit("data/lake_pit 没有 manifest.json / _provenance.json，不知道它是哪一天的快照，不切换")
        if own == date:
            log(json.dumps({"to": date, "noop": f"data/lake_pit 已经是 {date}"}, ensure_ascii=False))
            return {"to": date, "noop": True, "dry_run": dry_run}
        home = snaps / own
        if home.exists() or home.is_symlink():
            raise SystemExit(f"{home} 已存在，不能把 data/lake_pit 移过去（不覆盖）")
        actions.append(("move", str(cur), str(home)))
    if not target.exists():
        raise SystemExit(f"快照 {target} 不存在")
    if not (target / "manifest.json").exists():
        raise SystemExit(f"快照 {target} 没有 manifest.json（不是完整发布的快照）")
    actions.append(("link", str(cur), os.path.relpath(target, cur.parent)))
    lock, lock_why = take_heavy_lock(heavy_lock)
    try:
        busy = ([lock_why] if lock_why else []) + list(check(root))
        rec = {"at": datetime.now().isoformat(timespec="seconds"), "from": status(root)["current_snapshot"], "to": date,
               "actions": actions, "method": "renameat2-exchange" if first else "replace-link", "dry_run": dry_run, "busy": busy}
        if busy and force:
            rec["forced"] = force
        if dry_run:
            log(json.dumps(rec, ensure_ascii=False))
            return rec
        if busy and not force:
            raise SystemExit("可能有人在读 lake_pit，不切换：\n  " + "\n  ".join(busy)
                             + "\n等它们结束再切；确实要现在切，用 --force-busy \"<原因>\"（会记进 _pointer_log.jsonl）")
        snaps.mkdir(parents=True, exist_ok=True)
        tmp = cur.with_name(f".lake_pit.link.{os.getpid()}")
        if tmp.is_symlink() or tmp.exists():
            tmp.unlink()
        os.symlink(actions[-1][2], tmp)
        if first:
            exchange(tmp, cur)                                      # 原子对调：data/lake_pit 变成链接，真实目录换到 tmp 名下
            os.rename(tmp, actions[0][2])                           # 再改名到 lake_pit_snapshots/<日期>/（同一文件系统）
        else:
            os.replace(tmp, cur)                                    # 原子替换旧链接
        rec["after"] = status(root)
        with (snaps / "_pointer_log.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        log(json.dumps(rec, ensure_ascii=False))
        if busy:
            print(f"[lake_pit_pointer] 有读取方时强制切换（{force}）：{busy}", file=sys.stderr, flush=True)
        return rec
    finally:
        if lock is not None:
            lock.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-root", type=Path, required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    s = sub.add_parser("switch")
    s.add_argument("date")
    s.add_argument("--dry-run", action="store_true", help="只打印要做的操作和读取方检查的结果")
    s.add_argument("--force-busy", metavar="原因", default=None, help="有读取方也切；原因和检查结果写进 _pointer_log.jsonl")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print(json.dumps(status(a.data_root), ensure_ascii=False, indent=1))
        return 0
    if a.force_busy is not None and not a.force_busy.strip():
        raise SystemExit("--force-busy 要写明原因")
    switch(a.data_root, a.date, a.dry_run, force=a.force_busy)
    return 0


if __name__ == "__main__":
    sys.exit(main())
