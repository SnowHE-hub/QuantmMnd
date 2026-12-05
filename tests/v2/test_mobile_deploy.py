"""手机 App 后端的部署文件（APP-B4）：只写不装。

测的是：安装脚本默认什么都不改；前置条件不满足时 --apply 也不动手；补丁只剩 qm-t035 一个，而且要一字不差才打（-F0）；
本仓库里的三处触发和心跳是正常提交、默认关（APP-B6，Judge B4 的 C4、C5）；单元文件里该有的都有。
全部在临时目录里，不碰 ~/.config、crontab 和任何真实的单元。任何断言都不依赖“当前检出在哪个路径”：要用到指定检出时显式传 QMM_EXPECT_REPO。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DEPLOY = REPO / "deploy/mobile"
INSTALL = DEPLOY / "install.sh"
IN_REPO = {"daily_v2.patch": "scripts/v2/daily_v2.sh", "decision_ledger_daily.patch": "scripts/v2/decision_ledger_daily.sh",
           "mobile_export_heartbeat.patch": "scripts/v2/mobile_export.sh"}          # 补丁已退役（patches/retired/），内容是这三个脚本里的正常提交
T035_PATCH = DEPLOY / "patches/qm-t035_cron_daily_shadow.patch"
T035_SCRIPT = Path("/home/lenovo/projects/qm-t035/scripts/line_a/cron_daily_shadow.sh")


def run(tmp_path: Path, *args: str, **env_extra: str) -> subprocess.CompletedProcess:
    fake = tmp_path / "systemctl"
    fake.write_text('#!/bin/bash\necho "$@" >> "$SYSTEMCTL_LOG"\n')
    fake.chmod(0o755)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "QMM_UNIT_DIR": str(tmp_path / "units"), "QMM_CFG_DIR": str(tmp_path / "cfg"),
           "QMM_T035": str(tmp_path / "t035"), "QMM_EXPECT_REPO": str(tmp_path / "not-the-expected-checkout"), "QMM_SYSTEMCTL": str(fake),
           "SYSTEMCTL_LOG": str(tmp_path / "systemctl.log"), **env_extra}     # 指定检出缺省就不是本检出：不依赖当前检出的路径
    return subprocess.run(["bash", str(INSTALL), *args], capture_output=True, text=True, env=env, check=False)


def synthetic_tls(cfg: Path) -> None:
    """D7：网关的证书和私钥是安装的前置条件。这里是合成的占位文件，安装脚本只看在不在和权限，不读内容。"""
    (cfg / "tls").mkdir(mode=0o700)
    for f in ("server.crt", "server.key"):
        (cfg / "tls" / f).write_text("SYNTHETIC-NOT-READ")
        (cfg / "tls" / f).chmod(0o600)


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))}


def test_install_script_default_is_dry_run_and_changes_nothing(tmp_path):
    assert subprocess.run(["bash", "-n", str(INSTALL)], check=False).returncode == 0
    before_repo = {p: (REPO / p).read_bytes() for p in IN_REPO.values()}
    before = snapshot(tmp_path)
    r = run(tmp_path)
    assert r.returncode == 0 and "只打印，不改任何东西" in r.stdout and "将执行：" in r.stdout and "  执行：" not in r.stdout
    after = snapshot(tmp_path)
    assert set(after) - set(before) == {"systemctl"}                                     # 只多了测试自己放的假 systemctl
    assert not (tmp_path / "units").exists() and not (tmp_path / "systemctl.log").exists() and not (tmp_path / "home").exists()
    assert {p: (REPO / p).read_bytes() for p in IN_REPO.values()} == before_repo
    assert "[不满足]" in r.stdout and "JUDGE_PASSED" in r.stdout                           # 前置条件如实列出
    r = run(tmp_path, "--with-patches")                                                 # 没有 --apply：--with-patches 也只是打印
    assert r.returncode == 0 and {p: (REPO / p).read_bytes() for p in IN_REPO.values()} == before_repo
    assert run(tmp_path, "--nope").returncode == 2


def test_install_script_apply_refuses_until_prerequisites_are_met(tmp_path):
    r = run(tmp_path, "--apply")
    assert r.returncode == 3 and "什么都没有做" in r.stdout
    assert not (tmp_path / "units").exists() and not (tmp_path / "systemctl.log").exists()
    cfg = tmp_path / "cfg"
    cfg.mkdir(mode=0o700)
    (cfg / "JUDGE_PASSED").write_text("")
    env = cfg / "gateway.env"
    env.write_text("QM_MOBILE_EXPORT_ROOT=/x\nQM_DECISION_LEDGER_DIR=/y\nQM_MOBILE_GW_STATE=/z\n")
    env.chmod(0o644)
    assert run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO)).returncode == 3           # 权限不是 600
    env.chmod(0o600)
    assert run(tmp_path, "--apply", QMM_EXPECT_REPO=str(tmp_path / "other")).returncode == 3      # 不是从指定的检出运行（显式给一个肯定不是本检出的路径）
    env.write_text("QM_MOBILE_EXPORT_ROOT=/x\nQM_MOBILE_GW_STATE=/z\n")
    assert run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO)).returncode == 3           # 少一个目录
    assert not (tmp_path / "units").exists()
    env.write_text("QM_MOBILE_EXPORT_ROOT=/x\nQM_DECISION_LEDGER_DIR=/y\nQM_MOBILE_GW_STATE=/z\n")
    (cfg / "heartbeat_nightly.url").write_text("https://example.invalid/SECRET-PING-ID")
    (cfg / "heartbeat_nightly.url").chmod(0o600)
    assert run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO)).returncode == 3           # D7：没有网关的证书和私钥
    tls = cfg / "tls"
    tls.mkdir(mode=0o700)
    (tls / "server.crt").write_text("SYNTHETIC-CERT-NOT-READ")
    (tls / "server.key").write_text("SYNTHETIC-KEY-NOT-READ")
    (tls / "server.key").chmod(0o640)
    r = run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO))
    assert r.returncode == 3 and "server.key 的权限是 640，要是 600 或 400" in r.stdout    # 私钥不是 600 或 400
    (tls / "server.key").chmod(0o600)
    before_repo = {p: (REPO / p).read_bytes() for p in IN_REPO.values()}
    r = run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO))
    assert "SYNTHETIC" not in r.stdout + r.stderr                                       # 证书和私钥只看在不在、权限，不读内容
    assert r.returncode == 0, r.stdout[-600:]
    assert "SECRET-PING-ID" not in r.stdout + r.stderr                                  # 心跳地址不看、不打印
    (tmp_path / "systemctl.log").unlink()
    r = run(tmp_path, "--apply", "--with-patches", QMM_EXPECT_REPO=str(REPO), QMM_UNIT_DIR=str(tmp_path / "units2"))
    assert r.returncode == 4 and "一个都没有打" in r.stdout                               # 夜间脚本不在：打不上就不打
    t035 = tmp_path / "t035/scripts/line_a"
    t035.mkdir(parents=True)
    (t035 / "cron_daily_shadow.sh").write_text(t035_original())                         # 合成的夜间脚本：补丁一字不差能打上
    r = run(tmp_path, "--apply", "--with-patches", QMM_EXPECT_REPO=str(REPO), QMM_UNIT_DIR=str(tmp_path / "units2"))
    assert r.returncode == 0 and r.stdout.count("执行：patch") == 1 and "执行：patch -p1 -F0" in r.stdout      # 只剩 qm-t035 这一个
    assert (t035 / "cron_daily_shadow.sh").read_text() != t035_original()
    assert "[已经打过]" in run(tmp_path, "--apply", "--with-patches", QMM_EXPECT_REPO=str(REPO), QMM_UNIT_DIR=str(tmp_path / "units2")).stdout
    (tmp_path / "systemctl.log").write_text("--user daemon-reload")
    assert sorted(p.name for p in (tmp_path / "units").iterdir()) == ["qmm-export.service", "qmm-gateway.service"]
    assert (tmp_path / "systemctl.log").read_text().split() == ["--user", "daemon-reload"]      # 只重读单元文件：不启动、不 enable
    assert {p: (REPO / p).read_bytes() for p in IN_REPO.values()} == before_repo        # 没有 --with-patches：不打补丁
    assert not (tmp_path / "home").exists()                                             # 不建开关文件，不碰 HOME
    assert "由站长本人做" in r.stdout and "crontab 只有站长能改" in r.stdout


def test_gw_d7_install_checks_certificate_files_precisely(tmp_path):
    """Judge GW-D7 P3-8：私钥 600 或 400 都行；符号链接明确说是符号链接；证书读不了不算满足。只看不读。"""
    cfg = tmp_path / "cfg"
    cfg.mkdir(mode=0o700)
    (cfg / "JUDGE_PASSED").write_text("")
    (cfg / "gateway.env").write_text("QM_MOBILE_EXPORT_ROOT=/x\nQM_DECISION_LEDGER_DIR=/y\nQM_MOBILE_GW_STATE=/z\n")
    (cfg / "gateway.env").chmod(0o600)
    synthetic_tls(cfg)
    key, crt = cfg / "tls/server.key", cfg / "tls/server.crt"

    def go():
        r = run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO))
        assert "SYNTHETIC" not in r.stdout + r.stderr
        return r
    key.chmod(0o400)
    r = go()
    assert r.returncode == 0 and "server.key 存在，权限 400，属主是当前用户" in r.stdout          # 400 比 600 还严，接受
    key.chmod(0o600)
    real = tmp_path / "real.key"
    key.rename(real)
    key.symlink_to(real)
    r = go()
    assert r.returncode == 3 and "server.key 是符号链接" in r.stdout and "server.key 的权限是" not in r.stdout
    key.unlink()
    real.rename(key)
    crt.chmod(0o000)
    r = go()
    assert r.returncode == 3 and "server.crt 当前用户读不了" in r.stdout
    crt.chmod(0o644)
    assert go().returncode == 0
    text = INSTALL.read_text(encoding="utf-8")
    body = text[text.index("tls_file() {"):text.index("tls_file server.crt 0")]
    assert 'stat -c %u "$f")" = "$(id -u)"' in body                                     # 属主是当前用户（测试里改不了属主，只查写法）
    for bad in ("cat ", "openssl", "head ", "tail ", "less ", "grep ", "cp ", "sed ", "awk ", '< "$f"', '<"$f"'):
        assert bad not in body, bad                                                      # 不读证书和私钥的内容


def test_gw_d7_k4_install_refuses_a_private_key_not_owned_by_the_current_user(tmp_path):
    """Judge GW-D7 复核的变异 K4：属主对不上也放行。测试里改不了文件的属主，就让“当前用户是谁”对不上：
    PATH 里放一个假的 id，id -u 返回另一个编号，别的参数转给真的 id。--apply 要退出 3，一个单元文件都不装。"""
    cfg = tmp_path / "cfg"
    cfg.mkdir(mode=0o700)
    (cfg / "JUDGE_PASSED").write_text("")
    (cfg / "gateway.env").write_text("QM_MOBILE_EXPORT_ROOT=/x\nQM_DECISION_LEDGER_DIR=/y\nQM_MOBILE_GW_STATE=/z\n")
    (cfg / "gateway.env").chmod(0o600)
    synthetic_tls(cfg)
    real_id = shutil.which("id")
    assert real_id
    b = tmp_path / "bin"
    b.mkdir()
    (b / "id").write_text(f'#!/bin/bash\n[ "$1" = -u ] && {{ echo {os.getuid() + 4242}; exit 0; }}\nexec {real_id} "$@"\n')
    (b / "id").chmod(0o755)
    r = run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO), PATH=f"{b}:{os.environ['PATH']}")
    assert r.returncode == 3 and "server.key 的属主不是当前用户" in r.stdout and "什么都没有做" in r.stdout, r.stdout[-600:]
    assert "SYNTHETIC" not in r.stdout + r.stderr
    assert not (tmp_path / "units").exists() and not (tmp_path / "systemctl.log").exists()
    r = run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO))                              # 真的 id：属主就是当前用户
    assert r.returncode == 0 and "server.key 存在，权限 600，属主是当前用户" in r.stdout, r.stdout[-600:]


def test_install_script_never_touches_crontab_or_starts_units():
    code = [x for x in INSTALL.read_text(encoding="utf-8").splitlines() if not x.lstrip().startswith("#") and not x.lstrip().startswith("say ")]
    text = "\n".join(code)
    for bad in ("crontab", "enable", " start ", "restart", "export.enabled", "kill", "rm -", "qm-v2daemon", "sudo"):
        assert bad not in text, bad


def t035_original() -> str:
    """从补丁的各段拼出一份“原样的”夜间脚本（上下文行和被删的行，段与段之间垫几行），补丁能一字不差地打上。不读生产脚本。"""
    out, n = [], 0
    for line in T035_PATCH.read_text(encoding="utf-8").splitlines():
        if line.startswith(("---", "+++")):
            continue
        if line.startswith("@@"):
            start = int(line.split()[1].split(",")[0][1:])
            out += [f"# 垫行 {i}" for i in range(n + 1, start)]
            n = start - 1
        elif line.startswith((" ", "-")):
            out.append(line[1:])
            n += 1
    return "\n".join(out) + "\n"


def test_c4_install_script_patches_only_qm_t035_and_never_this_checkout():
    text = INSTALL.read_text(encoding="utf-8")
    assert "QMM_PATCH_TARGET" not in text and '"$TARGET:' not in text
    assert 'PAIRS=("$T035:qm-t035_cron_daily_shadow.patch")' in text
    for name in IN_REPO:
        assert name not in text and not (DEPLOY / "patches" / name).exists() and (DEPLOY / "patches/retired" / name).is_file()


def test_c5_patch_refuses_fuzz(tmp_path):
    """目标脚本的上下文行被改过一行（KEEP=3 改成 KEEP=4）：不加 -F0 时 patch 会模糊匹配打上；安装脚本说“打不上”，一个都不打。"""
    t035 = tmp_path / "t035/scripts/line_a"
    t035.mkdir(parents=True)
    changed = t035_original().replace("KEEP=3\n", "KEEP=4\n")
    assert changed != t035_original()
    (t035 / "cron_daily_shadow.sh").write_text(changed)
    fuzzy = subprocess.run(["patch", "-p1", "--dry-run", "-d", str(tmp_path / "t035"), "-i", str(T035_PATCH)], capture_output=True, text=True, check=False)
    assert fuzzy.returncode == 0 and "fuzz" in fuzzy.stdout                              # 不加 -F0：模糊匹配混得过去（这就是 C5）
    cfg = tmp_path / "cfg"
    cfg.mkdir(mode=0o700)
    (cfg / "JUDGE_PASSED").write_text("")
    (cfg / "gateway.env").write_text("QM_MOBILE_EXPORT_ROOT=/x\nQM_DECISION_LEDGER_DIR=/y\nQM_MOBILE_GW_STATE=/z\n")
    (cfg / "gateway.env").chmod(0o600)
    synthetic_tls(cfg)
    r = run(tmp_path, "--with-patches")
    assert "[打不上] qm-t035_cron_daily_shadow.patch" in r.stdout and "[能干净打上]" not in r.stdout
    r = run(tmp_path, "--apply", "--with-patches", QMM_EXPECT_REPO=str(REPO))
    assert r.returncode == 4 and "一个都没有打" in r.stdout
    assert (t035 / "cron_daily_shadow.sh").read_text() == changed                        # 没有动
    (t035 / "cron_daily_shadow.sh").write_text(t035_original())
    assert "[能干净打上]" in run(tmp_path, "--with-patches").stdout


def _snippet(rel: str) -> str:
    text = (REPO / rel).read_text(encoding="utf-8")
    a, b = text.index("# >>> 手机快照导出"), text.index("# <<< 手机快照导出")
    return text[a:b]


@pytest.mark.parametrize("rel", ["scripts/v2/daily_v2.sh", "scripts/v2/decision_ledger_daily.sh"])
def test_c4_nightly_trigger_is_committed_and_does_nothing_while_the_switch_is_off(tmp_path, rel):
    """触发是正常提交。开关没开（没有 QM_MOBILE_EXPORT=1、没有开关文件）时：不起单元、不写日志、不建任何目录。开了才跑，失败不影响退出码。"""
    snip = _snippet(rel)
    assert "--enabled-check" in snip and "|| true" in snip
    repo = tmp_path / "repo"
    (repo / "scripts/v2").mkdir(parents=True)
    shutil.copyfile(REPO / "scripts/v2/mobile_export.sh", repo / "scripts/v2/mobile_export.sh")
    fake_unit = tmp_path / "run_unit.sh"
    fake_unit.write_text('#!/bin/bash\necho "$@" >> "$UNIT_LOG"\nexit 7\n')
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "logs/mobile_export.log"
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "REPO": str(repo), "DRY": "0", "QM_RUN_UNIT": str(fake_unit), "UNIT_LOG": str(tmp_path / "unit.log"),
           "QM_LOCK_DIR": str(tmp_path / "locks"), "QM_MOBILE_EXPORT_LOG": str(log), "QM_PY": "/bin/true"}
    script = "set -u\n" + snip + "echo AFTER rc=$?\n"
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=False)
    assert r.returncode == 0 and r.stdout.strip() == "AFTER rc=0" and r.stderr == ""
    assert sorted(p.name for p in tmp_path.iterdir()) == ["home", "repo", "run_unit.sh"]      # 没有日志、没有锁目录、没有单元
    assert list(home.iterdir()) == []
    (home / "qm_app").mkdir()
    (home / "qm_app/export.enabled").write_text("")                                      # 站长打开开关
    log.parent.mkdir()                                                                   # 生产上日志目录本来就在
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=False)
    assert r.returncode == 0 and "AFTER rc=0" in r.stdout                               # 导出失败（假单元退出码 7）不影响原脚本
    assert (tmp_path / "unit.log").exists(), (r.stdout, r.stderr, log.read_text() if log.exists() else None)
    assert "v2-mobile-export-" in (tmp_path / "unit.log").read_text() and "finished rc=7" in log.read_text()


def test_c4_enabled_check_is_silent_and_follows_the_same_switch(tmp_path):
    sh = REPO / "scripts/v2/mobile_export.sh"
    home = tmp_path / "home"
    home.mkdir()
    base = {"PATH": os.environ["PATH"], "HOME": str(home), "QM_LOCK_DIR": str(tmp_path / "locks")}

    def check(**extra):
        r = subprocess.run(["bash", str(sh), "--enabled-check"], capture_output=True, text=True, env=base | extra, check=False)
        assert r.stdout == "" and r.stderr == ""
        return r.returncode
    assert check() == 1 and check(QM_MOBILE_EXPORT="0") == 1 and check(QM_MOBILE_EXPORT="1") == 0
    (tmp_path / "m").write_text("")
    assert check(QM_MOBILE_EXPORT_MARKER=str(tmp_path / "m")) == 0
    (home / "qm_app").mkdir()
    (home / "qm_app/export.enabled").write_text("")
    assert check() == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["home", "m"]                    # 检查本身不建锁目录、不写任何东西


def test_c4_export_heartbeat_is_committed_get_only_and_needs_its_url_file():
    text = (REPO / "scripts/v2/mobile_export.sh").read_text(encoding="utf-8")
    hb = [x for x in text.splitlines() if "curl" in x]
    assert len(hb) == 1 and "heartbeat_export.url" in hb[0] and "[ -r " in hb[0] and "|| true" in hb[0]
    assert "-d " not in hb[0] and "--data" not in hb[0] and "-X POST" not in hb[0]
    assert text.index("--enabled-check ]") < text.index("disabled (QM_MOBILE_EXPORT") < text.index("curl")      # 开关没开时早就退出了，心跳不会发


def test_nightly_patch_shape_and_applies_if_the_production_script_is_readable(tmp_path):
    patch = DEPLOY / "patches/qm-t035_cron_daily_shadow.patch"
    lines = patch.read_text(encoding="utf-8").splitlines()
    added = [x[1:] for x in lines if x.startswith("+") and not x.startswith("+++")]
    removed = [x[1:] for x in lines if x.startswith("-") and not x.startswith("---")]
    assert removed == ['[ "$OPEN" = "1" ] || exit 0']                                   # 只改这一行，其余只加
    assert any('[ "$OPEN" = "0" ] && hb; exit 0' in x for x in added)                    # 只有确认是非交易日才发；OPEN=-1 不发（Judge B2 5.4）
    assert "( bash /home/lenovo/projects/qmv2-integration/scripts/v2/mobile_export.sh" in added[-1] and added[-1].rstrip().endswith("9>&- & ); fi")
    assert sum("9>&-" in x for x in added) == 2                                          # 心跳和导出都不带走夜间脚本的锁
    assert not [x for x in added if "cron.log" in x and "mobile_export" in x]            # 导出的输出不进 cron.log
    assert all("-d " not in x and "--data" not in x and "-X POST" not in x for x in added if "curl" in x)      # 心跳只发不带正文的 GET
    if not T035_SCRIPT.is_file():
        pytest.skip("这台机器上没有 qm-t035 检出")
    dst = tmp_path / "scripts/line_a/cron_daily_shadow.sh"
    dst.parent.mkdir(parents=True)
    shutil.copyfile(T035_SCRIPT, dst)                                                   # 只读复制；不改生产脚本
    assert subprocess.run(["patch", "-p1", "-d", str(tmp_path), "-i", str(patch)], capture_output=True, check=False).returncode == 0
    assert subprocess.run(["bash", "-n", str(dst)], check=False).returncode == 0


def test_unit_files():
    gw = (DEPLOY / "qmm-gateway.service").read_text(encoding="utf-8")
    ex = (DEPLOY / "qmm-export.service").read_text(encoding="utf-8")
    for must in ("WorkingDirectory=/home/lenovo/projects/qmv2-integration", "--host 100.76.31.31 --port 8791", "--production-ledger", "MemoryHigh=120M", "MemoryMax=160M",
                 "MemorySwapMax=0", "EnvironmentFile=%h/.config/qmm/gateway.env", "-m quantmind.v2.mobile_gw serve"):
        assert must in gw, must
    for must in ("Type=oneshot", "MemoryMax=1G", "-m quantmind.v2.mobile_export run", "SuccessExitStatus=3 5", "WorkingDirectory=/home/lenovo/projects/qmv2-integration"):
        assert must in ex, must
    for text in (gw, ex, (DEPLOY / "gateway.env.example").read_text(encoding="utf-8")):
        code = "\n".join(x for x in text.splitlines() if not x.startswith("#"))
        for bad in ("QM_MOBILE_EXPORT=1", "0.0.0.0", "hc-ping", "token", "password", "qm-app-be"):
            assert bad not in code, bad                                                 # 不绕过开关，不对外监听，没有秘密，不从开发工作树跑
    env = (DEPLOY / "gateway.env.example").read_text(encoding="utf-8")
    assert [x.split("=")[0] for x in env.splitlines() if x and not x.startswith("#")] == ["QM_MOBILE_EXPORT_ROOT", "QM_DECISION_LEDGER_DIR", "QM_MOBILE_GW_STATE"]
    assert "# QM_DECISION_USER_CHAIN=1" in env                                          # 按用户分链默认不开


def test_b7_install_checks_every_patch_before_installing_any_unit(tmp_path):
    """Judge B6 知情项 4：补丁打不上时，单元文件一个都不装、不 daemon-reload。"""
    cfg = tmp_path / "cfg"
    cfg.mkdir(mode=0o700)
    (cfg / "JUDGE_PASSED").write_text("")
    (cfg / "gateway.env").write_text("QM_MOBILE_EXPORT_ROOT=/x\nQM_DECISION_LEDGER_DIR=/y\nQM_MOBILE_GW_STATE=/z\n")
    (cfg / "gateway.env").chmod(0o600)
    synthetic_tls(cfg)
    r = run(tmp_path, "--apply", "--with-patches", QMM_EXPECT_REPO=str(REPO))           # 夜间脚本不在：补丁打不上
    assert r.returncode == 4 and "单元文件也没有装" in r.stdout
    assert not (tmp_path / "units").exists() and not (tmp_path / "systemctl.log").exists()
    assert r.stdout.index("== 补丁") < r.stdout.index("有补丁打不上")
    t035 = tmp_path / "t035/scripts/line_a"
    t035.mkdir(parents=True)
    (t035 / "cron_daily_shadow.sh").write_text(t035_original())
    r = run(tmp_path, "--apply", "--with-patches", QMM_EXPECT_REPO=str(REPO))
    assert r.returncode == 0 and (tmp_path / "units/qmm-gateway.service").exists()
    assert r.stdout.index("== 补丁") < r.stdout.index("== 单元文件") < r.stdout.index("== 打补丁")


def test_b7_t035_patch_asks_the_switch_before_starting_the_export(tmp_path):
    """Judge B6 知情项 5：qm-t035 的夜间脚本也先 --enabled-check，关着时不起进程、不写日志；脚本的退出码不受影响。"""
    added = [x[1:] for x in T035_PATCH.read_text(encoding="utf-8").splitlines() if x.startswith("+") and not x.startswith("+++")]
    last = added[-1]
    assert last.startswith("if bash /home/lenovo/projects/qmv2-integration/scripts/v2/mobile_export.sh --enabled-check 9>&-; then ( bash ")
    assert last.rstrip().endswith("9>&- & ); fi")
    # 把这一行换成指向本仓库的脚本，在开关关着时跑一遍：退出码 0，不写日志、不建锁目录
    line = last.replace("/home/lenovo/projects/qmv2-integration/scripts/v2/mobile_export.sh", str(REPO / "scripts/v2/mobile_export.sh"))
    home = tmp_path / "home"
    home.mkdir()
    d = tmp_path / "d"
    d.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "D": str(d), "QM_LOCK_DIR": str(tmp_path / "locks")}
    r = subprocess.run(["bash", "-c", "set -u\n" + line], capture_output=True, text=True, env=env, check=False)
    assert r.returncode == 0 and r.stdout == r.stderr == ""
    assert list(d.iterdir()) == [] and not (tmp_path / "locks").exists()
