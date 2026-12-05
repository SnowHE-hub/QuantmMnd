#!/bin/bash
# T-054 D3 本机评测流程（预登记里固定；Colab 训练跑完之后用）。每一步单独调用，任何一步失败就停。
#   d3_local.sh fetch   <d3a|d3b|d3c>        从 Drive 下载该臂产物（不含断点）到 D:\LocalLLM\models\t054_d3\<臂>\，按 FILES.sha256.json 逐个核对
#   d3_local.sh convert <d3a|d3b|d3c>        merged_hf → Q8_0 GGUF（llama.cpp-prism 9a9394a，--outtype q8_0 --no-mtp，U7 的低内存补丁）
#   d3_local.sh server  <U7Q8|U7Q8n|d3a|d3b|d3c>   打印启动该臂 llama-server 的 Windows 命令（由主控在 Windows 侧执行）
#   d3_local.sh eval    <U7Q8|U7Q8n|d3a|d3b|d3c>   在留出集 9 上跑该臂（服务要先起好；同一时间只跑一个臂）
#   d3_local.sh verdict                      判定（d3_verdict.py）
#   d3_local.sh devloss <d3a|d3b|base>       合并权重在开发集上的损失（预登记补充 1，P2-2，只作描述；d3c 放不进 8 GB 显存，不做）
# 预登记补充 1（12-05）：fetch 用只读远端 D3_REMOTE=gdrive_ro:quantmind_colab/t054_d3；eval 开跑前先跑 d3_server_check.py（P2-3）。
# 合并（LoRA → bf16 底座）已经在 Colab 上做完：本机没有 bf16 底座权重（2026-12-04 调查），所以下载的是 merged_hf。
# 只碰 Drive 上的 quantmind_colab/t054_d3/out/<臂>/，只读；rclone 单路、限速。避开悉尼 00:30–05:00 与 11:15–12:35。
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
PY=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
RCLONE=/home/lenovo/miniforge3/envs/qm-tools/bin/rclone
REMOTE=${D3_REMOTE:-gdrive:quantmind_colab/t054_d3}
M=/mnt/d/LocalLLM/models/t054_d3
LAKE=/home/lenovo/projects/quantmind/data/lake
EVAL=/home/lenovo/projects/quantmind/data/line_a_v2/eval
URL=http://127.0.0.1:8093/v1/chat/completions
cmd=${1:?fetch|convert|server|eval|verdict}; arm=${2:-}

gguf_of() {
  case "$1" in
    U7Q8)  echo "/mnt/d/LocalLLM/models/t054_u7/t054_d2_a1_merged_q8_0.gguf" ;;
    U7Q8n) echo "/mnt/d/LocalLLM/models/t054_u7/t054_d2_a1_nf4deq_q8_0.gguf" ;;
    d3a|d3b|d3c) echo "$M/t054_$1_q8_0.gguf" ;;
    *) echo "unknown arm $1" >&2; exit 2 ;;
  esac
}
label_of() {
  case "$1" in
    U7Q8) echo qwen3.5-2b-a1-q8_0 ;; U7Q8n) echo qwen3.5-2b-a1-nf4deq-q8_0 ;;
    d3a) echo qwen3.5-2b-d3a-q8_0 ;; d3b) echo qwen3.5-2b-d3b-q8_0 ;; d3c) echo qwen3.5-4b-d3c-q8_0 ;;
  esac
}

case "$cmd" in
  fetch)
    case "$arm" in d3a|d3b|d3c) ;; *) echo "arm?"; exit 2 ;; esac
    mkdir -p "$M/$arm"
    "$RCLONE" --log-level NOTICE copy "$REMOTE/out/$arm" "$M/$arm" --exclude "ckpt/**" --transfers 1 --checkers 1 --bwlimit 8M
    "$PY" - "$M/$arm" <<'EOF'
import hashlib, json, sys
from pathlib import Path
d = Path(sys.argv[1]); man = json.loads((d / "FILES.sha256.json").read_text(encoding="utf-8"))["files"]; bad = []
for rel, meta in man.items():
    p = d / rel; h = hashlib.sha256()
    if not p.exists(): bad.append((rel, "missing")); continue
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    if p.stat().st_size != meta["bytes"] or h.hexdigest() != meta["sha256"]: bad.append((rel, "mismatch"))
print(json.dumps({"dir": str(d), "files": len(man), "bad": bad}, ensure_ascii=False))
sys.exit(1 if bad else 0)
EOF
    ;;
  convert)
    case "$arm" in d3a|d3b|d3c) ;; *) echo "arm?"; exit 2 ;; esac
    out=$(gguf_of "$arm"); [ -e "$out" ] && { echo "已存在，不覆盖：$out"; exit 3; }
    cd "$HERE/../t054_u7"
    "$PY" -u conv_lowmem.py "$M/$arm/merged_hf" --outtype q8_0 --outfile "$out" --no-mtp
    sha256sum "$out" | tee "$out.sha256"
    ;;
  server)
    g=$(gguf_of "$arm"); w=$(wslpath -w "$g")
    echo "在 Windows 侧执行（一次只起一个；起之前确认 8093 上没有别的服务、显卡空闲）："
    echo "  D:\\LocalLLM\\run_server_u7.bat \"$w\" \"D:\\LocalLLM\\models\\t054_d3\\server_$arm.log\""
    ;;
  eval)
    g=$(gguf_of "$arm"); [ -f "$g" ] || { echo "缺 GGUF：$g"; exit 2; }
    /mnt/c/Windows/System32/curl.exe -s -m 5 http://127.0.0.1:8093/health | grep -q ok || { echo "STOP: server not healthy"; exit 4; }
    "$PY" "$HERE/d3_server_check.py" "$arm" "$g" "$EVAL/t054_${arm}_holdout9" || { echo "STOP: served model does not match $arm"; exit 5; }
    cd "$REPO"
    echo "$(date '+%F %T') $arm holdout9 start ($(git rev-parse --short HEAD))"
    set +e
    PYTHONPATH=. "$PY" -u "$HERE/d3_run.py" --arm "$arm" --set holdout9 --lake "$LAKE" --out "$EVAL/t054_${arm}_holdout9" \
      --model "$(label_of "$arm")" --url "$URL" --aids compact,repair,render,ratio
    rc=$?; echo "$(date '+%F %T') $arm holdout9 rc=$rc"; exit $rc
    ;;
  devloss)
    case "$arm" in
      d3a|d3b) mdir="$M/$arm/merged_hf" ;;
      base) mdir=/mnt/d/RAGScope_Runtime/models/Qwen3.5-2B/15852e8c16360a2fea060d615a32b45270f8a8fc ;;
      *) echo "arm? (d3a|d3b|base)"; exit 2 ;;
    esac
    PACK=${D3_PACK:-/home/lenovo/c3_scratch/d3_localpack}
    cd "$REPO"
    PYTHONPATH=. "$PY" -u "$HERE/d3_devloss.py" --model "$mdir" --pack "$PACK" --label "$arm" --out "$M/devloss_$arm.json"
    ;;
  verdict)
    cd "$REPO"
    PYTHONPATH=. "$PY" "$HERE/d3_verdict.py" --eval "$EVAL" --snapshot "$EVAL/t054_holdout9/evidence_fp_r9day.json" \
      --out "$EVAL/t054_holdout9/d3_verdict.json"
    ;;
  *) echo "unknown command"; exit 2 ;;
esac
