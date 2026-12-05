"""scripts/line_a/t054_d3/d3_r9_runner.py — 留出集 9 的 R9（DeepSeek 参照臂）运行器（T-054 D3 预登记补充 1，Judge P1-1 / P2-4 / P3）.

    python d3_r9_runner.py first  <钉住的提交>     第一次跑：输出目录里还没有任何结果
    python d3_r9_runner.py resume <钉住的提交>     续跑 / 补跑：只能由人手工启动

规则（都在任何 R9 调用之前登记）：
- 开跑条件（每 5 分钟查一次，最多等 7 天）：
  1. 工作树的 HEAD 等于钉住的提交，且 quantmind/、scripts/ 没有未提交的改动；
  2. api.deepseek.com 的证书能正常校验，并且签发者不含 fortigate / fortinet / sydney.edu（校园网解密 HTTPS 时的签发者）；
  3. 接下来 110 分钟不碰悉尼 00:30–05:00、11:15–12:35，也不碰 DeepSeek 高峰时段（harness.llm.is_peak）。
- 费用：累计硬上限 ¥8。每次进程的上限 = 8 − 账本里已经花掉的；剩余不足 ¥0.30 就不跑。
- 连续 3 个案例记为 error（没有拿到模型输出：HTTP 401 / 402 / 400、重试后仍失败的传输错误等）就中止。
- 跑完后：有 error 行 → 退出码 7，不记证据快照，不算完成；不满 120 行 → 退出码 6；120 行且没有 error 行 → 记快照，退出码 0。
- resume：把 error 行从 results.jsonl 里移到 results.error_rows_removed.jsonl，然后只跑缺的案例。
  **移走 error 行只允许一次**（标记文件 error_rows_removed_once.json）；第二次遇到 error 行就拒绝，R9 保持不可判定，报告用户。
  模型自己造成的弃答（abstain / budget）不是 error 行，照旧不重试。
密钥由 harness 运行时读取，不打印、不落盘。只发公开数据（assert_public）。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PY = "/home/lenovo/miniforge3/envs/qm-gpu/bin/python"
LAKE = Path("/home/lenovo/projects/quantmind/data/lake")
EVAL = Path("/home/lenovo/projects/quantmind/data/line_a_v2/eval")
OUT = EVAL / "t054_R_holdout9"
SNAP = EVAL / "t054_holdout9/evidence_fp_r9day.json"
CAP_RMB, MIN_LEFT_RMB, N_CASES, CONSEC, CLEAR_MIN = 8.0, 0.30, 120, 3, 110
BAD_ISSUER = ("fortigate", "fortinet", "sydney.edu")


def say(*a) -> None:
    print(datetime.now().strftime("%F %T"), *a, flush=True)


def rows(out: Path) -> list[dict]:
    p = out / "results.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def is_err(r: dict) -> bool:
    return str(r.get("status", "")).startswith("error")


def spent(out: Path) -> float:
    """账本里已经花掉的（只有成功返回的调用才记账、才有费用；缓存回放记 0）。"""
    p = out / "llm_ledger.jsonl"
    if not p.exists():
        return 0.0
    return sum(float(json.loads(x).get("cost_rmb") or 0.0) for x in p.read_text(encoding="utf-8").splitlines() if x.strip())


def budget_left(out: Path) -> float:
    return round(CAP_RMB - spent(out), 4)


def strip_errors(out: Path) -> int:
    """把 error 行移到 results.error_rows_removed.jsonl；只允许一次。返回移走的行数。"""
    rs = rows(out)
    bad = [r for r in rs if is_err(r)]
    if not bad:
        return 0
    marker = out / "error_rows_removed_once.json"
    if marker.exists():
        raise SystemExit("STOP: error 行已经移走过一次，按登记不再补跑；R9 保持不可判定，报告用户")
    with (out / "results.error_rows_removed.jsonl").open("a", encoding="utf-8") as f:
        for r in bad:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp = out / "results.jsonl.tmp"                      # 留下的行原样保留（逐字节）
    keep = [x for x in (out / "results.jsonl").read_text(encoding="utf-8").splitlines() if x.strip() and not is_err(json.loads(x))]
    tmp.write_text("".join(x + "\n" for x in keep), encoding="utf-8")
    tmp.replace(out / "results.jsonl")
    marker.write_text(json.dumps({"utc": datetime.now(UTC).isoformat(timespec="seconds"), "removed": len(bad),
                                  "case_ids": [r["case_id"] for r in bad],
                                  "statuses": sorted({r["status"] for r in bad})}, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(bad)


def post_check(out: Path) -> tuple[int, str]:
    rs = rows(out)
    n_err = sum(is_err(r) for r in rs)
    if n_err:
        return 7, f"STOP: {n_err} error rows among {len(rs)} (no model output); not complete, no snapshot"
    if len(rs) != N_CASES:
        return 6, f"STOP: R9 incomplete ({len(rs)}/{N_CASES})"
    return 0, f"R9 complete: {N_CASES} rows, no error rows"


def head_ok(pin: str) -> tuple[bool, str]:
    def git(*a):
        return subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True).stdout.strip()
    head, dirty = git("rev-parse", "HEAD"), git("status", "--porcelain", "--untracked-files=no", "--", "quantmind", "scripts")
    ok = len(pin) >= 7 and head.startswith(pin) and not dirty
    return ok, f"HEAD {head[:7]} pin {pin[:7]} dirty={bool(dirty)}"


def issuer_bad(issuer: str) -> bool:
    return (not issuer.strip()) or any(b in issuer.lower() for b in BAD_ISSUER)


def cert_ok() -> tuple[bool, str]:
    """系统信任库校验通过（curl），并且签发者不是校园网的解密设备（openssl 看握手里实际出示的证书）。不发送任何密钥。"""
    c = subprocess.run(["curl", "-sS", "-o", "/dev/null", "--max-time", "20", "https://api.deepseek.com/"], capture_output=True)
    try:
        s = subprocess.run("echo | timeout 20 openssl s_client -connect api.deepseek.com:443 -servername api.deepseek.com 2>/dev/null"
                           " | openssl x509 -noout -issuer 2>/dev/null", shell=True, capture_output=True, text=True, timeout=60).stdout.strip()
    except subprocess.TimeoutExpired:
        s = ""
    return c.returncode == 0 and not issuer_bad(s), f"curl rc={c.returncode} {s or 'issuer=?'}"


def window_ok(now: datetime | None = None) -> bool:
    sys.path.insert(0, str(REPO))
    from quantmind.line_a.harness.llm import is_peak
    now = now or datetime.now(ZoneInfo("Australia/Sydney"))
    for k in range(CLEAR_MIN + 1):
        t = now + timedelta(minutes=k)
        m = t.hour * 60 + t.minute
        if 30 <= m < 300 or 675 <= m < 755 or is_peak(t):
            return False
    return True


def launch(out: Path, budget: float) -> int:
    cmd = [PY, "-u", str(REPO / "scripts/line_a/run_t054.py"), "--arm", "R", "--set", "holdout9", "--lake", str(LAKE), "--out", str(out),
           "--budget-rmb", f"{budget:.4f}", "--stop-after-consec-errors", str(CONSEC)]
    return subprocess.run(cmd, cwd=str(REPO), env={**__import__("os").environ, "PYTHONPATH": str(REPO)}).returncode


def run(mode: str, pin: str, out: Path = OUT, launcher=launch, wait: bool = True, snapshot: bool = True) -> int:
    rs = rows(out)
    say(f"runner {mode}, pin {pin[:7]}, rows {len(rs)}, error rows {sum(is_err(r) for r in rs)}, spent {spent(out):.4f}")
    if mode == "first" and (rs or (out / "llm_ledger.jsonl").exists()):
        say("STOP: results or ledger already exist; 'first' never resumes (use 'resume' by hand)")
        return 5
    if mode == "resume":
        code, _ = post_check(out)
        if code == 0:
            say("nothing to resume: already complete")
        else:
            n = strip_errors(out)
            say(f"resume: moved {n} error rows aside; rows now {len(rows(out))}")
    if post_check(out)[0] != 0:
        left = budget_left(out)
        if left < MIN_LEFT_RMB:
            say(f"STOP: budget left {left} < {MIN_LEFT_RMB} (cap {CAP_RMB}, spent {spent(out):.4f})")
            return 8
        t0 = time.time()
        while wait:
            if time.time() - t0 > 7 * 86400:
                say("STOP: waited 7 days")
                return 75
            h, hmsg = head_ok(pin)
            if not h:
                say("STOP: working tree is not the pinned commit:", hmsg)
                return 9
            c, cmsg = cert_ok()
            if not c:
                say("deepseek certificate not acceptable, waiting:", cmsg)
            elif not window_ok():
                say(f"certificate ok ({cmsg}); waiting for a {CLEAR_MIN}-minute window clear of production windows and peak hours")
            else:
                say("start conditions met:", hmsg, "|", cmsg)
                break
            time.sleep(300)
        say(f"R9 start, budget for this process {left} (cap {CAP_RMB})")
        rc = launcher(out, left)
        say(f"R9 process rc={rc}, rows {len(rows(out))}, spent so far {spent(out):.4f}")
    code, msg = post_check(out)
    say(msg)
    if code == 0 and snapshot and not SNAP.exists():
        subprocess.run([PY, str(HERE / "d3_evidence_fp.py"), "--lake", str(LAKE), "--out", str(SNAP)], cwd=str(REPO),
                       env={**__import__("os").environ, "PYTHONPATH": str(REPO)}, stdout=subprocess.DEVNULL)
        say("evidence snapshot written:", SNAP.exists())
    return code


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("first", "resume"):
        raise SystemExit(__doc__)
    sys.exit(run(sys.argv[1], sys.argv[2]))
