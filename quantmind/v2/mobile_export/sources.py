"""只读数据源：路径配置和各种读取函数.

这里的每个函数都只用读模式打开文件。决策账本链不经过 Chain.read()：它会以追加模式打开生产目录里的 .lock。
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from quantmind.v2 import research_root
from quantmind.v2.decision_ledger.chain import GENESIS, record_hash
from quantmind.v2.decision_ledger.timing import Calendar, iso

PROD = Path("/home/lenovo/projects/quantmind/data")
PERSONAL = ".local/share/quantmind"          # 个人目录前缀：任何配置的路径都不许落在它下面
# 一律以 \Z 结尾（$ 会放过末尾的一个换行）、数字写 [0-9]（\d 会认 Unicode 数字）：事后改动 28.4
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_CRON_RE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}) (.*)\Z")
_STEP_RE = re.compile(r"^(\S+) (start|exit)(?: (-?[0-9]+))? ([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2})(?: \((\w+)\))?\s*\Z")


@dataclass(frozen=True)
class Paths:
    """全部路径都能换，测试用临时目录。缺省值指向生产产物（只读）和新的输出路径。"""

    data_root: Path = PROD / "line_a_v2"
    claude_root: Path | None = None            # research/daily/ 的第二个根；None = 主根同级、名字加 _claude（research_root 的缺省）
    log_dir: Path = Path("/home/lenovo/t030_scratch/logs/daily")
    lake: Path = PROD / "lake"
    out_root: Path = Path.home() / "qm_app/snapshots"
    marker: Path = Path.home() / "qm_app/export.enabled"
    local_tz: str = "Australia/Sydney"         # cron.log、status 里不带时区的时刻按这个时区读
    allow_roots: tuple[Path, ...] = (Path.home() / "qm_app",)        # 输出目录的白名单前缀
    gw_state: Path = Path.home() / ".local/state/qm-mobile"           # 网关的状态目录（只读）：退路期间回执和信心记在那里

    @property
    def ledger_dir(self) -> Path:
        return self.data_root / "v2/decision_ledger"

    @property
    def research_claude(self) -> Path:
        return self.claude_root if self.claude_root is not None else research_root.claude_root(self.data_root)

    @property
    def default_claude(self) -> Path:
        """按主根推出的缺省 Claude 根（不论有没有另配 claude_root）。S1 增补 I：build 经这里取，不直接碰 research_root 模块。"""
        return research_root.claude_root(self.data_root)

    def research_pick(self, d: str, name: str) -> research_root.Pick:
        """research/daily/<d>/<name> 取哪个根里的那份。规则只有一处：quantmind/v2/research_root.py（D1 事后改动 17）。

        主根优先；Claude 根从生效日起才算候选；大脑备忘要“是 JSON 对象且 as_of 等于当天”才算可用。与冻结用的是同一个函数、同样的参数。
        """
        usable = research_root.memo_usable if name == "brain_memo.json" else None
        return research_root.pick(d, name, self.data_root, claude=self.claude_root, usable=usable, allow_claude=True)

    def check(self) -> None:
        """输出只能写在白名单前缀下（缺省只有 ~/qm_app），并且不在任何 git 检出、生产数据目录或个人目录里。

        先按字面查一遍个人目录（连 resolve 都不做，不去碰那个目录），resolve 之后再查一遍：符号链接绕不过去。
        """
        every = (self.data_root, self.lake, self.log_dir, self.out_root, self.marker, self.gw_state, self.research_claude, *self.allow_roots)
        for p in every:
            if PERSONAL in str(p):
                raise ValueError("数据源和快照都不能指向个人目录")
        real = {p: p.resolve() for p in every}
        for r in real.values():
            if PERSONAL in str(r):
                raise ValueError("数据源和快照都不能经符号链接指向个人目录")
        out = real[self.out_root]
        if not any(_under(out, real[a]) for a in self.allow_roots):
            raise ValueError("快照只能写在 " + "、".join(str(a) for a in self.allow_roots) + " 下（临时目录要用 QM_MOBILE_EXPORT_ALLOW_ROOT 显式放行）")
        for b in (self.data_root, self.lake, self.log_dir, self.research_claude):
            if _under(out, real[b]):
                raise ValueError(f"快照只能写到新路径，不能写在 {b} 下")
        for d in (out, *out.parents):
            if (d / ".git").exists():
                raise ValueError(f"快照不能写在 git 检出 {d} 里")


def _under(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


def paths_from_env() -> Paths:
    """环境变量换路径。QM_MOBILE_EXPORT_ROOT 换输出目录（marker 跟着它走），QM_MOBILE_EXPORT_MARKER 单独换 marker；

    QM_MOBILE_EXPORT_DATA_ROOT、_CLAUDE_ROOT、_LOG_DIR、_LAKE 换数据源，给演练和测试用，生产不用设。
    """
    env = os.environ.get
    kw: dict = {}
    if env("QM_MOBILE_EXPORT_ROOT"):
        kw["out_root"] = Path(env("QM_MOBILE_EXPORT_ROOT"))
        kw["marker"] = kw["out_root"].parent / "export.enabled"
    if env("QM_MOBILE_EXPORT_MARKER"):
        kw["marker"] = Path(env("QM_MOBILE_EXPORT_MARKER"))
    for name, key in (("data_root", "DATA_ROOT"), ("log_dir", "LOG_DIR"), ("lake", "LAKE")):
        if env(f"QM_MOBILE_EXPORT_{key}"):
            kw[name] = Path(env(f"QM_MOBILE_EXPORT_{key}"))
    if env("QM_MOBILE_EXPORT_ALLOW_ROOT"):
        kw["allow_roots"] = (Path.home() / "qm_app", *(Path(x) for x in env("QM_MOBILE_EXPORT_ALLOW_ROOT").split(":") if x))
    if env("QM_MOBILE_GW_STATE"):
        kw["gw_state"] = Path(env("QM_MOBILE_GW_STATE"))
    if env("QM_MOBILE_EXPORT_CLAUDE_ROOT"):
        kw["claude_root"] = Path(env("QM_MOBILE_EXPORT_CLAUDE_ROOT"))
    return Paths(**kw)


def enabled(paths: Paths) -> bool:
    """开关默认关。环境变量或 marker 文件任一成立才算开。"""
    if os.environ.get("QM_MOBILE_EXPORT") == "1":
        return True
    return PERSONAL not in str(paths.marker) and paths.marker.is_file()


# ---------------------------------------------------------------------------- 小工具
def read_json(p: Path):
    """读不到或不是合法 JSON 都返回 None：缺和坏对导出来说是同一件事，都不能当 ok。"""
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_jsonl(p: Path) -> list[dict]:
    """只追加日志：读不到就是空；最后一行写了一半就丢掉。只按换行符切行（D1 事后改动 18）。"""
    try:
        lines = p.read_text(encoding="utf-8-sig", errors="replace").split("\n")      # utf-8-sig：开头的 BOM 不让第一条记录被丢掉（事后改动 28.7）
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            x = json.loads(ln)
        except ValueError:
            continue
        if isinstance(x, dict):
            out.append(x)
    return out


def mtime_iso(p: Path) -> str | None:
    try:
        return iso(datetime.fromtimestamp(p.stat().st_mtime, UTC))
    except OSError:
        return None


def local_iso(s: str, tz: str) -> str:
    """日志里不带时区的本机时刻 → 带偏移的统一写法。"""
    return iso(datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo(tz)))


def last_dated_dir(parent: Path, before: str) -> str | None:
    """parent 下早于 before 的最近一个日期目录名。只为在缺失时说明“最近一次是哪天”，不拿它的内容顶替。"""
    try:
        names = sorted(x.name for x in parent.iterdir() if DATE_RE.match(x.name) and x.name < before)
    except OSError:
        return None
    return names[-1] if names else None


def load_calendar(paths: Paths) -> Calendar:
    return Calendar.load(paths.lake)


# ---------------------------------------------------------------------------- 夜间生产
def cron_events(paths: Paths) -> list[dict] | None:
    """cron.log → 事件列表。文件不存在返回 None。"""
    p = paths.log_dir / "cron.log"
    try:
        lines = p.read_text(encoding="utf-8-sig", errors="replace").splitlines()      # utf-8-sig：开头的 BOM 不挡住第一行（事后改动 28.6）
    except OSError:
        return None
    out = []
    for ln in lines:
        m = _CRON_RE.match(ln)
        if not m:
            continue
        ts, rest = m.groups()
        ev = None
        if rest.startswith("END="):
            ev = {"kind": "start", "date": rest[4:14]}
        elif rest.startswith("done "):
            ev = {"kind": "done", "date": rest[5:15]}
        elif rest.startswith("FAILED "):
            ev = {"kind": "failed", "date": rest[7:17]}
        elif rest.startswith("HELD "):            # 可靠性分级打开时：主线完成，V2 等待
            ev = {"kind": "held", "date": rest[5:15]}
        elif rest.startswith("STALE "):           # 完成之后的判定：部分陈旧或仅核心，原话留在 raw 里
            ev = {"kind": "stale", "date": rest[6:16], "raw": " ".join(rest[17:].split()[:1])}
        if ev and DATE_RE.match(ev["date"]):
            out.append(ev | {"at": local_iso(ts, paths.local_tz)})
    return out


def cron_log_start(paths: Paths) -> str | None:
    """cron.log 第一行（带时刻的那一行）的日期，也就是这份日志从哪天开始记的。日志被覆盖或轮转之后，这一天之前的日子查不到记录。

    不用“所有事件日期的最小值”：日志里补跑旧日期的一行（END=更早的日子）会把它拉到日志根本没覆盖的地方（Judge B5 的 C2）。
    """
    p = paths.log_dir / "cron.log"
    try:
        with open(p, encoding="utf-8-sig", errors="replace") as f:      # 同上（事后改动 28.6）
            for ln in f:
                m = _CRON_RE.match(ln.rstrip("\n"))           # 逐行迭代时行尾带 \n；原来靠 $ 放过它，改成 \Z 之后在这里去掉（事后改动 28.4）
                if m:
                    return m.group(1)[:10]
    except OSError:
        return None
    return None


def last_done(events: list[dict] | None) -> str | None:
    """所有 done <日期> 里最大的那个，不是最后一行：晚完成的日子不会被漏掉。"""
    done = [e["date"] for e in events or [] if e["kind"] == "done"]
    return max(done) if done else None


def day_steps(paths: Paths, d: str) -> list[dict] | None:
    """<日志目录>/<YYYYMMDD>/status → 每步的开始、结束、退出码。文件不存在返回 None。"""
    p = paths.log_dir / d.replace("-", "") / "status"
    try:
        lines = p.read_text(encoding="utf-8-sig", errors="replace").splitlines()      # utf-8-sig：开头的 BOM 不粘到第一个步骤名上（事后改动 28.5）
    except OSError:
        return None
    steps: dict = {}
    for ln in lines:
        m = _STEP_RE.match(ln)
        if not m:
            continue
        name, what, rc, ts, flag = m.groups()
        s = steps.setdefault(name, {"name": name, "started_at": None, "ended_at": None, "rc": None, "soft": False})
        if what == "start":
            s |= {"started_at": local_iso(ts, paths.local_tz), "ended_at": None, "rc": None}     # 重试：以最后一次为准
        else:
            s |= {"ended_at": local_iso(ts, paths.local_tz), "rc": int(rc) if rc is not None else None, "soft": flag == "soft"}
    for s in steps.values():
        s["status"] = "unknown" if s["rc"] is None else "ok" if s["rc"] == 0 else "failed"
    return list(steps.values())


# ---------------------------------------------------------------------------- 决策账本（只读、不加锁）
def read_chain(root: Path, *, retry_sleep: float = 0.2) -> dict:
    """读主链并复核哈希。不拿锁；读到半行或 head 对不上时隔一小会儿重读一次再下结论，避免把一次并发写读成失败。

    这里只复核 seq、prev_hash、hash 和 head，不做日历复核；完整的 verify 由账本自己的定时任务跑。
    """
    res = _read_chain_once(root)
    if res["exists"] and (res["partial_tail"] or not res["hash_ok"]):
        time.sleep(retry_sleep)
        res = _read_chain_once(root)
    return res


def _read_chain_once(root: Path) -> dict:
    p = root / "chain.jsonl"
    try:
        raw = p.read_bytes()
    except OSError:
        return {"exists": False, "rows": [], "errors": ["没有 chain.jsonl"], "partial_tail": False, "hash_ok": False}
    rows, errors, partial = [], [], False
    lines = [x for x in raw.split(b"\n") if x.strip()]
    for i, ln in enumerate(lines, 1):
        try:
            rows.append(json.loads(ln.decode("utf-8")))
        except ValueError:
            if i == len(lines) and not raw.endswith(b"\n"):
                partial = True
            else:
                errors.append(f"第 {i} 行不是合法 JSON")
                break
    prev = GENESIS
    for i, r in enumerate(rows, 1):
        if r.get("seq") != i or r.get("prev_hash") != prev or record_hash(r.get("prev_hash", ""), r) != r.get("hash"):
            errors.append(f"第 {i} 行与哈希链对不上")
            break
        prev = r["hash"]
    head = read_json(root / "head.json")
    if rows and not errors:
        if head is None:
            errors.append("链有内容但读不到 head.json")
        elif head.get("seq", 0) > len(rows) and not partial:
            errors.append("head 超过链的长度：尾部被截断")
        elif 1 <= head.get("seq", 0) <= len(rows) and rows[head["seq"] - 1]["hash"] != head.get("hash"):
            errors.append("head 的 hash 与链对不上")
    elif not rows and not errors and head is not None and head.get("seq", 0) > 0 and not partial:
        errors.append("head 超过链的长度：尾部被截断")
    return {"exists": True, "rows": rows, "errors": errors, "partial_tail": partial, "hash_ok": not errors}


# ---------------------------------------------------------------------------- 态势
def regime_day(paths: Paths, d: str) -> dict | None:
    """态势标签文件 regime_<D>.parquet 的最后一行。影子版（regime_v4_*）文件名不同，不会被这里读到。"""
    fs = sorted((paths.data_root / "v2/regime").glob(f"*/regime_{d}.parquet"))
    if not fs:
        return None
    import pandas as pd
    p = fs[-1]
    lab = pd.read_parquet(p, columns=["state", "raw_state", "warmup"])
    if lab.empty or str(pd.Timestamp(lab.index[-1]).date()) != d:
        return None
    state = str(lab["state"].iloc[-1])
    same = (lab["state"].astype(str) == state).to_numpy()[::-1]
    days = int(same.argmin()) if not same.all() else int(len(same))
    man = read_json(p.with_name(f"regime_{d}.manifest.json")) or {}
    return {"state": state, "raw_state": str(lab["raw_state"].iloc[-1]), "warmup": bool(lab["warmup"].iloc[-1]), "days_in_state": days,
            "rule_version": man.get("rule_version") or p.parent.name, "arrived_at": mtime_iso(p)}
