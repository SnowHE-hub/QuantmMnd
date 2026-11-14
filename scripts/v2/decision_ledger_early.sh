#!/bin/bash
# 更早的冻结（主控裁决 D5）：先看最近一个已收盘交易日的夜间生产写下 done 了没有，完成了才跑 decision_ledger_daily.sh。
# 用法：bash scripts/v2/decision_ledger_early.sh
# 为什么要有它：08:30 时夜间生产有时还没完成（最近五个完成的夜晚里有两次）。这时源文件不齐，冻结冻不到有用的内容，
#   还会在生产占着内存的时候再起一个 2G 的单元。所以生产没 done 就直接退出：不起任何单元，不写账本，不拿任何锁。
# 它不改 decision_ledger_daily.sh 的任何行为；现有的三行 crontab（11:20、12:21、12:24）照旧直接调那个脚本。
# 本脚本没有安装。crontab 只有站长能改，见 docs/v2/ledger_early_freeze.md。
# 退出码：0 生产没完成（什么都没做），或冻结那一套跑完且全部段 ok；其余同 decision_ledger_daily.sh；2 判断不了（读不到日志或日历）。
# 环境变量：QM_PY（同其他 V2 脚本）、QM_CRON_LOG（夜间生产的 cron.log）、QM_DL_DAILY（要调用的每日脚本，测试时换成假的）。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=${QM_PY:-/home/lenovo/miniforge3/envs/qm-gpu/bin/python}
CRON_LOG=${QM_CRON_LOG:-/home/lenovo/t030_scratch/logs/daily/cron.log}
DAILY=${QM_DL_DAILY:-$REPO/scripts/v2/decision_ledger_daily.sh}

say() { echo "$(date '+%F %T %Z') decision_ledger_early $*"; }

OUT=$(cd "$REPO" && PYTHONPATH=. CUDA_VISIBLE_DEVICES= "$PY" -m quantmind.v2.decision_ledger.ready --log "$CRON_LOG" 2>&1)
RC=$?
case "$RC" in
  0) say "production done: $OUT";;
  3) say "production not done yet, no unit started: $OUT"; exit 0;;
  *) say "cannot tell (rc=$RC): $OUT"; exit 2;;
esac
exec bash "$DAILY"
