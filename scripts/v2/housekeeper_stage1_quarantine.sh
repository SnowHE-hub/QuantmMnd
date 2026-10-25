#!/bin/bash
# housekeeper_stage1_quarantine.sh  --  STAGE 1 of docs/v2/storage_cleanup_plan.md (T0.4)
#
# MOVES (never deletes) cleanup candidates into  data/_quarantine_v2_20261025/  keeping their relative paths.
# Same filesystem => plain rename: instant, reversible, frees NO space (space is freed only in stage 2, by the owner).
# DEFAULT IS A DRY RUN.  Flags:
#   --apply            really move
#   --with-a158-parts  also move data/gpu_v1/panel/_a158_parts (5.9 GB, needs owner OK; see plan section 3.5)
#   --with-deferred    also try events snapshots dated 20261021/22 and qlib_cn_daily_fwd_20261021/22
#                      (every item is skipped automatically while any symlink still points at it)
#   --restore          move everything in the manifest back (never overwrites)
# Guards per item: (1) protected-path list, (2) never the latest snapshot of an events table,
#                  (3) skip if ANY symlink on the scanned trees resolves to it or into it (one full scan up front;
#                      the run aborts if the scan fails), (4) skip if a process has it open (lsof timeout = in use),
#                  (5) never overwrite an existing target.  Any failed mkdir / mv is counted and the run exits 1.
# Judge T0.4 rework (10-25): the frozen generation lake/events/*_20261009.parquet is read BY NAME by the daily run
# (T-036 make_fwd_root.py globs *_20261009.parquet; T-030 build_daily_events.py EV_END="20261009") -> protected;
# suspend_d_20261020 is hard-coded by T-036/overlap_rootcause/a158_extra_rows_market.py -> protected;
# symlink scan widened (10-21 leftovers under t030_scratch/evcf_* point at *_20261009).
set -u
ROOT=/home/lenovo/projects/quantmind/data
Q=$ROOT/_quarantine_v2_20261025
LOG=$Q/MANIFEST_stage1.tsv
SCAN_TREES="/home/lenovo/projects /home/lenovo/qm_fwd_root /home/lenovo/t030_scratch /home/lenovo/c3_scratch /home/lenovo/tmp"
APPLY=0; WITH_A158=0; WITH_DEFERRED=0; RESTORE=0
for a in "$@"; do
  case "$a" in
    --apply) APPLY=1 ;;
    --with-a158-parts) WITH_A158=1 ;;
    --with-deferred) WITH_DEFERRED=1 ;;
    --restore) RESTORE=1 ;;
    *) echo "unknown arg: $a"; exit 2 ;;
  esac
done
if [ "$RESTORE" = 1 ]; then   # move everything listed in the manifest back to its original place (never overwrites)
  [ -f "$LOG" ] || { echo "no manifest: $LOG"; exit 1; }
  tail -n +2 "$LOG" | cut -f2 | tac | while read -r rel; do
    if [ -e "$Q/$rel" ] && [ ! -e "$ROOT/$rel" ]; then
      mkdir -p "$(dirname "$ROOT/$rel")" && mv -n -- "$Q/$rel" "$ROOT/$rel" && echo "restored $rel"
    else echo "skip (nothing to restore or target exists) $rel"; fi
  done
  exit 0
fi

for c in lsof fuser timeout find python3 du; do   # fail closed: every guard needs its tool
  command -v "$c" >/dev/null 2>&1 || { echo "ABORT: required command '$c' not found"; exit 3; }
done
[ "$APPLY" = 1 ] && echo "### APPLY MODE: moving into $Q" || echo "### DRY RUN (nothing is changed). Re-run with --apply to move."

# one full symlink scan: "<link path>\t<fully resolved target>" for every symlink on the scanned trees
LINKS=$(mktemp)
trap 'rm -f "$LINKS" "$LINKS.raw"' EXIT
existing=""; for t in $SCAN_TREES; do [ -d "$t" ] && existing="$existing $t"; done
# shellcheck disable=SC2086
if ! find $existing -xdev \( -name node_modules -o -name .git -o -name site-packages \) -prune -o -type l -print0 > "$LINKS.raw"; then
  echo "ABORT: symlink scan failed (find rc != 0); refusing to move anything"; exit 3
fi
python3 - "$LINKS.raw" > "$LINKS" <<'PY' || { echo "ABORT: symlink resolution failed"; exit 3; }
import os, sys
for p in open(sys.argv[1], "rb").read().split(b"\0"):
    if p:
        p = p.decode("utf-8", "surrogateescape")
        print(f"{p}\t{os.path.realpath(p)}")
PY
echo "### symlink scan: $(wc -l < "$LINKS") links under$existing"

TOT_BYTES=0; N_OK=0; N_SKIP=0; N_FAIL=0

protected() {  # return 0 if rel path must never be moved
  local rel="$1" base d
  base=$(basename "$rel"); d=$(dirname "$rel")
  [ "$d" = "lake" ] && [[ "$base" == *.parquet ]] && return 0          # current lake tables
  [[ "$rel" == lake/events/*_20261009.parquet ]] && return 0           # frozen generation, read by name by the daily run
  [[ "$rel" == lake/events/suspend_d_20261020.parquet ]] && return 0   # hard-coded by a T-036 evidence script
  [[ "$rel" == lake/events/_parts* ]] && return 0
  [[ "$rel" == lake/events_purchased* ]] && return 0
  [[ "$rel" == lake/text* ]] && return 0
  [[ "$rel" == raw/alpha_prices_panel_v6* ]] && return 0
  [[ "$rel" == line_a_v2/p4/t054_* ]] && return 0
  [[ "$rel" == line_a_v2/eval/* ]] && return 0
  [[ "$rel" == line_a_v2/p4/x4_v22* ]] && return 0
  [[ "$rel" == line_a_v2/p4/x4_v2/macbert_multilabel_g2* ]] && return 0
  [[ "$rel" == gpu_v1/model* || "$rel" == gpu_v1/preds* || "$rel" == gpu_v1/runs* || "$rel" == gpu_v1/forward_models* || "$rel" == gpu_v1/seq* ]] && return 0
  [[ "$rel" == gpu_v1/panel/a158* || "$rel" == gpu_v1/panel/base* || "$rel" == gpu_v1/panel/sh* || "$rel" == gpu_v1/panel/fnd* || "$rel" == gpu_v1/panel/sector* || "$rel" == gpu_v1/panel/event* ]] && return 0
  [[ "$rel" == qlib_cn_daily_v6* || "$rel" == qlib_cn_daily ]] && return 0
  [[ "$rel" == lake/_backup_20261010* || "$rel" == lake/_backup_20261019* || "$rel" == lake/_backup_2026102[234]* ]] && return 0
  [[ "$rel" == lake/_backup_20261020/daily_basic.parquet ]] && return 0
  [[ "$rel" == lake/_backup_20261021/balancesheet.parquet || "$rel" == lake/_backup_20261021/cashflow.parquet || "$rel" == lake/_backup_20261021/fina_indicator_full.parquet || "$rel" == lake/_backup_20261021/income.parquet ]] && return 0
  return 1
}

latest_event() {  # rel like lake/events/moneyflow_20261020.parquet -> 0 if it is the newest snapshot of its table
  local rel="$1" base t newest
  [[ "$rel" == lake/events/*.parquet ]] || return 1
  base=$(basename "$rel" .parquet); t=${base%_*}
  newest=$(ls "$ROOT"/lake/events/${t}_2[0-9][0-9][0-9][0-9][0-9][0-9][0-9].parquet 2>/dev/null | sort | tail -1)
  [ "$ROOT/$rel" = "$newest" ]
}

linked() {  # 0 if some symlink (outside the candidate itself) resolves to the candidate or into it
  local abs
  abs=$(python3 -c "import os,sys; print(os.path.realpath(sys.argv[1]))" "$ROOT/$1")
  awk -F'\t' -v t="$abs" '($2 == t || index($2, t "/") == 1) && index($1, t "/") != 1 { found = 1; print "    linked from " $1; exit } END { exit !found }' "$LINKS"
}

in_use() {  # fail closed: an lsof timeout counts as "in use"
  local p="$1" out rc
  if [ -d "$p" ]; then
    out=$(timeout 120 lsof -t +D "$p" 2>/dev/null); rc=$?
    [ $rc -eq 124 ] && { echo "    lsof timed out"; return 0; }
    [ -n "$out" ]
  else fuser -s "$p" 2>/dev/null; fi
}

mv_rel() {  # $1 = path relative to $ROOT
  local rel="$1" src="$ROOT/$1" size
  if [ ! -e "$src" ] && [ ! -L "$src" ]; then echo "  skip (missing)        $rel"; N_SKIP=$((N_SKIP+1)); return 0; fi
  if [ -L "$src" ]; then echo "  skip (is symlink)     $rel"; N_SKIP=$((N_SKIP+1)); return 0; fi
  if protected "$rel"; then echo "  REFUSE (protected)    $rel"; N_SKIP=$((N_SKIP+1)); return 0; fi
  if latest_event "$rel"; then echo "  REFUSE (latest event) $rel"; N_SKIP=$((N_SKIP+1)); return 0; fi
  if linked "$rel"; then echo "  skip (symlink target) $rel"; N_SKIP=$((N_SKIP+1)); return 0; fi
  if in_use "$src"; then echo "  skip (open by a process) $rel"; N_SKIP=$((N_SKIP+1)); return 0; fi
  size=$(du -sb "$src" | cut -f1)
  if [ -e "$Q/$rel" ]; then echo "  skip (target exists)  $rel"; N_SKIP=$((N_SKIP+1)); return 0; fi
  if [ "$APPLY" = 1 ]; then
    if ! mkdir -p "$Q/$(dirname "$rel")"; then echo "  FAILED mkdir for $rel"; N_FAIL=$((N_FAIL+1)); return 0; fi
    if mv -n -- "$src" "$Q/$rel" && [ -e "$Q/$rel" ] && [ ! -e "$src" ]; then
      printf '%s\t%s\t%s\t%s\n' "$(date +%FT%T)" "$rel" "$size" "$(stat -c %y "$Q/$rel" | cut -c1-19)" >> "$LOG"
      echo "  moved  $(awk -v b=$size 'BEGIN{printf "%9.1f MB", b/1e6}')  $rel"
    else echo "  FAILED mv $rel"; N_FAIL=$((N_FAIL+1)); return 0; fi
  else
    echo "  would move $(awk -v b=$size 'BEGIN{printf "%9.1f MB", b/1e6}')  $rel"
  fi
  TOT_BYTES=$((TOT_BYTES+size)); N_OK=$((N_OK+1))
}

section_total() { echo "  -- running total: $(awk -v b=$TOT_BYTES 'BEGIN{printf "%.3f GB", b/1e9}') in $N_OK items ($N_SKIP skipped, $N_FAIL failed)"; }

if [ "$APPLY" = 1 ]; then mkdir -p "$Q" || { echo "ABORT: cannot create $Q"; exit 3; }; [ -e "$LOG" ] || printf 'timestamp\trel_path\tbytes\tmtime\n' > "$LOG"; fi

echo "[A] events: older snapshots dated 20261020 that are logically reconstructible from the latest snapshot (.manifest.json files stay in place; the frozen 20261009 generation and suspend_d stay)"
for t in moneyflow stk_limit top_inst top_list block_trade forecast express share_float repurchase pledge_stat index_weight; do
  mv_rel "lake/events/${t}_20261020.parquet"
done
echo "[A2] pledge_stat 20261021/22 (byte-identical to the latest, no forward root links them; Judge T0.4 approved)"
for d in 20261021 20261022; do mv_rel "lake/events/pledge_stat_${d}.parquet"; done
section_total

echo "[B] lake backups beyond retention (keep last 3 + anchors referenced by evidence scripts)"
mv_rel lake/_backup_20261011
# _backup_20261021: its 4 fundamentals files are the byte-exact inputs pinned (sha256) by run manifests of 7 daily runs (10-12..10-20): they stay (45 MB)
for f in adj_factor daily daily_basic fina_indicator index_daily margin north_bound; do mv_rel "lake/_backup_20261021/${f}.parquet"; done
for f in adj_factor daily index_daily margin north_bound; do mv_rel "lake/_backup_20261020/${f}.parquet"; done   # daily_basic.parquet stays (T-039 build_fnd_pit.py FROZEN_DB)
section_total

echo "[C] forward qlib / price-panel leftovers whose forward root is already gone"
mv_rel qlib_cn_daily_fwd_20261020
mv_rel _quarantine_20261022_qlib_fwd_g1_selection
mv_rel bakeoff/ticker_qsym_map_fwd_20261020.json
for d in 20261020 20261021 20261022; do mv_rel "raw/alpha_prices_panel_${d}.parquet"; done      # v5 dated copies: no reader, rebuildable by build_price_panels.py
section_total

echo "[D] superseded x4 classifier artefacts (active = x4_v22, rollback = x4_v2/macbert_multilabel_g2, both protected)"
mv_rel line_a_v2/p4/x4_v2/macbert_multilabel_v1
mv_rel line_a_v2/p4/x4_v21/macbert_multilabel_v21
mv_rel line_a_v2/p4/x4_v1_draft
section_total

if [ "$WITH_A158" = 1 ]; then
  echo "[E] gpu_v1 a158 build checkpoints (row count identical to final monthly a158 panels: 9,133,518)"
  mv_rel gpu_v1/panel/_a158_parts
  section_total
fi

if [ "$WITH_DEFERRED" = 1 ]; then
  echo "[F] deferred: snapshots dated 20261021/22 and qlib fwd dirs (skipped automatically while any symlink links to them)"
  for t in moneyflow stk_limit top_inst top_list block_trade forecast express suspend_d index_weight namechange; do
    for d in 20261021 20261022; do mv_rel "lake/events/${t}_${d}.parquet"; done
  done
  mv_rel lake/events/share_float_20261022.parquet
  for d in 20261021 20261022; do mv_rel "qlib_cn_daily_fwd_${d}"; mv_rel "bakeoff/ticker_qsym_map_fwd_${d}.json"; done
  section_total
fi

echo "### DONE. $( [ "$APPLY" = 1 ] && echo moved || echo 'would move' ): $(awk -v b=$TOT_BYTES 'BEGIN{printf "%.3f GB", b/1e9}') in $N_OK items; skipped/refused: $N_SKIP; FAILED: $N_FAIL"
[ "$APPLY" = 1 ] && echo "Manifest: $LOG    Restore: bash $0 --restore"
[ "$N_FAIL" -eq 0 ] || exit 1
exit 0
