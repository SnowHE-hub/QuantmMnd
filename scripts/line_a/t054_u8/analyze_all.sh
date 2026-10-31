#!/bin/bash
# U8 判定：主对（U8 vs U8noMTP）+ 描述（U8noMTP vs S5ctl、U8 vs S5ctl）+ 一致率 + 各组对 R7 的五条
P=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
D=/home/lenovo/c3_scratch/u8
E=$D/eval
cd $D
for a in U8noMTP U8 S5ctl; do
  echo "$a: units=$(systemctl --user is-active qm-u8_$a) rc=$(cat /home/lenovo/t030_scratch/logs/capped/u8_$a.rc) results=$(wc -l < $E/t054_${a}_holdout7/results.jsonl)"
done
$P u8_analyze.py $E/t054_U8_holdout7 $E/t054_U8noMTP_holdout7 $D/judge_U8_vs_noMTP.json > $D/judge_U8_vs_noMTP.txt 2>&1
$P u8_analyze.py $E/t054_U8noMTP_holdout7 $E/t054_S5ctl_holdout7 $D/judge_noMTP_vs_S5ctl.json > $D/judge_noMTP_vs_S5ctl.txt 2>&1
$P u8_analyze.py $E/t054_U8_holdout7 $E/t054_S5ctl_holdout7 $D/judge_U8_vs_S5ctl.json > $D/judge_U8_vs_S5ctl.txt 2>&1
for p in "U8noMTP U8" "S5ctl U8noMTP" "S5ctl U8"; do
  set -- $p; echo "consist $1 vs $2"; python3 u8_consist.py $E/t054_$1_holdout7 $E/t054_$2_holdout7 | tr -d '\n'; echo
done > $D/consist_holdout7.txt
cd /home/lenovo/c3_scratch
for a in U8noMTP U8 S5ctl; do
  $P s_verdict.py t054_R_holdout7 ../../../../../c3_scratch/u8/eval/t054_${a}_holdout7 > $D/verdict_R7_$a.txt 2>&1
done
for a in U8noMTP U8 S5ctl; do python3 /home/lenovo/c3_scratch/u7/ledger_stats.py $E/t054_${a}_holdout7 > $D/ledger_$a.txt; done
echo done
