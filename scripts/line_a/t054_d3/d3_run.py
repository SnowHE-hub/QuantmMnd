"""D3 评测客户端：与 U7 的 scripts/line_a/t054_u7/u7_run.py 相同，只是仓库根取本文件所在的检出（不写死路径）.

原样调用 scripts/line_a/run_t054.py，只替换本机后端的发送方式：
- 服务是 Windows 侧的 llama-server.exe（llama.cpp-prism 9a9394a），只监听 Windows 的 127.0.0.1:8093；
  经 WSL 互操作调用 Windows 自带的 curl.exe 发请求（不改防火墙）；
- 请求体与 U7 相同：去掉 response_format（无约束解码）；贪心（temperature 0），repeat_penalty 1.05，
  repeat_last_n 32768，seed 0；max_tokens、chat_template_kwargs（enable_thinking=false）照 harness 原样。
DeepSeek 臂（--arm R）不经过这里的替换（self.local 为假时走原来的发送）。
用法：python d3_run.py <run_t054.py 的参数...>
"""
from __future__ import annotations

import json
import runpy
import subprocess
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, REPO)

import httpx  # noqa: E402

from quantmind.line_a.harness import llm as llm_mod  # noqa: E402

CURL = "/mnt/c/Windows/System32/curl.exe"
SAMPLING = {"temperature": 0.0, "repeat_penalty": 1.05, "repeat_last_n": 32768, "seed": 0,
            "top_k": 0, "top_p": 1.0, "min_p": 0.0, "frequency_penalty": 0.0, "presence_penalty": 0.0}
_orig_post = llm_mod.LLM._post


def _post(self, body: dict) -> tuple[int, dict]:
    if not self.local or self.transport is not None:
        return _orig_post(self, body)
    b = {k: v for k, v in body.items() if k != "response_format"}
    b.update(SAMPLING)
    try:
        p = subprocess.run([CURL, "-sS", "--max-time", str(int(self.timeout_s)), "-H", "Content-Type: application/json",
                            "--data-binary", "@-", "-w", "\n%{http_code}", llm_mod.LOCAL_URL],
                           input=json.dumps(b).encode("utf-8"), capture_output=True, timeout=self.timeout_s + 60)
    except subprocess.TimeoutExpired as e:
        raise httpx.ReadTimeout(f"curl.exe timeout: {e}") from None
    if p.returncode != 0:
        msg = p.stderr.decode("utf-8", "replace")[:300]
        if p.returncode in (7, 52, 56):          # 连不上 / 空回复 / 连接被重置
            raise httpx.ConnectError(f"curl.exe rc={p.returncode}: {msg}")
        raise RuntimeError(f"curl.exe rc={p.returncode}: {msg}")
    out = p.stdout.decode("utf-8", "replace")
    text, _, code = out.rpartition("\n")
    try:
        return int(code), json.loads(text)
    except ValueError:
        return int(code or 0), {"error": {"message": text[:500]}}


llm_mod.LLM._post = _post

if __name__ == "__main__":
    sys.argv = [f"{REPO}/scripts/line_a/run_t054.py", *sys.argv[1:]]
    runpy.run_path(sys.argv[0], run_name="__main__")
