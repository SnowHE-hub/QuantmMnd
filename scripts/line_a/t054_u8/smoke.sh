#!/bin/bash
# U8 冒烟：开发集（蒸馏开发集时点，非留出集）前 N 个案例，S5 的代码辅助；结果不计入任何判定。用法：smoke.sh <tag> <transport> <url> <n>
cd /home/lenovo/projects/qm-t035
L=/home/lenovo/projects/quantmind/data/lake
O=/home/lenovo/c3_scratch/u8/smoke_$1
rm -rf $O
U8_TRANSPORT=$2 PYTHONPATH=. /home/lenovo/miniforge3/envs/qm-gpu/bin/python -u /home/lenovo/c3_scratch/u8/u8_run.py --arm S5 --set dev \
  --lake $L --out $O --limit $4 --model qwen3.5-9b-q4km --url $3
