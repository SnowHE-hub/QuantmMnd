#!/bin/bash
# 手机快照导出（APP-B1）：一次性任务，跑完即退，不常驻。说明见 docs/v2/mobile_export.md。
# 用法：bash scripts/v2/mobile_export.sh [--date YYYY-MM-DD] [--dry-run]
#       bash scripts/v2/mobile_export.sh --enabled-check     开着退出码 0，关着 1；什么都不打印、不写（夜间脚本用它决定要不要触发）
# 规则：
# - 默认关闭：没有 QM_MOBILE_EXPORT=1，也没有 marker 文件（缺省 ~/qm_app/export.enabled）时，什么都不做，退出码 0；
# - 只读生产产物，只写 QM_MOBILE_EXPORT_ROOT（缺省 ~/qm_app/snapshots）；不读个人持仓库，不调用外部模型，不联网；
# - 单实例（flock -n，已有实例在跑退出码 75）；放进受限单元，上限 1G（实测峰值约 130 MB、不到 1 秒）；
# - 不排全局重任务锁：它不是重任务，排锁反而会被长任务挡住几个小时。开跑前仍要求可用内存不少于 400 MB；
# - 本脚本不改 crontab，不碰任何 qm-* 生产单元，不写生产日志；谁来触发它见说明文件第 6 节。
# 退出码：同 python -m quantmind.v2.mobile_export run（0、3、5、2、1），75 已有实例在跑，其余见 run_unit.sh。
# 环境变量：QM_PY、QM_LOCK_DIR、QM_RUN_UNIT、QM_UNIT_LOG_DIR（同其他 V2 脚本）；
#   QM_MOBILE_EXPORT、QM_MOBILE_EXPORT_ROOT、QM_MOBILE_EXPORT_MARKER；演练时还可以用 QM_MOBILE_EXPORT_DATA_ROOT 等换数据源。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=${QM_PY:-/home/lenovo/miniforge3/envs/quantmind/bin/python}
LOCK_DIR=${QM_LOCK_DIR:-/home/lenovo/t030_scratch/locks}
RUN_UNIT=${QM_RUN_UNIT:-$REPO/scripts/v2/run_unit.sh}
ROOT=${QM_MOBILE_EXPORT_ROOT:-$HOME/qm_app/snapshots}
MARKER=${QM_MOBILE_EXPORT_MARKER:-$(dirname "$ROOT")/export.enabled}

say() { echo "$(date '+%F %T %Z') mobile_export $*"; }

if [ "${1:-}" = --enabled-check ]; then
  [ "${QM_MOBILE_EXPORT:-}" = 1 ] || [ -f "$MARKER" ]
  exit $?
fi
if [ "${QM_MOBILE_EXPORT:-}" != 1 ] && [ ! -f "$MARKER" ]; then
  say "disabled (QM_MOBILE_EXPORT is not 1 and there is no marker file); nothing done"
  exit 0
fi

mkdir -p "$LOCK_DIR" || { say "cannot create lock dir $LOCK_DIR"; exit 2; }
exec 7>>"$LOCK_DIR/mobile_export.lock"
if ! flock -n 7; then
  say "another instance is running; exit 75 without doing anything"
  exit 75
fi

# systemd 单元不继承环境，要用的变量显式传进去
PASS=(QM_MOBILE_EXPORT=1 "QM_MOBILE_EXPORT_ROOT=$ROOT" "QM_MOBILE_EXPORT_MARKER=$MARKER")
for v in QM_MOBILE_EXPORT_DATA_ROOT QM_MOBILE_EXPORT_RESEARCH_ROOTS QM_MOBILE_EXPORT_LOG_DIR QM_MOBILE_EXPORT_LAKE; do
  [ -n "${!v:-}" ] && PASS+=("$v=${!v}")
done

TS=$(date +%Y%m%dT%H%M%S)
say "start"
bash "$RUN_UNIT" --mem 1G --need-mb 400 --mem-wait-sec 600 --timeout-sec 600 --no-lock --cwd "$REPO" "v2-mobile-export-$TS" -- \
  env PYTHONPATH=. CUDA_VISIBLE_DEVICES= PYTHONUNBUFFERED=1 "${PASS[@]}" \
  "$PY" -u -m quantmind.v2.mobile_export run "$@"
RC=$?
# 导出心跳：跑成了才发（0、3、5 都算发布过或内容没变）。只发不带正文的 GET；地址在仓库外权限 600 的文件里；没有这个文件就不发
case "$RC" in 0|3|5) [ -r "$HOME/.config/qmm/heartbeat_export.url" ] && curl -fsS -m 10 --retry 2 -o /dev/null "$(cat "$HOME/.config/qmm/heartbeat_export.url")" 2>/dev/null || true;; esac
say "finished rc=$RC"
exit $RC
