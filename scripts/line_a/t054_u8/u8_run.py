"""U8 客户端：原样调用 scripts/line_a/run_t054.py，只在本机后端的请求里加 temperature 0 / seed 0（T-054 U8 预登记）.

- 请求体其余部分照 harness 原样（json_schema 约束解码、enable_thinking=false、max_tokens 8192），与 S5 的生产口径相同；
  S5 当年没有传 temperature（llama-server 默认 0.8 采样），U8 预登记要求三组都用 temperature 0。
- U8_TRANSPORT=curl：Windows 侧 prism llama-server.exe（127.0.0.1:8093），经 WSL 互操作调用 Windows curl.exe
  （WSL 是 NAT 网络，到不了 Windows 回环；不改防火墙）。U8_TRANSPORT=httpx：WSL 内的 Ollama llama-server（S5 对照）。
- 每次调用的服务端 timings（含投机解码的 draft_n / draft_n_accepted）追加写到 <out>/u8_timings.jsonl。
用法：U8_TRANSPORT=curl|httpx python u8_run.py <run_t054.py 的参数...>
"""
from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import time

REPO = "/home/lenovo/projects/qm-t035"
sys.path.insert(0, REPO)

import httpx  # noqa: E402

from quantmind.line_a.harness import llm as llm_mod  # noqa: E402

CURL = "/mnt/c/Windows/System32/curl.exe"
SAMPLING = {"temperature": 0.0, "seed": 0}
TRANSPORT = os.environ.get("U8_TRANSPORT", "httpx")
_orig_post = llm_mod.LLM._post
OUT = None


def _log_timings(data: dict, wall: float) -> None:
    if OUT is None or not isinstance(data, dict):
        return
    rec = {"wall_s": round(wall, 3), "timings": data.get("timings"), "usage": data.get("usage"),
           "finish": ((data.get("choices") or [{}])[0]).get("finish_reason")}
    with open(os.path.join(OUT, "u8_timings.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def _post(self, body: dict) -> tuple[int, dict]:
    if not self.local or self.transport is not None:
        return _orig_post(self, body)
    b = dict(body)
    b.update(SAMPLING)
    t0 = time.time()
    if TRANSPORT == "httpx":
        r = httpx.post(llm_mod.LOCAL_URL, json=b, timeout=self.timeout_s)
        try:
            code, data = r.status_code, r.json()
        except ValueError:
            code, data = r.status_code, {"error": {"message": r.text[:500]}}
        _log_timings(data, time.time() - t0)
        return code, data
    try:
        p = subprocess.run([CURL, "-sS", "--max-time", str(int(self.timeout_s)), "-H", "Content-Type: application/json",
                            "--data-binary", "@-", "-w", "\n%{http_code}", llm_mod.LOCAL_URL],
                           input=json.dumps(b).encode("utf-8"), capture_output=True, timeout=self.timeout_s + 60)
    except subprocess.TimeoutExpired as e:
        raise httpx.ReadTimeout(f"curl.exe timeout: {e}") from None
    if p.returncode != 0:
        msg = p.stderr.decode("utf-8", "replace")[:300]
        if p.returncode in (7, 52, 56):
            raise httpx.ConnectError(f"curl.exe rc={p.returncode}: {msg}")
        raise RuntimeError(f"curl.exe rc={p.returncode}: {msg}")
    text, _, code = p.stdout.decode("utf-8", "replace").rpartition("\n")
    try:
        data = json.loads(text)
    except ValueError:
        return int(code or 0), {"error": {"message": text[:500]}}
    _log_timings(data, time.time() - t0)
    return int(code), data


llm_mod.LLM._post = _post

if __name__ == "__main__":
    args = sys.argv[1:]
    if "--out" in args:
        OUT = args[args.index("--out") + 1]
        os.makedirs(OUT, exist_ok=True)
    sys.argv = [f"{REPO}/scripts/line_a/run_t054.py", *args]
    runpy.run_path(sys.argv[0], run_name="__main__")
