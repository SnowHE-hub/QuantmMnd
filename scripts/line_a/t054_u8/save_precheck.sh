#!/bin/bash
# Judge N4：把 U8 的开发集预检输出（冒烟一致率、重跑确定性、耗时）存进评估目录
D=/home/lenovo/c3_scratch/u8
O=$D/eval/precheck_dev
mkdir -p $O
bash $D/consist_smoke.sh > $O/consist_mtp_vs_nomtp.txt
bash $D/consist_rep.sh > $O/consist_rerun.txt
for s in mtp3 mtp2 mtp2b nomtp nomtpb; do
  echo "== $s"; cat $D/smoke_$s/results.jsonl | cut -c1-200; cat $D/smoke_$s/u8_timings.jsonl
done > $O/smoke_results_timings.txt
ls -la $O
