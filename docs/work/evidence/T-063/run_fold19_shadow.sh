#!/bin/bash
# T-063 运行包装：训练前后记录环境与 GPU 服务状态、生产包与 crontab 的 sha256；训练经 heavy_run.sh（全局串行锁 + 内存上限）。
# 本脚本不停任何服务、不杀任何进程、不改 crontab。
# 用法：run_fold19_shadow.sh snap <before|after>     记录状态到 docs/work/evidence/T-063/state_<tag>.txt 等
#       run_fold19_shadow.sh train <单元名> [阶段]    例：train ens19-train all；续跑换一个单元名（日志不覆盖）
#       run_fold19_shadow.sh loop [起始序号]             退出码 75 时自动续跑（单元名 ens19-train-r<i>）
#       run_fold19_shadow.sh diff                      比较 before / after
set -u
REPO=/home/lenovo/projects/qm-t035-ens19
ROOT=/home/lenovo/projects/quantmind
EV=$REPO/docs/work/evidence/T-063
PY=/home/lenovo/miniforge3/envs/qm-gpu/bin/python
FM=$ROOT/data/gpu_v1/forward_models
mkdir -p "$EV"
case "$1" in
  snap)
    tag=$2
    {
      echo "== $tag $(date '+%F %T %Z') / Sydney $(TZ=Australia/Sydney date '+%F %T %Z')"
      echo "== nvidia-smi"; nvidia-smi --query-gpu=name,memory.used,memory.free,utilization.gpu --format=csv,noheader
      nvidia-smi --query-compute-apps=pid,name,used_memory --format=csv,noheader
      echo "== systemd user units qm-* / llama"
      XDG_RUNTIME_DIR=/run/user/1000 systemctl --user list-units --all --no-legend --plain 2>/dev/null | grep -E 'qm-|llama' || echo "(none)"
      echo "== processes llama / ollama"; ps -eo pid,etime,args | grep -i -E 'llama|ollama' | grep -v grep | cut -c1-200 || true
      echo "== WSL ollama loaded models"; curl -s -m 10 http://127.0.0.1:11434/api/ps || echo "(unreachable)"
      echo; echo "== Windows ollama loaded models"
      timeout 20 /mnt/c/Users/lenovo/AppData/Local/Programs/Ollama/ollama.exe ps 2>&1 | tr -d '\r' || echo "(unavailable)"
      echo "== memory"; free -m | head -2
      echo "== crontab sha256"; crontab -l | sha256sum
      echo "== production bundle manifests"; sha256sum "$FM/20d_fold18/manifest.json" "$FM/63d_fold8/manifest.json"
      echo "== registry listing sha256 (path size mtime)"
      for d in "$ROOT/data/registry" "$ROOT/models"; do
        [ -d "$d" ] && echo "$d $(find "$d" -type f -printf '%p %s %T@\n' | sort | sha256sum | cut -d' ' -f1) n=$(find "$d" -type f | wc -l)"
      done
      echo "== production worktree"; git -C /home/lenovo/projects/qm-t035 rev-parse HEAD; git -C /home/lenovo/projects/qm-t035 status --porcelain | sha256sum
    } > "$EV/state_$tag.txt" 2>&1
    (cd "$FM" && find 20d_fold18 63d_fold8 -type f | sort | xargs sha256sum) > "$EV/prod_bundles_$tag.sha256"
    cat "$EV/state_$tag.txt"; wc -l "$EV/prod_bundles_$tag.sha256"
    ;;
  train)
    name=$2; stage=${3:-all}
    bash /home/lenovo/c3_scratch/heavy_run.sh "$name" 6G "cd $REPO && export PYTHONPATH=. WRITE_MODE=parquet_only PYTHONDONTWRITEBYTECODE=1 && $PY docs/work/evidence/T-063/train_fold19_shadow.py $ROOT --stage $stage --evidence $EV"
    ;;
  loop)
    # 续跑循环（同 T-030 run_queue.sh 的做法）：退出码 75 = 内存守卫让路或 heavy_run 等待超时 → 等 4 分钟后换一个单元名重跑同一条命令，
    # 从台账 / checkpoint 续跑；其他非零退出码停下等人看。悉尼时间 23:15 之后或 00:00–05:00 不再发起新的尝试。
    i=${2:-1}; LOOPLOG=$EV/loop.log
    while [ "$i" -le 40 ]; do
      hm=$(TZ=Australia/Sydney date +%H%M)
      if [ "$hm" -ge 2315 ] || [ "$hm" -lt 0500 ]; then echo "$(date '+%F %T') stop: outside the allowed window" >> "$LOOPLOG"; exit 3; fi
      echo "$(date '+%F %T') attempt $i start" >> "$LOOPLOG"
      bash "$0" train "ens19-train-r$i" all; rc=$?
      echo "$(date '+%F %T') attempt $i rc=$rc" >> "$LOOPLOG"
      [ $rc -eq 0 ] && exit 0
      [ $rc -ne 75 ] && exit $rc
      i=$((i + 1)); sleep 240
    done
    exit 4
    ;;
  diff)
    echo "prod bundles before/after:"; cmp "$EV/prod_bundles_before.sha256" "$EV/prod_bundles_after.sha256" && echo IDENTICAL
    for k in "crontab sha256" "production bundle manifests" "registry listing"; do
      echo "-- $k"; grep -A2 "== $k" "$EV/state_before.txt" | sha256sum; grep -A2 "== $k" "$EV/state_after.txt" | sha256sum
    done
    ;;
esac
