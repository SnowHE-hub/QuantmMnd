#!/bin/bash
# 决策账本每日旁路（D1）：冻结 → 打分 → 校验。口径见 docs/v2/prereg/D1_decision_ledger.md。
# 用法：bash scripts/v2/decision_ledger_daily.sh
# 规则：
# - 只读现有产物，只写 data/line_a_v2/v2/decision_ledger/；不碰生产、不改纸面委托、不读个人持仓库、不调用外部模型；
# - 冻结单实例 flock -n，已有实例在冻结时退出码 75；冻结完立刻放锁，打分用另一把锁，
#   所以前一次卡在等全局锁打分时，赶截止的下一次冻结不会被挡住。打分已有实例在跑就跳过，下次再打；
# - 冻结有时限（下一交易日 09:25 北京时间），所以不排全局重任务锁，受限单元上限 2G（实测峰值约 0.8 GB）；
#   打分要读全部行情，排全局锁，错过也只是推迟到下次，不影响冻结时点；
# - 可重复运行：每段每个决策日只写一次，缺源文件的段下次再试。
# 退出码：0 全部段 ok 且链校验通过；3 最新决策日有段缺源文件（看 status.json）；4 链校验失败；5 主链尾巴坏了（事后改动 19、20）；
#   1 冻结或打分步骤出错；75 已有实例在跑；其余见 run_unit.sh。
# 环境变量：QM_PY、QM_LOCK_DIR、QM_RUN_UNIT、QM_UNIT_LOG_DIR（同其他 V2 脚本），QM_DECISION_LEDGER_DIR（账本目录）。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=${QM_PY:-/home/lenovo/miniforge3/envs/qm-gpu/bin/python}
LOCK_DIR=${QM_LOCK_DIR:-/home/lenovo/t030_scratch/locks}
RUN_UNIT=${QM_RUN_UNIT:-$REPO/scripts/v2/run_unit.sh}
TS=$(date +%Y%m%dT%H%M%S)

say() { echo "$(date '+%F %T %Z') decision_ledger $*"; }

mkdir -p "$LOCK_DIR" || { say "cannot create lock dir $LOCK_DIR"; exit 2; }
exec 7>>"$LOCK_DIR/decision_ledger.lock"
if ! flock -n 7; then
  say "another instance is running; exit 75 without doing anything"
  exit 75
fi

step() {   # step <名字> <额外的 run_unit 选项...> -- <子命令...>
  local name=$1; shift
  local opts=()
  while [ "$1" != "--" ]; do opts+=("$1"); shift; done
  shift
  bash "$RUN_UNIT" "${opts[@]}" --cwd "$REPO" "v2-dl-$name-$TS" -- \
    env PYTHONPATH=. CUDA_VISIBLE_DEVICES= PYTHONUNBUFFERED=1 QM_DECISION_LEDGER_DIR="${QM_DECISION_LEDGER_DIR:-}" \
    "$PY" -u -m quantmind.v2.decision_ledger "$@"     # systemd 单元不继承环境，账本目录要显式传
}

say "freeze start"
step freeze --mem 2G --need-mb 900 --mem-wait-sec 300 --timeout-sec 600 --no-lock -- freeze --auto
RC_FREEZE=$?
say "freeze rc=$RC_FREEZE"
exec 7>&-

exec 8>>"$LOCK_DIR/decision_ledger_score.lock"
if flock -n 8; then
  say "score start"
  step score --mem 3G --need-mb 1500 --mem-wait-sec 900 --lock-wait-sec 900 --timeout-sec 900 -- score
  RC_SCORE=$?
  say "score rc=$RC_SCORE"
  exec 8>&-
else
  RC_SCORE=0
  say "score skipped: another instance is scoring"
fi

step verify --mem 1G --need-mb 400 --mem-wait-sec 300 --timeout-sec 300 --no-lock -- verify
RC_VERIFY=$?
say "verify rc=$RC_VERIFY"
# >>> 手机快照导出（APP-B6 起是正常提交，不再是补丁）：默认关。没有 QM_MOBILE_EXPORT=1、也没有开关文件时，下面只做一次不写任何东西的检查，
# 不起进程跑导出、不写日志；开关的判断只有 mobile_export.sh 一处。导出失败不影响本脚本的退出码
if bash "$REPO/scripts/v2/mobile_export.sh" --enabled-check; then
  bash "$REPO/scripts/v2/mobile_export.sh" >> "${QM_MOBILE_EXPORT_LOG:-/home/lenovo/t030_scratch/logs/daily/mobile_export.log}" 2>&1 || true
fi
# <<< 手机快照导出

# 主链尾巴坏了（冻结、打分、校验任何一步返回 5）：先于“链校验失败”判断，最终就是 5（事后改动 20.1 第 3 条）
if [ "$RC_FREEZE" = 5 ] || [ "$RC_SCORE" = 5 ] || [ "$RC_VERIFY" = 5 ]; then
  say "finished rc=5 (main chain tail is broken; nothing frozen; owner must look and run repair-tail --main --confirm, see post-hoc changes 19 and 20)"
  exit 5
fi
[ "$RC_VERIFY" = 0 ] || { say "finished rc=4 (chain verify failed)"; exit 4; }
case "$RC_FREEZE" in
  0) ;;
  3) say "finished rc=3 (sections missing, retry next run)"; exit 3;;
  *) say "finished rc=1 (freeze step)"; exit 1;;
esac
[ "$RC_SCORE" = 0 ] || { say "finished rc=1 (score step)"; exit 1; }
say "finished rc=0"
exit 0
