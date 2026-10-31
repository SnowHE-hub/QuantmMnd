#!/bin/bash
# U7 第 2 步：合并后的 HF 权重 → GGUF（llama.cpp-prism 9a9394a 自带的 convert_hf_to_gguf.py，不下载、不升级；
# 经 conv_lowmem.py 打低内存补丁，见该文件说明）。用法：convert.sh <outtype: q8_0|bf16|f16>
set -uo pipefail
T=${1:-q8_0}
M=/mnt/d/LocalLLM/models/t054_u7
rm -f $M/t054_d2_a1_merged_$T.gguf
cd /home/lenovo/c3_scratch/u7
/home/lenovo/miniforge3/envs/qm-gpu/bin/python -u /home/lenovo/c3_scratch/u7/conv_lowmem.py $M/merged_hf \
  --outtype $T --outfile $M/t054_d2_a1_merged_$T.gguf --no-mtp
# --no-mtp：合并后的 HF 权重里没有 mtp.*（transformers 加载时丢弃），D2 也从未用 MTP；不加会写成 25 层、加载时缺 blk.24
rc=$?
echo "rc=$rc"
ls -la $M
exit $rc
