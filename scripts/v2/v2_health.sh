#!/bin/bash
# 只读健康检查：看各后台任务最近一次结果。用法：wsl -d Ubuntu -- bash /home/lenovo/c3_scratch/v2_health.sh
export XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus
L=/home/lenovo/t030_scratch/logs/daily; D=/home/lenovo/projects/quantmind/data/line_a_v2/v2
echo "== 现在 $(date '+%F %a %H:%M %Z')；WSL 内存 $(free -m | awk '/Mem/{print $7"/"$2" MB 可用"}')；磁盘 $(df -h / | awk 'NR==2{print $4" 可用"}')"
echo "== 生产影子（00:30）最近 done：$(grep -oE ' done [0-9-]+$' $L/cron.log | tail -1)；最近一行：$(tail -1 $L/cron.log | cut -c1-120)"
grep -E 'FAILED|Traceback' $L/cron.log | tail -2
echo "== V2 每日增量（04:30/07:30）最近 3 行："; tail -3 $L/v2.log 2>/dev/null | cut -c1-160
echo "   已建日期：$(ls $D/daily | grep -E '^20' | tail -3 | tr '\n' ' ')"
echo "== 态势 v4（close 07:45/09:45，premarket 10:30）最近 4 行："; tail -4 $L/regime_v4.log 2>/dev/null | cut -c1-160
echo "   最新标签：$(ls $D/regime/regime-v4-2026-10-31/ | grep -E 'regime_v4_20.*parquet$' | tail -1)；最新叠加层：$(ls $D/regime/regime-v4-2026-10-31/ | grep -i overlay | tail -1)"
echo "== 早盘公告（11:50）最近 2 行："; tail -2 $L/premarket_ann.log 2>/dev/null | cut -c1-160
echo "== 失败的 qm 单元："; systemctl --user list-units 'qm-*' --state=failed --no-legend | cut -c1-80
echo "== 正在运行的 qm 单元："; systemctl --user list-units 'qm-*' --state=active --no-legend | cut -c1-80
echo "== 外部模型账本（U9/U16）："
python3 - <<'PY' 2>/dev/null
import json, glob, collections
c=collections.defaultdict(float); t=collections.defaultdict(int)
for p in glob.glob('/home/lenovo/projects/quantmind/data/line_a_v2/v2/llm_external/ledger/*.jsonl'):
    for ln in open(p):
        try: o=json.loads(ln)
        except Exception: continue
        if o.get('kind') not in (None,'call','settle'): continue
        prov=o.get('provider','?'); c[prov]+=float(o.get('cost_usd') or 0); t[prov]+=int(o.get('tokens') or (o.get('usage') or {}).get('total_tokens') or 0)
for k in sorted(set(c)|set(t)): print(f"   {k}: 费用 ${c[k]:.4f}，tokens {t[k]:,}")
PY
echo "== GPU：$(nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv,noheader 2>/dev/null)"
