"""手机 App 后端的部署文件（APP-B4）：只写不装。

测的是：安装脚本默认什么都不改；前置条件不满足时 --apply 也不动手；补丁能干净地打在目标脚本的副本上；
单元文件里该有的都有。全部在临时目录里，不碰 ~/.config、crontab 和任何真实的单元。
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
           "mobile_export_heartbeat.patch": "scripts/v2/mobile_export.sh"}
T035_SCRIPT = Path("/home/lenovo/projects/qm-t035/scripts/line_a/cron_daily_shadow.sh")


def run(tmp_path: Path, *args: str, **env_extra: str) -> subprocess.CompletedProcess:
    fake = tmp_path / "systemctl"
    fake.write_text('#!/bin/bash\necho "$@" >> "$SYSTEMCTL_LOG"\n')
    fake.chmod(0o755)
    target = tmp_path / "target"                      # 仓库内三个脚本的副本：安装脚本的补丁只许打在这里，绝不打在真的检出上
    if not target.exists():
        for rel in IN_REPO.values():
            (target / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / rel, target / rel)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), "QMM_UNIT_DIR": str(tmp_path / "units"), "QMM_CFG_DIR": str(tmp_path / "cfg"),
           "QMM_T035": str(tmp_path / "t035"), "QMM_PATCH_TARGET": str(target), "QMM_SYSTEMCTL": str(fake), "SYSTEMCTL_LOG": str(tmp_path / "systemctl.log"),
           **env_extra}
    return subprocess.run(["bash", str(INSTALL), *args], capture_output=True, text=True, env=env, check=False)


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None) for p in sorted(root.rglob("*"))}


def test_install_script_default_is_dry_run_and_changes_nothing(tmp_path):
    assert subprocess.run(["bash", "-n", str(INSTALL)], check=False).returncode == 0
    before_repo = {p: (REPO / p).read_bytes() for p in IN_REPO.values()}
    before = snapshot(tmp_path)
    r = run(tmp_path)
    assert r.returncode == 0 and "只打印，不改任何东西" in r.stdout and "将执行：" in r.stdout and "  执行：" not in r.stdout
    after = snapshot(tmp_path)
    assert {k for k in set(after) - set(before) if not k.startswith("target")} == {"systemctl"}       # 只多了测试自己放的假 systemctl 和脚本副本
    assert all(after[f"target/{rel}"] == (REPO / rel).read_bytes() for rel in IN_REPO.values())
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
    assert run(tmp_path, "--apply").returncode == 3                                     # 不是从指定的检出运行
    env.write_text("QM_MOBILE_EXPORT_ROOT=/x\nQM_MOBILE_GW_STATE=/z\n")
    assert run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO)).returncode == 3           # 少一个目录
    assert not (tmp_path / "units").exists()
    env.write_text("QM_MOBILE_EXPORT_ROOT=/x\nQM_DECISION_LEDGER_DIR=/y\nQM_MOBILE_GW_STATE=/z\n")
    (cfg / "heartbeat_nightly.url").write_text("https://example.invalid/SECRET-PING-ID")
    (cfg / "heartbeat_nightly.url").chmod(0o600)
    before_repo = {p: (REPO / p).read_bytes() for p in IN_REPO.values()}
    r = run(tmp_path, "--apply", QMM_EXPECT_REPO=str(REPO))
    assert r.returncode == 0, r.stdout[-600:]
    assert "SECRET-PING-ID" not in r.stdout + r.stderr                                  # 心跳地址不看、不打印
    (tmp_path / "systemctl.log").unlink()
    r = run(tmp_path, "--apply", "--with-patches", QMM_EXPECT_REPO=str(REPO), QMM_UNIT_DIR=str(tmp_path / "units2"))
    assert r.returncode == 4 and "一个都没有打" in r.stdout                               # 夜间脚本不在：有一个打不上就一个都不打
    assert all((tmp_path / "target" / rel).read_bytes() == (REPO / rel).read_bytes() for rel in IN_REPO.values())
    t035 = tmp_path / "t035/scripts/line_a"
    if T035_SCRIPT.is_file():                                                           # 有夜间脚本的副本时：四个一起打上，仍然只打在副本上
        t035.mkdir(parents=True)
        shutil.copyfile(T035_SCRIPT, t035 / "cron_daily_shadow.sh")
        r = run(tmp_path, "--apply", "--with-patches", QMM_EXPECT_REPO=str(REPO), QMM_UNIT_DIR=str(tmp_path / "units2"))
        assert r.returncode == 0 and r.stdout.count("执行：patch") == 4
        assert all(b"mobile_export" in (tmp_path / "target" / rel).read_bytes() for rel in IN_REPO.values())
        assert (t035 / "cron_daily_shadow.sh").read_bytes() != T035_SCRIPT.read_bytes()
        assert "[已经打过]" in run(tmp_path, "--apply", "--with-patches", QMM_EXPECT_REPO=str(REPO), QMM_UNIT_DIR=str(tmp_path / "units2")).stdout
    (tmp_path / "systemctl.log").write_text("--user daemon-reload")
    assert sorted(p.name for p in (tmp_path / "units").iterdir()) == ["qmm-export.service", "qmm-gateway.service"]
    assert (tmp_path / "systemctl.log").read_text().split() == ["--user", "daemon-reload"]      # 只重读单元文件：不启动、不 enable
    assert {p: (REPO / p).read_bytes() for p in IN_REPO.values()} == before_repo        # 没有 --with-patches：不打补丁
    assert not (tmp_path / "home").exists()                                             # 不建开关文件，不碰 HOME
    assert "由站长本人做" in r.stdout and "crontab 只有站长能改" in r.stdout


def test_install_script_never_touches_crontab_or_starts_units():
    code = [x for x in INSTALL.read_text(encoding="utf-8").splitlines() if not x.lstrip().startswith("#") and not x.lstrip().startswith("say ")]
    text = "\n".join(code)
    for bad in ("crontab", "enable", " start ", "restart", "export.enabled", "kill", "rm -", "qm-v2daemon", "sudo"):
        assert bad not in text, bad


@pytest.mark.parametrize("name", sorted(IN_REPO))
def test_in_repo_patches_apply_cleanly_and_keep_the_scripts_valid(tmp_path, name):
    rel = IN_REPO[name]
    dst = tmp_path / rel
    dst.parent.mkdir(parents=True)
    shutil.copyfile(REPO / rel, dst)
    patch = DEPLOY / "patches" / name
    assert subprocess.run(["patch", "-p1", "--dry-run", "-d", str(tmp_path), "-i", str(patch)], capture_output=True, check=False).returncode == 0
    assert subprocess.run(["patch", "-p1", "-d", str(tmp_path), "-i", str(patch)], capture_output=True, check=False).returncode == 0
    assert subprocess.run(["bash", "-n", str(dst)], check=False).returncode == 0
    new = dst.read_text(encoding="utf-8")
    added = [x[1:] for x in patch.read_text(encoding="utf-8").splitlines() if x.startswith("+") and not x.startswith("+++")]
    assert all(x in new for x in added) and len(added) == 2
    assert "mobile_export" in new and "|| true" in "\n".join(added)                       # 触发和心跳失败都不影响原脚本的退出码
    assert not [x for x in patch.read_text(encoding="utf-8").splitlines() if x.startswith("-") and not x.startswith("---")]      # 只加不删
    assert (REPO / rel).read_text(encoding="utf-8") != new                              # 仓库里的脚本本身没有打过补丁


def test_nightly_patch_shape_and_applies_if_the_production_script_is_readable(tmp_path):
    patch = DEPLOY / "patches/qm-t035_cron_daily_shadow.patch"
    lines = patch.read_text(encoding="utf-8").splitlines()
    added = [x[1:] for x in lines if x.startswith("+") and not x.startswith("+++")]
    removed = [x[1:] for x in lines if x.startswith("-") and not x.startswith("---")]
    assert removed == ['[ "$OPEN" = "1" ] || exit 0']                                   # 只改这一行，其余只加
    assert any('[ "$OPEN" = "0" ] && hb; exit 0' in x for x in added)                    # 只有确认是非交易日才发；OPEN=-1 不发（Judge B2 5.4）
    assert added[-1].startswith("( bash /home/lenovo/projects/qmv2-integration/scripts/v2/mobile_export.sh") and added[-1].rstrip().endswith("9>&- & )")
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
    for must in ("WorkingDirectory=/home/lenovo/projects/qmv2-integration", "--host 127.0.0.1", "--production-ledger", "MemoryHigh=120M", "MemoryMax=160M",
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
