"""关掉内存转储（quantmind.common.nodump；docs/work/nodump_core_dumps.md）.

pytest 进程自己不变成不可转储：真的 prctl 都在子进程里做；进程内的测试把 _prctl 换成替身。
不在测试里让进程真的崩溃：那会往 Windows 的 %TEMP%\\wsl-crashes 写文件。没有任何账户数据，子进程只跑到入口的参数解析。
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from quantmind.common import nodump

REPO = Path(__file__).resolve().parents[1]
# 加了 harden 的入口。claude_brain 只在 Line A 的分支上有；同一份测试也在 v2/integration 上跑
ENTRIES = tuple(m for m in ("api_server", "formal", "ledger", "brain", "claude_brain") if (REPO / "quantmind/line_a" / f"{m}.py").exists())
GET = "ctypes.CDLL(None).prctl(3, 0, 0, 0, 0)"
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prctl 只在 Linux 上有")


def run_py(code: str, tmp_path: Path, extra_env: dict | None = None, args: tuple = ()) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHONPATH": str(REPO), "PYTHONDONTWRITEBYTECODE": "1"} | (extra_env or {})
    return subprocess.run([sys.executable, "-c", code, *args], env=env, capture_output=True, text=True, cwd=tmp_path, timeout=50)


def result(r: subprocess.CompletedProcess) -> list[str]:
    lines = [x for x in r.stdout.splitlines() if x.startswith("RESULT")]
    assert len(lines) == 1, (r.stdout[-500:], r.stderr[-800:])
    return lines[0].split()[1:]


def entry_probe(mod: str) -> str:
    """子进程里跑真的 main()：api_server 把 uvicorn.run 换成替身，其余用 --help（argparse 在 harden 之后才解析）。"""
    head = f"import ctypes, os, sys\nfrom quantmind.line_a import {mod} as m\nbefore = {GET}\n"
    tail = f"print('RESULT', before, {GET}, os.stat('/proc/self/status').st_uid, flush=True)\n"
    if mod == "api_server":
        return (head + "import uvicorn\ncalls = []\nuvicorn.run = lambda app, **kw: calls.append(kw)\nsys.argv = ['api_server', '--port', '18780']\nm.main()\n"
                "assert calls == [{'host': '127.0.0.1', 'port': 18780, 'log_level': 'info'}], calls\n" + tail)
    return head + f"sys.argv = ['{mod}', '--help']\ntry:\n    m.main()\nexcept SystemExit as e:\n    assert e.code == 0, e.code\n" + tail


# ---------------------------------------------------------------------------- 真的 prctl（子进程）
def test_disable_turns_core_dumps_off_in_a_subprocess(tmp_path):
    code = ("import ctypes, os\nfrom quantmind.common import nodump\n"
            f"a = ({GET}, os.stat('/proc/self/status').st_uid, nodump.is_off())\n"
            "ok = nodump.disable()\n"
            f"print('RESULT', *a, ok, {GET}, os.stat('/proc/self/status').st_uid, nodump.is_off(), nodump.harden('probe'))\n")
    r = run_py(code, tmp_path)
    assert result(r) == ["1", str(os.getuid()), "False", "True", "0", "0", "True", "True"] and r.stderr == ""
    assert (nodump.PR_GET_DUMPABLE, nodump.PR_SET_DUMPABLE) == (3, 4)


@pytest.mark.parametrize("mod", ENTRIES)
def test_entry_point_is_not_dumpable_after_main(mod, tmp_path):
    r = run_py(entry_probe(mod), tmp_path)
    assert result(r) == ["1", "0", "0"], (mod, r.stderr[-500:])           # 进 main() 之前可转储，之后不可转储，/proc/self 的属主是 root
    assert "没能关掉内存转储" not in r.stderr and "QM_NODUMP" not in r.stderr


@pytest.mark.parametrize("mod", ENTRIES)
def test_importing_an_entry_module_does_not_call_prctl(mod, tmp_path):
    r = run_py(f"import ctypes\nfrom quantmind.line_a import {mod}\nprint('RESULT', {GET})\n", tmp_path)
    assert result(r) == ["1"], (mod, r.stderr[-500:])


def test_harden_is_the_first_statement_of_each_main():
    """harden 在解析参数、读任何文件之前：main() 的第一条语句就是它。"""
    import ast
    for mod in ENTRIES:
        tree = ast.parse((REPO / "quantmind/line_a" / f"{mod}.py").read_text(encoding="utf-8"))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        first = main.body[0]
        assert isinstance(first, ast.Expr) and ast.unparse(first.value) == f"nodump.harden('{mod}')", (mod, ast.unparse(first))


def test_switch_off_by_env_keeps_the_process_dumpable(tmp_path):
    r = run_py(entry_probe("api_server"), tmp_path, {"QM_NODUMP": "0"})
    assert result(r) == ["1", "1", str(os.getuid())] and r.stderr.count("QM_NODUMP=0") == 1
    for v in ("1", "", "off", "false"):                                   # 只有恰好是 0 才不关
        assert result(run_py(entry_probe("ledger"), tmp_path, {"QM_NODUMP": v})) == ["1", "0", "0"], v


def test_fork_keeps_it_off_and_exec_turns_it_back_on(tmp_path):
    """exec 出来的子进程恢复成可转储：不能把持仓交给它（文档第 6 节）。fork 出来的子进程仍然不可转储。"""
    code = ("import ctypes, os, subprocess, sys\nfrom quantmind.common import nodump\nassert nodump.harden('probe')\n"
            "r, w = os.pipe()\npid = os.fork()\n"
            f"if pid == 0:\n    os.write(w, str({GET}).encode())\n    os._exit(0)\n"
            "os.waitpid(pid, 0)\nforked = os.read(r, 8).decode()\n"
            f"execd = subprocess.run([sys.executable, '-c', 'import ctypes; print({GET})'], capture_output=True, text=True).stdout.strip()\n"
            f"print('RESULT', {GET}, forked, execd)\n")
    assert result(run_py(code, tmp_path)) == ["0", "0", "1"]


def test_entry_keeps_running_when_prctl_fails(tmp_path):
    """prctl 失败：恰好一条警告，入口照常往下走（api_server 走到 uvicorn.run）。"""
    for fail in ("lambda option, arg=0: -1", "lambda option, arg=0: (_ for _ in ()).throw(OSError(1, 'x'))",
                 "lambda option, arg=0: (_ for _ in ()).throw(AttributeError('prctl'))", "lambda option, arg=0: 0 if option == 4 else 1"):
        code = ("import ctypes, sys\nfrom quantmind.common import nodump\n"
                f"nodump._prctl = {fail}\n"
                "from quantmind.line_a import api_server as m\nimport uvicorn\ncalls = []\nuvicorn.run = lambda app, **kw: calls.append(kw)\n"
                "sys.argv = ['api_server']\nm.main()\n"
                f"print('RESULT', len(calls), calls[0]['port'], {GET})\n")
        r = run_py(code, tmp_path)
        assert result(r) == ["1", "8780", "1"], (fail, r.stderr[-500:])
        assert r.stderr.count("api_server: 没能关掉内存转储") == 1 and "Traceback" not in r.stderr, (fail, r.stderr[-500:])


# ---------------------------------------------------------------------------- 进程内：替身 _prctl，pytest 进程不变
class FakePrctl:
    def __init__(self, set_rc=0, get_rc=0, exc=None):
        self.set_rc, self.get_rc, self.exc, self.calls = set_rc, get_rc, exc, []

    def __call__(self, option, arg=0):
        self.calls.append((option, arg))
        if self.exc is not None:
            raise self.exc
        return self.set_rc if option == nodump.PR_SET_DUMPABLE else self.get_rc


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.delenv("QM_NODUMP", raising=False)                        # conftest 给测试进程设了 QM_NODUMP=0；这里测真的分支

    def install(**kw):
        f = FakePrctl(**kw)
        monkeypatch.setattr(nodump, "_prctl", f)
        return f
    return install


def test_harden_success_sets_then_reads_back(fake, caplog):
    f = fake()
    with caplog.at_level(logging.WARNING, logger="quantmind.nodump"):
        assert nodump.harden("x") is True
    assert f.calls == [(4, 0), (3, 0)] and caplog.records == []          # 先设成 0，再回读核对；成功时不出声


@pytest.mark.parametrize("kw", [{"set_rc": -1}, {"get_rc": 1}, {"get_rc": 2}, {"get_rc": -1}, {"exc": OSError(1, "EPERM")},
                                {"exc": AttributeError("prctl")}, {"exc": TypeError("no libc")}, {"exc": RuntimeError("意外")}])
def test_harden_failure_warns_once_and_never_raises(kw, fake, caplog):
    f = fake(**kw)
    with caplog.at_level(logging.WARNING, logger="quantmind.nodump"):
        assert nodump.harden("api_server") is False
    assert f.calls and f.calls[0] == (4, 0)
    assert [(r.levelname, r.name) for r in caplog.records] == [("WARNING", "quantmind.nodump")]      # 恰好一条，意外的异常也一样
    assert "api_server" in caplog.records[0].getMessage() and "没能关掉内存转储" in caplog.records[0].getMessage()


def test_harden_never_raises_even_when_logging_fails(fake, monkeypatch):
    fake(set_rc=-1)

    def boom(*a, **kw):
        raise RuntimeError("日志坏了")
    monkeypatch.setattr(nodump.log, "warning", boom)
    assert nodump.harden("api_server") is False


def test_disable_and_is_off_report_failure(fake):
    fake()
    assert nodump.disable() is True and nodump.is_off() is True
    fake(set_rc=-1)
    assert nodump.disable() is False
    fake(get_rc=1)
    assert nodump.disable() is False and nodump.is_off() is False        # 设置返回 0 但回读不是 0：不算关掉
    fake(exc=OSError(38, "ENOSYS"))
    assert nodump.disable() is False and nodump.is_off() is False


def test_env_switch_skips_prctl(fake, monkeypatch, caplog):
    f = fake()
    monkeypatch.setenv("QM_NODUMP", "0")
    with caplog.at_level(logging.WARNING, logger="quantmind.nodump"):
        assert nodump.harden("ledger") is False
    assert f.calls == [] and len(caplog.records) == 1 and "QM_NODUMP=0" in caplog.records[0].getMessage()


def test_pytest_process_itself_stays_dumpable():
    import ctypes
    assert ctypes.CDLL(None).prctl(3, 0, 0, 0, 0) == 1 and os.environ.get("QM_NODUMP") == "0"      # conftest 的夹具：进程内调用 main() 不会改 pytest 进程
    assert nodump.attempted() is None                                    # 前面的测试调用过 harden，记录没有带到这里


def test_harden_in_one_test_does_not_leak_into_the_next_a():
    assert nodump.attempted() is None and nodump.harden("leak-probe") is False and nodump.attempted() is False      # QM_NODUMP=0：记成“调用过、没关掉”


def test_harden_in_one_test_does_not_leak_into_the_next_b():
    assert nodump.attempted() is None


# ---------------------------------------------------------------------------- 模块本身
def test_module_is_stdlib_only_and_silent():
    src = (REPO / "quantmind/common/nodump.py").read_text(encoding="utf-8")
    imports = [x.strip() for x in src.splitlines() if x.startswith(("import ", "from "))]
    assert imports == ["from __future__ import annotations", "import ctypes", "import logging", "import os"]
    assert "print(" not in src and (REPO / "quantmind/common/__init__.py").read_text(encoding="utf-8").count("import") == 0


# ---------------------------------------------------------------------------- 第二轮：/api/health、attempted()、旧脚本只监听本机
HEALTH = ("import ctypes, json, sys\nfrom quantmind.common import nodump\nfrom quantmind.line_a import api_server as m\nimport uvicorn\n"
          "m._date = lambda *a, **k: '2026-01-02'\nbefore = nodump.attempted()\n"
          "uvicorn.run = lambda app, **kw: print('RESULT', json.dumps(m.health(), sort_keys=True).replace(' ', ''), before, nodump.attempted(), flush=True)\n"
          "sys.argv = ['api_server']\nm.main()\n")


def test_health_reports_the_core_dump_state(tmp_path, monkeypatch):
    r = run_py(HEALTH, tmp_path)
    assert result(r) == ['{"core_dumps":"off","data_root":"/home/lenovo/projects/quantmind","latest_run":"2026-01-02","ok":true}', "None", "True"], r.stderr[-400:]
    r = run_py(HEALTH, tmp_path, {"QM_NODUMP": "0"})                      # 误设了开关：监控从 health 看得到
    assert result(r)[0].startswith('{"core_dumps":"on",') and result(r)[1:] == ["None", "False"]
    r = run_py(HEALTH.replace("before = nodump.attempted()", "nodump._prctl = lambda option, arg=0: 1\nbefore = nodump.attempted()"), tmp_path)
    assert result(r)[0].startswith('{"core_dumps":"on",') and result(r)[1:] == ["None", "False"]       # prctl 关不掉：on
    # 进程经 main 关掉之后又被改回可转储：health 是现查的，报 on
    r = run_py(HEALTH.replace("m.health()", "(ctypes.CDLL(None).prctl(4, 1, 0, 0, 0), m.health())[1]"), tmp_path)
    assert result(r)[0].startswith('{"core_dumps":"on",') and result(r)[1:] == ["None", "True"]
    # 测试进程里直接用 app（没有经过 main）：可转储，照实报 on
    from quantmind.line_a import api_server as m

    monkeypatch.setattr(m, "_date", lambda *a, **k: "2026-01-02")
    assert m.health() == {"ok": True, "data_root": str(m.ROOT), "latest_run": "2026-01-02", "core_dumps": "on"}


def test_attempted_remembers_the_last_harden(fake, monkeypatch):
    monkeypatch.setattr(nodump, "_attempted", None)
    assert nodump.attempted() is None
    fake()
    assert nodump.disable() is True and nodump.attempted() is None       # 只有 harden 算“入口调用过”
    assert nodump.harden("x") is True and nodump.attempted() is True
    fake(set_rc=-1)
    assert nodump.harden("x") is False and nodump.attempted() is False
    fake()
    assert nodump.harden("x") is True and nodump.attempted() is True
    monkeypatch.setenv("QM_NODUMP", "0")
    assert nodump.harden("x") is False and nodump.attempted() is False
    monkeypatch.delenv("QM_NODUMP")
    fake(exc=RuntimeError("意外"))
    monkeypatch.setattr(nodump, "_attempted", None)
    assert nodump.harden("x") is False and nodump.attempted() is False


LEGACY = (("start_all.sh", 2), ("start_api.sh", 1), ("启动QuantMind.bat", 2), ("启动QuantMind.ps1", 4))


@pytest.mark.parametrize("name,n", LEGACY)
def test_legacy_start_scripts_bind_to_loopback_only(name, n):
    p = REPO / name
    if not p.exists():
        pytest.skip("这个分支上没有这个脚本")
    text = p.read_bytes().decode("utf-8")
    assert "0.0.0.0" not in text
    binds = [ln for ln in text.splitlines() if "--host" in ln or "--server.address" in ln]
    assert len(binds) == {"start_all.sh": 2, "start_api.sh": 1, "启动QuantMind.bat": 2, "启动QuantMind.ps1": 4}[name] == n
    for ln in binds:
        assert ln.count("--host 127.0.0.1") + ln.count("--server.address 127.0.0.1") == 1, ln


def test_api_server_itself_binds_to_loopback():
    src = (REPO / "quantmind/line_a/api_server.py").read_text(encoding="utf-8")
    assert 'uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="info")' in src and "0.0.0.0" not in src
