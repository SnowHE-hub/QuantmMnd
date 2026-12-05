"""scripts/line_a/t054_d3/test_r9_guard.py — R9 运行器的离线测试（T-054 D3 预登记补充 1，Judge P1-1 / P2-4）.

不联网、不读真实密钥（环境里放一个假值）、不写真实的 R9 目录：发送函数换成替身，输出到临时目录。
用法：DEEPSEEK_API_KEY=dummy PYTHONPATH=. python scripts/line_a/t054_d3/test_r9_guard.py
覆盖：
 1. 替身返回 HTTP 402 / 401 / 400、以及一直断线（传输错误）：run_t054 连续 3 个 error 案例后中止，不会把 120 个都记成出错；
    运行器 post_check 给退出码 7，不算完成；
 2. resume：error 行移走一次、其余行逐字节保留、标记文件写出；第二次再有 error 行时拒绝；
 3. 累计上限：续跑的额度 = 8 − 账本已花；剩余不足时不跑；
 4. 'first' 模式在已有结果时不跑；提交不是钉住的那个时不跑；
 5. 签发者含 fortigate / sydney.edu 或读不到时判为不可接受；
 6. d3_verdict.py 在 R9 有 error 行时拒绝判定。
"""
from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(HERE))
assert os.environ.get("DEEPSEEK_API_KEY", "").startswith("dummy"), "run with DEEPSEEK_API_KEY=dummy so the real key is never read"

import httpx  # noqa: E402

import d3_r9_runner as rr  # noqa: E402
from quantmind.line_a.harness import llm as llm_mod  # noqa: E402

llm_mod.time.sleep = lambda s: None                      # 重试的退避不真等
KEYS = json.loads((REPO / "docs/work/evidence/T-054/d3/holdout9_cases.json").read_text(encoding="utf-8"))
REAL_POST = llm_mod.LLM._post


def stub_launcher(behaviour):
    """在本进程里跑 run_t054.py（与运行器传的参数相同），发送函数换成替身。"""
    calls = {"n": 0}

    def _post(self, body):
        calls["n"] += 1
        if behaviour == "disconnect":
            raise httpx.ConnectError("stub: connection reset")
        return behaviour, {"error": {"message": {402: "Insufficient Balance", 401: "Authentication Fails", 400: "bad request"}[behaviour]}}

    def launcher(out: Path, budget: float) -> int:
        llm_mod.LLM._post = _post
        argv = sys.argv
        sys.argv = ["run_t054.py", "--arm", "R", "--set", "holdout9", "--lake", str(rr.LAKE), "--out", str(out),
                    "--budget-rmb", f"{budget:.4f}", "--stop-after-consec-errors", str(rr.CONSEC)]
        try:
            runpy.run_path(str(REPO / "scripts/line_a/run_t054.py"), run_name="__main__")
            return 0
        finally:
            sys.argv, llm_mod.LLM._post = argv, REAL_POST
    return launcher, calls


def main() -> None:
    res = {}
    pin = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    with tempfile.TemporaryDirectory(prefix="d3_r9test_", dir="/home/lenovo/c3_scratch") as td:
        td = Path(td)
        # 1. 四种基础设施错误：连续 3 个就中止，退出码 7
        for b in (402, 401, 400, "disconnect"):
            out = td / f"r_{b}"
            launcher, calls = stub_launcher(b)
            code = rr.run("first", pin, out=out, launcher=launcher, wait=False, snapshot=False)
            rs = rr.rows(out)
            assert code == 7, (b, code)
            assert len(rs) == 3 and all(rr.is_err(r) for r in rs), (b, len(rs), [r["status"] for r in rs])
            assert rr.spent(out) == 0.0
            res[f"stub_{b}"] = {"exit": code, "rows": len(rs), "statuses": sorted({r["status"] for r in rs}), "send_attempts": calls["n"]}
        # 2. resume：移走一次，第二次拒绝；'first' 在已有结果时不跑
        out = td / "r_402"
        assert rr.run("first", pin, out=out, launcher=None, wait=False, snapshot=False) == 5
        good = json.dumps({"case_id": KEYS[5]["case_id"], "status": "ok", "abstained": False, "recall": 1.0, "verified_share": 1.0,
                           "problem_share": 0.0, "secs": 1.0, "cost_rmb": 0.04, "n_claims": 20}, ensure_ascii=False)
        with (out / "results.jsonl").open("a", encoding="utf-8") as f:
            f.write(good + "\n")
        launcher, _ = stub_launcher(402)
        code = rr.run("resume", pin, out=out, launcher=launcher, wait=False, snapshot=False)   # 移走 3 行，补跑又遇到 402
        kept = (out / "results.jsonl").read_text(encoding="utf-8").splitlines()
        removed = [json.loads(x) for x in (out / "results.error_rows_removed.jsonl").read_text(encoding="utf-8").splitlines()]
        assert code == 7 and kept[0] == good and len(removed) == 3 and (out / "error_rows_removed_once.json").exists()
        try:
            rr.run("resume", pin, out=out, launcher=launcher, wait=False, snapshot=False)
            raise AssertionError("second removal of error rows must be refused")
        except SystemExit as e:
            res["second_removal_refused"] = str(e)[:40]
        res["resume"] = {"exit_after_retry": code, "removed_first_time": len(removed), "kept_line_byte_identical": kept[0] == good}
        # 3. 累计上限
        out = td / "budget"
        out.mkdir()
        (out / "llm_ledger.jsonl").write_text("".join(json.dumps({"cost_rmb": c, "cached": False}) + "\n" for c in (3.0, 2.5, 0.0)))
        assert rr.spent(out) == 5.5 and rr.budget_left(out) == 2.5
        seen = {}
        code = rr.run("resume", pin, out=out, launcher=lambda o, b: seen.setdefault("budget", b) and 0, wait=False, snapshot=False)
        assert seen["budget"] == 2.5 and code == 6
        (out / "llm_ledger.jsonl").write_text(json.dumps({"cost_rmb": 7.8}) + "\n")
        assert rr.run("resume", pin, out=out, launcher=None, wait=False, snapshot=False) == 8
        res["budget"] = {"left_after_5.5": 2.5, "passed_to_process": seen["budget"], "exit_when_7.8_spent": 8}
        # 4. 钉提交；5. 签发者
        dirty = bool(subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--untracked-files=no", "--", "quantmind", "scripts"],
                                    capture_output=True, text=True).stdout.strip())
        assert rr.head_ok(pin)[0] == (not dirty) and not rr.head_ok("0" * 40)[0] and not rr.head_ok("")[0]
        res["head_ok"] = {"pinned_head": rr.head_ok(pin)[0], "tree_dirty": dirty, "wrong_pin": rr.head_ok("0" * 40)[0]}
        assert rr.issuer_bad("issuer=C = AU, O = The University of Sydney, CN = fortigate.sydney.edu.au") and rr.issuer_bad("")
        assert not rr.issuer_bad("issuer=C = US, O = Some Public CA, CN = R11")
        ok_now, msg = rr.cert_ok()
        res["cert_ok_on_this_network"] = [ok_now, msg[:120]]
        res["window_ok_now"] = rr.window_ok()
        # 6. d3_verdict 拒绝
        ev = td / "eval"
        for arm in ("R", "U7Q8"):
            d = ev / f"t054_{arm}_holdout9"
            d.mkdir(parents=True)
            with (d / "results.jsonl").open("w", encoding="utf-8") as f:
                for i, c in enumerate(KEYS):
                    f.write(json.dumps({"case_id": c["case_id"], "ticker": c["ticker"], "as_of": c["as_of"], "recall": 0.0, "secs": 1.0,
                                        "status": "error: RuntimeError" if (arm == "R" and i == 7) else "ok", "abstained": False}) + "\n")
        p = subprocess.run([sys.executable, str(HERE / "d3_verdict.py"), "--eval", str(ev), "--arms", ""], capture_output=True, text=True,
                           env={**os.environ, "PYTHONPATH": str(REPO)})
        assert p.returncode != 0 and "拒绝判定" in (p.stderr + p.stdout), (p.returncode, p.stderr[-300:])
        res["verdict_refuses"] = (p.stderr + p.stdout).strip().splitlines()[-1][:60]
    assert not rr.OUT.exists(), "the real R9 folder must not have been created by this test"
    print("R9_GUARD_OK", json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
