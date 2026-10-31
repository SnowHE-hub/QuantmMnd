#!/bin/bash
# U7：对某一臂跑五条（s_verdict.py 原样）、对 D2R2 的等价性、耗时统计、诊断。用法：analyze.sh <arm>
A=$1
P=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
D=/home/lenovo/c3_scratch/u7
cd /home/lenovo/c3_scratch
$P s_verdict.py t054_R_holdout7 ../../../../../c3_scratch/u7/eval/t054_${A}_holdout7 > $D/verdict_$A.txt 2>&1
$P $D/u7_equiv.py /home/lenovo/projects/quantmind/data/line_a_v2/eval/t054_D2R2_holdout7 $D/eval/t054_${A}_holdout7 $D/equiv_$A.json > $D/equiv_$A.txt 2>&1
python3 $D/ledger_stats.py $D/eval/t054_${A}_holdout7 > $D/ledger_$A.txt 2>&1
python3 $D/diag.py $D/eval/t054_${A}_holdout7 > $D/diag_$A.txt 2>&1
echo done $A
