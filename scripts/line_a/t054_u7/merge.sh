#!/bin/bash
# U7 第 1 步：合并 LoRA（显卡），输出到 D 盘
set -uo pipefail
mkdir -p /mnt/d/LocalLLM/models/t054_u7
cd /home/lenovo/projects/qm-t035
/home/lenovo/miniforge3/envs/qm-gpu/bin/python -u /home/lenovo/c3_scratch/u7/merge_lora.py /mnt/d/LocalLLM/models/t054_u7/merged_hf
