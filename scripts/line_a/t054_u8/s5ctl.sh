#!/bin/bash
# T-054 U8 的 S5ctl：S5 当年的 Ollama llama-server（llama9b.sh 原样，8091）+ 客户端（temperature 0），同一个单元里跑完后停服务
set -uo pipefail
bash /home/lenovo/c3_scratch/llama9b.sh > /home/lenovo/c3_scratch/u8/s5ctl_server.log 2>&1 &
SRV=$!
for i in $(seq 1 90); do curl -s -m 3 localhost:8091/health | grep -q ok && break; sleep 2; done
curl -s -m 3 localhost:8091/health | grep -q ok || { echo "STOP: 8091 not healthy"; kill $SRV; exit 4; }
bash /home/lenovo/c3_scratch/u8/run_arm.sh S5ctl httpx http://127.0.0.1:8091/v1/chat/completions qwen3.5-9b-q4km
rc=$?
kill $SRV; wait $SRV 2>/dev/null
exit $rc
