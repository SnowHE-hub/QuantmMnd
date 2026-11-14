#!/bin/bash
# V2 每日增量软步骤（D3a）：pillars-v4 特征 / 评分 + regime-v3 延长 + 当日清单。说明见 docs/v2/daily_v2.md。
# 用法：
#   bash scripts/v2/daily_v2.sh                       # 补缺口：最后已建日期之后 → 生产最后 done 日期之间的每个交易日
#   bash scripts/v2/daily_v2.sh --as-of 2026-10-30 [--wait-minutes 120]
#   bash scripts/v2/daily_v2.sh --from 2026-10-27 --to 2026-10-30     # 指定范围，按顺序
#   附加：--allow-failed-days（生产 FAILED / 没完成、但之后已有 done 的日子，用 build_pillars.py --as-of 单独补特征与评分）
#         --dry-run（只打印计划，不起单元、不写清单）  --mem 4G（单元内存上限，缺省 QM_DAILY_MEM 或 4G）
# 规则：
# - 每个日期单独起一个受限单元（scripts/v2/run_unit.sh：全局重任务锁、等可用内存、轮询 is-active、OOM → 137），多天不在同一进程里累积内存；
# - 单实例：flock -n，已有实例在跑时退出码 75 并写明；
# - 生产 FAILED 的日子显式报告，写进运行清单 data/line_a_v2/v2/daily/_runs/run_<时间>.json 的 production_status，
#   并在 data/line_a_v2/v2/daily/<D>/production_status_<时间>.json 留记录；不静默跳过；
# - 不读写生产目录；只读 cron.log / status 判断生产是否完成。
# 退出码：0 成功或无事可做；1 有日期的步骤失败（看当日清单）；2 用法 / 计划错误；3 生产未完成、该日没执行；
#   4 范围里有生产 FAILED / 没完成的日子被跳过（已报告）；75 已有实例在跑；
#   120 / 121 / 124 / 125 / 128 / 137：run_unit.sh 的锁超时 / 内存不足 / 超时 / 单元起不来 / 无 rc / OOM（遇到就停在那一天）。
set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=${QM_PY:-/home/lenovo/miniforge3/envs/qm-gpu/bin/python}
LOG_DIR=${QM_PROD_LOG_DIR:-/home/lenovo/t030_scratch/logs/daily}
LOCK_DIR=${QM_LOCK_DIR:-/home/lenovo/t030_scratch/locks}
RUN_UNIT=${QM_RUN_UNIT:-$REPO/scripts/v2/run_unit.sh}
UNIT_LOG_DIR=${QM_UNIT_LOG_DIR:-/home/lenovo/t030_scratch/logs/capped}
MEM=${QM_DAILY_MEM:-4G}
NEED_MB=${QM_DAILY_NEED_MB:-}
MEM_WAIT=${QM_DAILY_MEM_WAIT_SEC:-3600}
LOCK_WAIT=${QM_DAILY_LOCK_WAIT_SEC:-3600}
TIMEOUT=${QM_DAILY_TIMEOUT_SEC:-2700}
TS=${QM_RUN_TS:-$(date +%Y%m%dT%H%M%S)}   # QM_RUN_TS 只给测试用（固定时间戳，检查同名不覆盖）
ORIG_ARGS="$*"

say() { echo "$(date '+%F %T') daily_v2 $*"; }
die_usage() { say "usage error: $*"; exit 2; }

MODE=gap; AS_OF=""; D1=""; D2=""; WAIT=0; ALLOW=0; DRY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --as-of) AS_OF=${2:-}; MODE=asof; shift 2 || die_usage "--as-of needs a date";;
    --from) D1=${2:-}; shift 2 || die_usage "--from needs a date";;
    --to) D2=${2:-}; shift 2 || die_usage "--to needs a date";;
    --wait-minutes) WAIT=${2:-}; shift 2 || die_usage "--wait-minutes needs a number";;
    --allow-failed-days) ALLOW=1; shift;;
    --dry-run) DRY=1; shift;;
    --mem) MEM=${2:-}; shift 2 || die_usage "--mem needs a value";;
    -h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0;;
    *) die_usage "unknown argument $1";;
  esac
done
if [ -n "$D1" ] || [ -n "$D2" ]; then
  [ "$MODE" = asof ] && die_usage "--as-of and --from/--to are mutually exclusive"
  [ -n "$D1" ] || die_usage "--to needs --from"
  MODE=range
fi
[ "$WAIT" = 0 ] || [ "$MODE" = asof ] || die_usage "--wait-minutes only works with --as-of"
case "$WAIT" in ''|*[!0-9.]*) die_usage "--wait-minutes must be a number";; esac
for d in "$AS_OF" "$D1" "$D2"; do
  [ -z "$d" ] || [[ "$d" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || die_usage "bad date '$d' (YYYY-MM-DD)"
done

# ---- 单实例
mkdir -p "$LOCK_DIR" || { say "cannot create lock dir $LOCK_DIR"; exit 2; }
exec 7>>"$LOCK_DIR/daily_v2.lock"
if ! flock -n 7; then
  say "another daily_v2.sh instance is running ($(cat "$LOCK_DIR/daily_v2.pid" 2>/dev/null || echo 'pid unknown')); exit 75 without doing anything"
  exit 75
fi
echo "pid $$ started $(date '+%F %T') args: $ORIG_ARGS" > "$LOCK_DIR/daily_v2.pid"

# ---- 计划（小进程：只读日历、cron.log / status、产物目录里的文件名）
PLAN=$(cd "$REPO" && MODE=$MODE AS_OF=$AS_OF D1=$D1 D2=${D2:-$D1} WAIT=$WAIT LOG_DIR=$LOG_DIR \
       PYTHONPATH=. CUDA_VISIBLE_DEVICES= "$PY" - <<'EOF'
import os, re, sys
from pathlib import Path
import pandas as pd
from quantmind.v2 import regime as rg
from quantmind.v2.pillars.common import OUT, Calendar, load_cfg
from quantmind.v2.pillars.daily import production_done, wait_for_production
from quantmind.v2.pillars.features import features_dir
from quantmind.v2.pillars.score import scores_dir

def out(*a):
    print("\t".join(str(x) for x in a), flush=True)

mode, log_dir = os.environ["MODE"], Path(os.environ["LOG_DIR"])
tdf = os.environ.get("QM_V2_TRADE_DAYS")          # 测试用：每行一个交易日
cal = Calendar(pd.DatetimeIndex(Path(tdf).read_text().split())) if tdf else Calendar.load()
cron = (log_dir / "cron.log").read_text(encoding="utf-8", errors="ignore") if (log_dir / "cron.log").exists() else ""
done = {pd.Timestamp(m) for m in re.findall(r" done (\d{4}-\d{2}-\d{2})\s*$", cron, re.M)}
for st in log_dir.glob("[0-9]" * 8 + "/status"):
    if re.search(r"^ALL DONE", st.read_text(encoding="utf-8", errors="ignore"), re.M):
        done.add(pd.Timestamp(st.parent.name))
failed = {pd.Timestamp(m) for m in re.findall(r" FAILED (\d{4}-\d{2}-\d{2})\b", cron)}
last_done = max(done) if done else None

cfg = load_cfg()
fdir, sdir, rdir = features_dir(cfg["rule_version"]), scores_dir(cfg["rule_version"]), rg.out_dir(rg.load_cfg())
def built(d):
    ds = str(d.date())
    return (fdir / f"{ds}.parquet").exists() and (sdir / f"{ds}.parquet").exists() and (rdir / f"regime_{ds}.parquet").exists()
cands = {pd.Timestamp(p.stem) for p in fdir.glob("2*.parquet") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)}
cands |= {pd.Timestamp(p.stem[7:]) for p in rdir.glob("regime_2*.parquet") if re.fullmatch(r"regime_\d{4}-\d{2}-\d{2}", p.stem)}
last_built = max((d for d in cands if built(d)), default=None)

def status(d):
    if production_done(d, log_dir):
        return "done"
    later = last_done is not None and d < last_done          # 生产已经往后走了：这一天不会再自己变成 done
    if d in failed:
        return "FAILED" if later else "pending_FAILED"
    return "not_done" if later else "pending"

fmt = lambda d: str(d.date()) if d is not None else "-"
out("OUT", OUT)
out("LAST_BUILT", fmt(last_built))
out("LAST_DONE", fmt(last_done))
if mode == "gap":
    if last_built is None:
        out("ERR", f"no fully built day (features + scores + regime_<D>) under {OUT}; run once with --from <first day>")
        sys.exit(2)
    if last_done is None:
        out("MSG", f"no production 'done' marker in {log_dir}; nothing to do")
        out("NOTHING", 3)
        sys.exit(0)
    days = list(cal.between(last_built + pd.Timedelta(days=1), last_done))
    if not days:
        out("MSG", f"up to date: last built {fmt(last_built)} >= last production done {fmt(last_done)}")
        out("NOTHING", 0)
        sys.exit(0)
elif mode == "asof":
    d = pd.Timestamp(os.environ["AS_OF"])
    if not cal.is_open(d):
        out("MSG", f"{d.date()} is not a trading day; nothing to do")
        out("NOTHING", 0)
        sys.exit(0)
    w = float(os.environ.get("WAIT") or 0)
    if w > 0 and not production_done(d, log_dir):
        print(f"MSG\twaiting up to {w:g} min for production run of {d.date()}", flush=True)
        wait_for_production(d, w, log_dir)
    days = [d]
else:
    days = list(cal.between(os.environ["D1"], os.environ["D2"]))
    if not days:
        out("MSG", f"no trading day in {os.environ['D1']} .. {os.environ['D2']}; nothing to do")
        out("NOTHING", 0)
        sys.exit(0)
for d in days:
    out("DAY", d.date(), status(d), "built" if built(d) else "-")
EOF
)
PRC=$?
OUT=""; LAST_BUILT="-"; LAST_DONE="-"; NOTHING=""; DAYS=(); DSTAT=()
while IFS=$'\t' read -r k a b c; do
  case "$k" in
    OUT) OUT=$a;; LAST_BUILT) LAST_BUILT=$a;; LAST_DONE) LAST_DONE=$a;;
    MSG) say "$a";; ERR) say "plan error: $a";; NOTHING) NOTHING=$a;;
    DAY) DAYS+=("$a"); DSTAT+=("$b"); say "plan $a production=$b products=$c";;
  esac
done <<< "$PLAN"
if [ "$PRC" -ne 0 ] || [ -z "$OUT" ]; then
  say "planning failed (rc $PRC); nothing run"
  exit 2
fi
say "mode=$MODE last_built=$LAST_BUILT last_production_done=$LAST_DONE days=${#DAYS[@]} mem=$MEM"
if [ -n "$NOTHING" ]; then exit "$NOTHING"; fi
if [ "$DRY" = 1 ]; then say "dry run: no unit started, nothing written"; exit 0; fi

# ---- 逐日执行：每天一个单元
REC=$(mktemp)
trap 'rm -f "$REC"' EXIT
STARTED_AT=$(date '+%Y-%m-%dT%H:%M:%S%z')
FINAL=""; STEP_FAIL=0; SKIPPED=0; STOP_RC=""
PYENV=(env PYTHONPATH=. CUDA_VISIBLE_DEVICES= PYTHONUNBUFFERED=1 PYTHONWARNINGS=ignore::FutureWarning TRANSFORMERS_VERBOSITY=error)
unit_args() { local a=(--mem "$MEM" --mem-wait-sec "$MEM_WAIT" --lock-wait-sec "$LOCK_WAIT" --timeout-sec "$TIMEOUT" --cwd "$REPO"); [ -n "$NEED_MB" ] && a+=(--need-mb "$NEED_MB"); printf '%s\n' "${a[@]}"; }
mapfile -t UARGS < <(unit_args)

for i in "${!DAYS[@]}"; do
  D=${DAYS[$i]}; S=${DSTAT[$i]}; DC=${D//-/}
  case "$S" in
    done)
      U="v2-daily-$DC-$TS"
      say "$D: production done -> unit qm-$U (quantmind.v2.pillars.daily --as-of $D)"
      bash "$RUN_UNIT" "${UARGS[@]}" "$U" -- "${PYENV[@]}" "$PY" -u -m quantmind.v2.pillars.daily --as-of "$D"
      RC=$?; ACTION=daily;;
    FAILED|not_done)
      if [ "$ALLOW" = 1 ]; then
        U="v2-daily-bp-$DC-$TS"
        say "$D: production $S (later days are done) -> --allow-failed-days: unit qm-$U (build_pillars.py --as-of $D; 事后补算)"
        bash "$RUN_UNIT" "${UARGS[@]}" "$U" -- "${PYENV[@]}" "$PY" -u scripts/v2/build_pillars.py --as-of "$D"
        RC=$?; ACTION=build_pillars_after_production_failure
      else
        U="-"; RC=4; ACTION=skipped_production_$S; SKIPPED=1
        say "WARNING $D: production run is $S (cron.log has no 'done $D' but later days are done) -> SKIPPED, nothing built for $D."
        say "  see docs/v2/daily_v2.md §生产失败日; to backfill after checking: daily_v2.sh --from $D --to $D --allow-failed-days"
      fi;;
    *)
      U="-"; RC=3; ACTION=stopped_production_not_done
      say "$D: production run not done yet ($S); stop here (this and later days not run)";;
  esac
  REASON=""; [ "$U" != "-" ] && REASON=$(sed -n 's/^reason=//p' "$UNIT_LOG_DIR/$U.result" 2>/dev/null)
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$D" "$S" "$ACTION" "$U" "$RC" "$REASON" >> "$REC"
  if [ "$U" != "-" ]; then
    say "$D: unit qm-$U rc=$RC ${REASON:+($REASON)}"
    tail -3 "$UNIT_LOG_DIR/$U.log" 2>/dev/null | sed 's/^/    | /'
  fi
  case "$RC" in
    0) ;;
    1) STEP_FAIL=1;;                       # 某步失败（如旧日期冲突）：已记在当日清单，接着跑后面的日子
    4) ;;
    3) STOP_RC=3; break;;
    *) STOP_RC=$RC; say "$D: runner/unit failure rc=$RC; stop here (later days not run)"; break;;
  esac
done
if [ -n "$STOP_RC" ] && [ "$STOP_RC" != 3 ]; then FINAL=$STOP_RC
elif [ "$STEP_FAIL" = 1 ]; then FINAL=1
elif [ "$SKIPPED" = 1 ]; then FINAL=4
elif [ -n "$STOP_RC" ]; then FINAL=3
else FINAL=0; fi

# ---- 运行清单（每次调用一份）+ 生产没 done 的日子各留一条记录
MAN=$(cd "$REPO" && REC=$REC OUT=$OUT TS=$TS MODE=$MODE ARGS="$ORIG_ARGS" ALLOW=$ALLOW FINAL=$FINAL STARTED_AT=$STARTED_AT \
      LAST_BUILT=$LAST_BUILT LAST_DONE=$LAST_DONE LOG_DIR=$LOG_DIR UNIT_LOG_DIR=$UNIT_LOG_DIR MEM=$MEM "$PY" - <<'EOF'
import json, os, re, subprocess, time
from pathlib import Path
e = os.environ
def released_by(d):
    """生产事后放行的日子（status 里 ALL DONE ... RELEASED by <END>）：当晚暂缓，后来才建。production_status 仍是 done，靠这个字段区分。"""
    st = Path(e["LOG_DIR"]) / d.replace("-", "") / "status"
    m = re.search(r"^ALL DONE .*RELEASED by (\d{4}-\d{2}-\d{2})", st.read_text(encoding="utf-8", errors="ignore"), re.M) if st.exists() else None
    return m.group(1) if m else None
def git(*a):
    try:
        return subprocess.run(["git", *a], capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:  # noqa: BLE001
        return None
NOTE = {"FAILED": "生产当日 FAILED，事后补算", "not_done": "生产当日没有完成（无 done 标记），事后补算"}
days = []
for line in Path(e["REC"]).read_text(encoding="utf-8").splitlines():
    d, st, action, unit, rc, reason = (line.split("\t") + [""] * 6)[:6]
    rec = {"date": d, "production_status": st, "action": action, "unit": None if unit == "-" else f"qm-{unit}",
           "rc": int(rc), "reason": reason or None,
           "unit_log": None if unit == "-" else f"{e['UNIT_LOG_DIR']}/{unit}.log"}
    if st in NOTE:
        rec["note"] = NOTE[st] if action.startswith("build_pillars") else f"生产当日 {st}，没有补算（缺这一天）"
    if rb := released_by(d):
        rec["released_by"] = rb
        rec["note"] = f"生产当晚 HELD，{rb} 的运行放行后才建；晚建日，V2-A5-fwd 按特征清单判定（docs/v2/prereg/A5_fwd_released_days_addendum.md）"
    days.append(rec)
out = Path(e["OUT"]) / "daily"
man = {"kind": "daily_v2 run", "started_at": e["STARTED_AT"], "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
       "mode": e["MODE"], "args": e["ARGS"], "allow_failed_days": e["ALLOW"] == "1", "mem": e["MEM"],
       "last_built_before": None if e["LAST_BUILT"] == "-" else e["LAST_BUILT"],
       "last_production_done": None if e["LAST_DONE"] == "-" else e["LAST_DONE"],
       "production_log_dir": e["LOG_DIR"], "git_head": git("rev-parse", "HEAD"),
       "git_dirty": bool(git("status", "--porcelain", "--untracked-files=no")), "rc": int(e["FINAL"]), "days": days}
def write_new(d: Path, stem: str, obj: dict) -> Path:
    """只新建、不覆盖：同名已存在（同一秒的另一次运行或手工记录）就加序号 -1、-2 …（独占创建）。"""
    d.mkdir(parents=True, exist_ok=True)
    for i in range(1000):
        q = d / (f"{stem}.json" if i == 0 else f"{stem}-{i}.json")
        try:
            with open(q, "x", encoding="utf-8") as f:
                f.write(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")
            return q
        except FileExistsError:
            continue
    raise RuntimeError(f"cannot find a free name for {d / stem}")
p = write_new(out / "_runs", f"run_{e['TS']}", man)
print(p)
for r in days:
    if r["production_status"] != "done" or r.get("released_by"):
        print(write_new(out / r["date"], f"production_status_{e['TS']}", {**r, "run_manifest": str(p)}))
EOF
)
say "run manifest: $(echo "$MAN" | tr '\n' ' ')"
# 旁路（M1）：纸面账户的沪深 300 + 现金对照，以及 F3 分数留档。失败不影响本次 rc；测试（QM_V2_OUT）和 dry-run 不跑。
if [ "$DRY" = 0 ] && [ -z "${QM_V2_OUT:-}" ]; then
  PYTHONPATH="$REPO" PYTHONDONTWRITEBYTECODE=1 timeout 120 "$PY" "$REPO/scripts/v2/paper_control.py" || say "paper_control failed (soft)"
  PYTHONPATH="$REPO" PYTHONDONTWRITEBYTECODE=1 timeout 120 "$PY" "$REPO/scripts/v2/f3_manifest.py" || say "f3_manifest failed (soft)"
fi
# >>> 手机快照导出（APP-B6 起是正常提交，不再是补丁）：默认关。没有 QM_MOBILE_EXPORT=1、也没有开关文件时，下面只做一次不写任何东西的检查，
# 不起进程跑导出、不写日志；开关的判断只有 mobile_export.sh 一处。导出失败不影响本脚本的退出码
if [ "$DRY" = 0 ] && [ -z "${QM_V2_OUT:-}" ] && bash "$REPO/scripts/v2/mobile_export.sh" --enabled-check; then
  bash "$REPO/scripts/v2/mobile_export.sh" >> "${QM_MOBILE_EXPORT_LOG:-/home/lenovo/t030_scratch/logs/daily/mobile_export.log}" 2>&1 || true
fi
# <<< 手机快照导出
say "finished rc=$FINAL"
exit "$FINAL"
