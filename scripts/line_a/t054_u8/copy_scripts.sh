#!/bin/bash
# Judge N3：把 U7 / U8 用到的脚本复制进 qm-t035 纳入版本控制（原样复制，路径仍指向本机）
set -e
R=/home/lenovo/projects/qm-t035/scripts/line_a
mkdir -p $R/t054_u7 $R/t054_u8
cd /home/lenovo/c3_scratch/u7
cp u7_run.py merge_lora.py merge_lora_nf4.py conv_lowmem.py u7_equiv.py tmpl_check.py raw_check.py tail_check.py \
   ledger_stats.py diag.py merge.sh merge_nf4.sh convert.sh analyze.sh add_maxdiff.py $R/t054_u7/
cp /mnt/d/LocalLLM/run_server_u7.bat $R/t054_u7/
cd /home/lenovo/c3_scratch/u8
cp u8_run.py u8_consist.py u8_analyze.py run_arm.sh s5ctl.sh smoke.sh consist_smoke.sh consist_rep.sh $R/t054_u8/
cp /mnt/d/LocalLLM/run_server_u8.bat $R/t054_u8/
cp "$1" $R/t054_u8/u8_orchestrate.sh
ls -la $R/t054_u7 $R/t054_u8
