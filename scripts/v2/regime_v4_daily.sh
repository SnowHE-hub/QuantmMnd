#!/bin/bash
# regime-v4 影子版（U4）的每日接入：收盘后标签 + 盘前叠加层。说明见 docs/v2/regime_v4_daily.md。
# 用法：
#   bash scripts/v2/regime_v4_daily.sh close                       # 收盘后（a）：补缺口 = 最后已建 v4 标签之后 → 生产最后 done 日期之间的每个交易日
#   bash scripts/v2/regime_v4_daily.sh close --as-of 2026-11-02    # 指定一天（已建的跳过，不重算）
#   bash scripts/v2/regime_v4_daily.sh close --from D1 --to D2     # 指定范围（已建的跳过）
#   bash scripts/v2/regime_v4_daily.sh close --fetch-only          # 只拉收盘类数据（index_daily 000985、repo_daily、shibor、new_share），不建标签
#   bash scripts/v2/regime_v4_daily.sh premarket [--for 2026-11-02] # 盘前（b）：北京时间 05:30–09:15 之间，拉外盘 / 汇率，建 D' 叠加层
#   附加：--dry-run（只打印计划，不起单元、不写清单）
# 规则：
# - 每一步单独起一个受限单元（scripts/v2/run_unit.sh：QM_HEAVY_LOCK 全局锁、等可用内存、轮询、OOM → 137），约定与 daily_v2.sh 相同；
# - 单实例：flock -n（close / premarket 共用一把锁），已有实例在跑时退出码 75；
# - 取数在前、建标签在后：取数失败（ext_data 非 0：1 错误 / 2 TLS / 3 时间门）就停，不建任何标签；ext_data 本身"全部或全不"，失败不写快照；
#   建标签逐日一个单元，某天失败就停在那天（后面的日子不跑）；每个产物都是整文件原子写入，不会留下半成品；
# - 每次调用写一份运行清单 <QM_V2_OUT>/regime/<rule_version>/_runs/daily_<模式>_<时间>.json（只新建、不覆盖）；--dry-run 不写；
# - 不读写生产目录；只读 cron.log / status 判断生产是否完成；不改 crontab。
# 退出码：0 成功或无事可做；1 某步失败；2 用法 / 计划错误；3 没准备好（生产未 done、时间窗外、D 的标签还没建、叠加层还没有合格的外盘时段）；
#   75 已有实例在跑；120 / 121 / 124 / 125 / 128 / 137：run_unit.sh 的锁超时 / 内存不足 / 超时 / 单元起不来 / 无 rc / OOM。
# 测试用的环境变量：QM_NOW_BJ（北京时间"现在"，ISO 格式）、QM_V2_TRADE_DAYS（交易日列表文件）、QM_V2_OUT、QM_RUN_UNIT、QM_PROD_LOG_DIR、QM_LOCK_DIR、QM_RUN_TS。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=${QM_PY:-/home/lenovo/miniforge3/envs/qm-gpu/bin/python}
LOG_DIR=${QM_PROD_LOG_DIR:-/home/lenovo/t030_scratch/logs/daily}
LOCK_DIR=${QM_LOCK_DIR:-/home/lenovo/t030_scratch/locks}
RUN_UNIT=${QM_RUN_UNIT:-$REPO/scripts/v2/run_unit.sh}
UNIT_LOG_DIR=${QM_UNIT_LOG_DIR:-/home/lenovo/t030_scratch/logs/capped}
MEM_FETCH=${QM_V4_FETCH_MEM:-1G}
MEM_BUILD=${QM_V4_BUILD_MEM:-2G}         # 每日增量实测峰值 1.06 GB（短窗口）
MEM_WAIT=${QM_V4_MEM_WAIT_SEC:-3600}
LOCK_WAIT=${QM_V4_LOCK_WAIT_SEC:-3600}
TIMEOUT=${QM_V4_TIMEOUT_SEC:-1800}
TS=${QM_RUN_TS:-$(date +%Y%m%dT%H%M%S)}
ORIG_ARGS="$*"

say() { echo "$(date '+%F %T') regime_v4_daily $*"; }
die_usage() { say "usage error: $*"; exit 2; }

[ $# -ge 1 ] || die_usage "missing mode (close | premarket)"
MODE=$1; shift
case "$MODE" in close|premarket) ;; -h|--help) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0;; *) die_usage "unknown mode '$MODE'";; esac
AS_OF=""; D1=""; D2=""; FOR=""; DRY=0; FETCH_ONLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --as-of) AS_OF=${2:-}; shift 2 || die_usage "--as-of needs a date";;
    --from) D1=${2:-}; shift 2 || die_usage "--from needs a date";;
    --to) D2=${2:-}; shift 2 || die_usage "--to needs a date";;
    --for) FOR=${2:-}; shift 2 || die_usage "--for needs a date";;
    --fetch-only) FETCH_ONLY=1; shift;;
    --dry-run) DRY=1; shift;;
    *) die_usage "unknown argument $1";;
  esac
done
for d in "$AS_OF" "$D1" "$D2" "$FOR"; do
  [ -z "$d" ] || [[ "$d" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || die_usage "bad date '$d' (YYYY-MM-DD)"
done
if [ "$MODE" = premarket ] && { [ -n "$AS_OF" ] || [ -n "$D1" ] || [ -n "$D2" ] || [ "$FETCH_ONLY" = 1 ]; }; then die_usage "premarket only takes --for / --dry-run"; fi
if [ "$MODE" = close ] && [ -n "$FOR" ]; then die_usage "--for is for premarket"; fi
if [ -n "$AS_OF" ] && { [ -n "$D1" ] || [ -n "$D2" ]; }; then die_usage "--as-of and --from/--to are mutually exclusive"; fi
if [ -n "$D2" ] && [ -z "$D1" ]; then die_usage "--to needs --from"; fi

# ---- 单实例
mkdir -p "$LOCK_DIR" || { say "cannot create lock dir $LOCK_DIR"; exit 2; }
exec 7>>"$LOCK_DIR/regime_v4_daily.lock"
if ! flock -n 7; then
  say "another regime_v4_daily.sh instance is running ($(cat "$LOCK_DIR/regime_v4_daily.pid" 2>/dev/null || echo 'pid unknown')); exit 75 without doing anything"
  exit 75
fi
echo "pid $$ started $(date '+%F %T') args: $MODE $ORIG_ARGS" > "$LOCK_DIR/regime_v4_daily.pid"

# ---- 计划（小进程：只读日历、cron.log / status、产物目录里的文件名）
PLAN=$(cd "$REPO" && MODE=$MODE AS_OF=$AS_OF D1=$D1 D2=${D2:-$D1} FOR=$FOR FETCH_ONLY=$FETCH_ONLY LOG_DIR=$LOG_DIR \
       PYTHONPATH=. CUDA_VISIBLE_DEVICES= PYTHONWARNINGS=ignore "$PY" - <<'EOF'
import os, re, sys
from datetime import datetime
from pathlib import Path
import pandas as pd
from quantmind.v2.pillars.common import Calendar
from quantmind.v2.regime_v4 import load_cfg
from quantmind.v2.regime_v4.build import label_date, label_files, out_dir, overlay_path
from quantmind.v2.regime_v4.ext_data import BJ, DAILY_LOOKBACK_DAYS, EXT_EARLIEST_BJ

def out(*a):
    print("\t".join(str(x) for x in a), flush=True)

e = os.environ
tdf = e.get("QM_V2_TRADE_DAYS")
cal = Calendar(pd.DatetimeIndex(Path(tdf).read_text().split())) if tdf else Calendar.load()
now = pd.Timestamp(e["QM_NOW_BJ"]) if e.get("QM_NOW_BJ") else pd.Timestamp(datetime.now(BJ))
now = now.tz_localize(BJ) if now.tzinfo is None else now.tz_convert(BJ)
today = pd.Timestamp(now.date())
cfg = load_cfg()
od = out_dir(cfg)
fmt = lambda d: str(pd.Timestamp(d).date()) if d is not None else "-"
built = sorted(label_date(f) for f in label_files(cfg))
last_built = built[-1] if built else None
out("OUT_DIR", od)
out("RULE_VERSION", cfg["rule_version"])
out("NOW_BJ", now.isoformat(timespec="seconds"))
out("LAST_BUILT", fmt(last_built))

if e["MODE"] == "close":
    log_dir = Path(e["LOG_DIR"])
    cron = (log_dir / "cron.log").read_text(encoding="utf-8", errors="ignore") if (log_dir / "cron.log").exists() else ""
    done = {pd.Timestamp(m) for m in re.findall(r" done (\d{4}-\d{2}-\d{2})\s*$", cron, re.M)}
    for st in log_dir.glob("[0-9]" * 8 + "/status"):
        if re.search(r"^ALL DONE", st.read_text(encoding="utf-8", errors="ignore"), re.M):
            done.add(pd.Timestamp(st.parent.name))
    last_done = max(done) if done else None
    out("LAST_DONE", fmt(last_done))
    if e["AS_OF"]:
        days = [pd.Timestamp(e["AS_OF"])] if cal.is_open(e["AS_OF"]) else []
    elif e["D1"]:
        days = list(cal.between(e["D1"], e["D2"]))
    else:
        if last_built is None:
            out("ERR", f"no regime_v4 labels under {od}; run python -m quantmind.v2.regime_v4.build --backfill <D> first")
            sys.exit(2)
        days = [] if last_done is None else list(cal.between(last_built + pd.Timedelta(days=1), last_done))
    todo = []
    for d in days:
        if d in set(built):
            out("MSG", f"{d.date()}: already built, skip (no recomputation)")
        elif last_done is None or d > last_done:
            out("NOTREADY", f"{d.date()}: production run not done yet (last done {fmt(last_done)})")
            break
        else:
            todo.append(d)
    for d in todo:
        out("DAY", d.date())
    if todo or e["FETCH_ONLY"] == "1":
        first = todo[0] if todo else today
        start = min(first - pd.Timedelta(days=DAILY_LOOKBACK_DAYS), today - pd.Timedelta(days=DAILY_LOOKBACK_DAYS))
        out("FETCH", start.date(), today.date())
else:
    dn = pd.Timestamp(e["FOR"]) if e["FOR"] else today
    if not cal.is_open(dn):
        out("NOTHING", f"{dn.date()} is not a trading day")
        sys.exit(0)
    out("DECISION", dn.date())
    h, m = (int(x) for x in EXT_EARLIEST_BJ.split(":"))
    ch, cm = (int(x) for x in cfg["overlay"]["decision_cutoff_bj"].split(":"))
    lo = pd.Timestamp.combine(dn.date(), pd.Timestamp(f"{h:02d}:{m:02d}").time()).tz_localize(BJ)
    hi = pd.Timestamp.combine(dn.date(), pd.Timestamp(f"{ch:02d}:{cm:02d}").time()).tz_localize(BJ)
    d = cal.shift(dn, -1)
    if overlay_path(cfg, dn).exists():
        out("NOTHING", f"overlay for {dn.date()} already written: {overlay_path(cfg, dn)}")
    elif not (lo <= now < hi):
        out("NOTREADY", f"now {now.isoformat(timespec='minutes')} is outside {lo.isoformat(timespec='minutes')} .. {hi.isoformat(timespec='minutes')} (Beijing) for decision day {dn.date()}")
    elif last_built is None or last_built < d:
        out("NOTREADY", f"labels for {d.date()} are not built yet (last built {fmt(last_built)}); run close mode first")
    else:
        out("FETCH", (today - pd.Timedelta(days=DAILY_LOOKBACK_DAYS)).date(), today.date())
        out("OVERLAY", dn.date())
EOF
)
PRC=$?
OUT_DIR=""; RV=""; NOW_BJ=""; LAST_BUILT="-"; LAST_DONE="-"; NOTREADY=""; NOTHING=""; FETCH_S=""; FETCH_E=""; DECISION=""; OVERLAY=""; DAYS=()
while IFS=$'\t' read -r k a b; do
  case "$k" in
    OUT_DIR) OUT_DIR=$a;; RULE_VERSION) RV=$a;; NOW_BJ) NOW_BJ=$a;; LAST_BUILT) LAST_BUILT=$a;; LAST_DONE) LAST_DONE=$a;;
    MSG) say "$a";; ERR) say "plan error: $a";; NOTREADY) NOTREADY=$a; say "not ready: $a";; NOTHING) NOTHING=$a; say "nothing to do: $a";;
    DAY) DAYS+=("$a"); say "plan: build labels for $a";;
    FETCH) FETCH_S=$a; FETCH_E=$b;; DECISION) DECISION=$a;; OVERLAY) OVERLAY=$a; say "plan: overlay for decision day $a";;
  esac
done <<< "$PLAN"
if [ "$PRC" -ne 0 ] || [ -z "$OUT_DIR" ]; then say "planning failed (rc $PRC); nothing run"; exit 2; fi
say "mode=$MODE now_bj=$NOW_BJ last_built=$LAST_BUILT last_production_done=$LAST_DONE days=${#DAYS[@]} fetch=${FETCH_S:--}..${FETCH_E:--} fetch_only=$FETCH_ONLY"
if [ -n "$NOTHING" ]; then exit 0; fi
if [ -z "$FETCH_S" ]; then
  if [ -n "$NOTREADY" ]; then exit 3; fi
  say "up to date: nothing to fetch or build"; exit 0
fi
if [ "$DRY" = 1 ]; then say "dry run: no unit started, nothing written"; exit 0; fi

# ---- 执行
REC=$(mktemp)
trap 'rm -f "$REC"' EXIT
STARTED_AT=$(date '+%Y-%m-%dT%H:%M:%S%z')
PYENV=(env PYTHONPATH=. CUDA_VISIBLE_DEVICES= PYTHONUNBUFFERED=1 PYTHONWARNINGS=ignore::FutureWarning)
run_step() {   # run_step <单元名> <内存> <步骤名> <命令...>
  local u=$1 mem=$2 step=$3; shift 3
  say "$step: unit qm-$u ($*)"
  bash "$RUN_UNIT" --mem "$mem" --mem-wait-sec "$MEM_WAIT" --lock-wait-sec "$LOCK_WAIT" --timeout-sec "$TIMEOUT" --cwd "$REPO" "$u" -- "${PYENV[@]}" "$@"
  local rc=$?
  local reason; reason=$(sed -n 's/^reason=//p' "$UNIT_LOG_DIR/$u.result" 2>/dev/null)
  printf '%s\t%s\t%s\t%s\n' "$step" "$u" "$rc" "$reason" >> "$REC"
  say "$step: unit qm-$u rc=$rc ${reason:+($reason)}"
  tail -3 "$UNIT_LOG_DIR/$u.log" 2>/dev/null | sed 's/^/    | /'
  return $rc
}

FINAL=0
if [ "$MODE" = close ]; then
  run_step "regime-v4-fetch-close-$TS" "$MEM_FETCH" fetch "$PY" -u -m quantmind.v2.regime_v4.ext_data \
    --series index_daily repo_daily shibor new_share --start "$FETCH_S" --end "$FETCH_E"
  FRC=$?
  if [ "$FRC" -ne 0 ]; then
    say "fetch failed rc=$FRC: no labels built (ext_data writes no snapshot on failure)"; FINAL=$FRC
  else
    for D in "${DAYS[@]}"; do
      run_step "regime-v4-$(echo "$D" | tr -d -)-$TS" "$MEM_BUILD" "build $D" "$PY" -u -m quantmind.v2.regime_v4.build --as-of "$D"
      RC=$?
      if [ "$RC" -ne 0 ]; then say "$D: build failed rc=$RC; stop here (later days not run)"; FINAL=$RC; break; fi
    done
  fi
  [ "$FINAL" = 0 ] && [ -n "$NOTREADY" ] && FINAL=3
else
  run_step "regime-v4-fetch-premarket-$TS" "$MEM_FETCH" fetch "$PY" -u -m quantmind.v2.regime_v4.ext_data \
    --series index_global fx_daily --start "$FETCH_S" --end "$FETCH_E"
  FRC=$?
  if [ "$FRC" -ne 0 ]; then
    say "fetch failed rc=$FRC: no overlay built"; FINAL=$FRC
  else
    run_step "regime-v4-overlay-$(echo "$OVERLAY" | tr -d -)-$TS" "$MEM_BUILD" "overlay $OVERLAY" "$PY" -u -m quantmind.v2.regime_v4.build --overlay-for "$OVERLAY"
    FINAL=$?
  fi
fi

# ---- 运行清单（只新建、不覆盖）
MAN=$(cd "$REPO" && REC=$REC OUT_DIR=$OUT_DIR TS=$TS MODE=$MODE ARGS="$ORIG_ARGS" FINAL=$FINAL STARTED_AT=$STARTED_AT NOW_BJ=$NOW_BJ \
      LAST_BUILT=$LAST_BUILT LAST_DONE=$LAST_DONE FETCH_S=$FETCH_S FETCH_E=$FETCH_E NOTREADY="$NOTREADY" UNIT_LOG_DIR=$UNIT_LOG_DIR "$PY" - <<'EOF'
import json, os, subprocess, time
from pathlib import Path
e = os.environ
def git(*a):
    try:
        return subprocess.run(["git", *a], capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:  # noqa: BLE001
        return None
steps = []
for line in Path(e["REC"]).read_text(encoding="utf-8").splitlines():
    step, unit, rc, reason = (line.split("\t") + [""] * 4)[:4]
    steps.append({"step": step, "unit": f"qm-{unit}", "rc": int(rc), "reason": reason or None, "unit_log": f"{e['UNIT_LOG_DIR']}/{unit}.log"})
man = {"kind": f"regime_v4_daily {e['MODE']}", "started_at": e["STARTED_AT"], "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
       "now_bj": e["NOW_BJ"], "args": e["ARGS"], "last_built_before": e["LAST_BUILT"], "last_production_done": e["LAST_DONE"],
       "fetch_window": [e["FETCH_S"], e["FETCH_E"]], "not_ready": e["NOTREADY"] or None, "git_head": git("rev-parse", "HEAD"),
       "git_dirty": bool(git("status", "--porcelain", "--untracked-files=no")), "rc": int(e["FINAL"]), "steps": steps,
       "shadow": True, "status": "影子运行 · 待验证（不进线上计划）"}
d = Path(e["OUT_DIR"]) / "_runs"
d.mkdir(parents=True, exist_ok=True)
for i in range(1000):
    q = d / (f"daily_{e['MODE']}_{e['TS']}.json" if i == 0 else f"daily_{e['MODE']}_{e['TS']}-{i}.json")
    try:
        with open(q, "x", encoding="utf-8") as f:
            f.write(json.dumps(man, ensure_ascii=False, indent=1) + "\n")
        print(q)
        break
    except FileExistsError:
        continue
EOF
)
say "run manifest: $MAN"
say "finished rc=$FINAL"
exit "$FINAL"
