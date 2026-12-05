#!/bin/bash
# 站长持仓的比例版（APP-B5）：一次性任务，跑完即退，不常驻。说明见 docs/v2/mobile_holdings.md。
# 用法：bash scripts/v2/mobile_holdings.sh [--account 名称]
# 规则：
# - 默认关闭：没有 QM_MOBILE_HOLDINGS=1 时什么都不做，退出码 0，不打开持仓库；
# - 它是唯一会打开个人持仓库的手机后端任务，而且只读；产物只写内存文件系统（缺省 $XDG_RUNTIME_DIR/qm-mobile），不进磁盘上的任何目录；
# - 诊断要加载行情，一次约 0.7 GB、几秒：这是重任务，走 run_unit.sh 拿全局重任务锁，上限 1200M；
# - 单实例（flock -n，已有实例在跑退出码 75）；
# - 本脚本不改 crontab，不碰任何 qm-* 生产单元；谁来触发它见说明文件。日志里只有状态、数据日和是否发布，没有持仓内容。
# 退出码：同 python -m quantmind.v2.mobile_holdings run（0、2、3），75 已有实例在跑，其余见 run_unit.sh。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=${QM_PY:-/home/lenovo/miniforge3/envs/quantmind/bin/python}
LOCK_DIR=${QM_LOCK_DIR:-/home/lenovo/t030_scratch/locks}
RUN_UNIT=${QM_RUN_UNIT:-$REPO/scripts/v2/run_unit.sh}

say() { echo "$(date '+%F %T %Z') mobile_holdings $*"; }

if [ "${QM_MOBILE_HOLDINGS:-}" != 1 ]; then
  say "disabled (QM_MOBILE_HOLDINGS is not 1); nothing done"
  exit 0
fi
OUT=${QM_MOBILE_HOLDINGS_DIR:-${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/qm-mobile}

mkdir -p "$LOCK_DIR" || { say "cannot create lock dir $LOCK_DIR"; exit 2; }
exec 7>>"$LOCK_DIR/mobile_holdings.lock"
if ! flock -n 7; then
  say "another instance is running; exit 75 without doing anything"
  exit 75
fi

# systemd 单元不继承环境，要用的变量显式传进去。账户名不写进命令行：只从环境变量过
PASS=(QM_MOBILE_HOLDINGS=1 "QM_MOBILE_HOLDINGS_DIR=$OUT")
for v in QM_MOBILE_HOLDINGS_ACCOUNT QM_DECISION_VIEW_LOG QM_MOBILE_HOLDINGS_AMOUNTS QM_DECISION_LEDGER_DIR QM_V2_HOLDINGS_DB; do
  [ -n "${!v:-}" ] && PASS+=("$v=${!v}")
done

TS=$(date +%Y%m%dT%H%M%S)
say "start"
bash "$RUN_UNIT" --mem 1200M --timeout-sec 900 --cwd "$REPO" "v2-mobile-holdings-$TS" -- \
  env PYTHONPATH=. CUDA_VISIBLE_DEVICES= PYTHONUNBUFFERED=1 "${PASS[@]}" \
  "$PY" -u -m quantmind.v2.mobile_holdings run "$@"
RC=$?
say "finished rc=$RC"
exit $RC
