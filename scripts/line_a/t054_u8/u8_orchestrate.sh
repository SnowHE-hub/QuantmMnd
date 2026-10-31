#!/bin/bash
# U8 编排（Windows 侧 Git Bash）：U8-noMTP → U8 → S5ctl，一组一组跑；每组开跑前等显卡空闲
export MSYS_NO_PATHCONV=1
LOG=/d/LocalLLM/models/t054_u8/orchestrate.log
log() { echo "$(date '+%F %T') $*" | tee -a $LOG; }
gpu_wait() {
  while :; do
    # Windows 桌面（dwm / explorer）常驻约 0.6 GB 显存，也出现在 compute-apps 里，不算占用；
    # WSL 里的 CUDA 进程不出现在 Windows 的列表里，所以用显存总量判断：< 1200 MiB 且没有 llama-server 才算空闲
    m=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | tr -d ' \r')
    ls=$(tasklist /FI "IMAGENAME eq llama-server.exe" /NH | grep -ci llama-server)
    [ "$ls" -eq 0 ] && [ "$m" -lt 1200 ] && break
    log "gpu busy (llama-server=$ls mem=${m}MiB), waiting"; sleep 60
  done
}
stop_srv() { powershell.exe -NoProfile -Command "Get-Process llama-server -ErrorAction SilentlyContinue | Stop-Process -Confirm:\$false" ; sleep 5; }
start_srv() {  # $1 mtp|nomtp  $2 n_max  $3 log
  powershell.exe -NoProfile -Command "Start-Process -FilePath cmd.exe -ArgumentList '/c','D:\LocalLLM\run_server_u8.bat','$1','$2','$3' -WindowStyle Hidden"
  for i in $(seq 1 90); do curl -s -m 3 http://127.0.0.1:8093/health | grep -q ok && return 0; sleep 2; done
  return 1
}
run_unit() {  # $1 unit name, rest = command
  local u=$1; shift
  wsl -e bash /home/lenovo/c3_scratch/capped.sh $u 2G "$@"
  until wsl -e bash -lc "test -f /home/lenovo/t030_scratch/logs/capped/$u.rc"; do sleep 30; done
  wsl -e bash -lc "cat /home/lenovo/t030_scratch/logs/capped/$u.rc"
}
stop_srv
for spec in "U8noMTP nomtp 0 qwen3.5-9b-unsloth-q4km" "U8 mtp 2 qwen3.5-9b-unsloth-q4km-mtp2"; do
  set -- $spec
  gpu_wait
  log "start server $1 ($2 $3)"
  start_srv $2 $3 "D:\\LocalLLM\\models\\t054_u8\\server_$1.log" || { log "server $1 not healthy"; exit 4; }
  rc=$(run_unit u8_$1 bash /home/lenovo/c3_scratch/u8/run_arm.sh $1 curl http://127.0.0.1:8093/v1/chat/completions $4)
  log "$1 rc=$rc"
  stop_srv
done
gpu_wait
log "start S5ctl (heavy_run)"
wsl -e bash /home/lenovo/c3_scratch/heavy_run.sh u8_S5ctl 4G bash /home/lenovo/c3_scratch/u8/s5ctl.sh >> $LOG 2>&1
log "S5ctl done rc=$?"
log "all done"
