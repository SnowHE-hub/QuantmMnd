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
echo "== U16 批跑（qm-u16-t054ext）：单元 $(systemctl --user is-active qm-u16-t054ext 2>/dev/null || true)"
U16_ACTIVE=$(systemctl --user is-active qm-u16-t054ext 2>/dev/null || true) python3 - <<'PY' 2>/dev/null
import json, os
O='/home/lenovo/projects/quantmind/data/line_a_v2/v2/u16_t054'
try: st=json.load(open(O+'/runner_state.json'))
except Exception: st={}
act=os.environ.get('U16_ACTIVE')=='active'
for a in ('RC','RG','RGX'):
    p=f'{O}/t054_{a}_holdout8/results.jsonl'
    rows=[json.loads(x) for x in open(p) if x.strip()] if os.path.exists(p) else []
    s=(st.get('arms') or {}).get(a)
    if s and s.get('stopped'): how='已停：'+s['stopped']
    elif s and act: how='在跑'
    elif s: how='没在跑（单元未运行、也没记停止原因：可能被杀或中断，要人工重起）'
    else: how='未启动'
    err=sum(str(r.get('status','')).startswith('error') for r in rows)
    print(f"   {a}: 已完成 {len(rows)} 案（出错 {err}）；{how}"[:220])
print(f"   进度更新于 {st.get('updated','—')}；STOP 文件{'有' if os.path.exists(O+'/STOP') else '无'}")
PY
# --- decision_ledger begin（tests/v2/test_decision_ledger.py 截取这一段来测）
echo "== 决策账本（旁路）："
DL_DIR=$D/decision_ledger python3 - <<'PY' || echo "   读取状态失败"
import json, os
from datetime import datetime, timedelta, timezone
cst = timezone(timedelta(hours=8))
p = os.path.join(os.environ["DL_DIR"], "status.json")
if not os.path.exists(p):
    print("   还没有运行记录")
    raise SystemExit
st = json.load(open(p, encoding="utf-8"))
now = datetime.now(cst)
dead = datetime.fromisoformat(st["next_session"] + "T15:00:00+08:00")
sec = st["sections"]
mode = "还没有冻结成功的段" if not st["n_ok"] else "有补建（backfilled=true）" if st["any_backfilled"] else "全部实时"
print(f"   决策日 {st['decision_date']}：冻结 {st['n_ok']}/{st['n_sections']} 段，{mode}；结果可见时刻 {st['result_visible_at'][:16]}（北京）")
for k, v in sec.items():
    if v["status"] != "ok":
        print(f"   缺 {k}：{str(v.get('reason'))[:100]}")
if st.get("drift"):
    print(f"   冻结后内容有变（drift）：{'、'.join(st['drift'])}；账本保留冻结时的版本")
v = st["chain"]["verify_ok"]
age = (now - datetime.fromisoformat(st["run_at"])).total_seconds() / 3600
print(f"   链 {st['chain']['n']} 条，校验{'通过' if v else '未通过' if v is False else '没跑'}；最近运行 {age:.1f} 小时前")
n = (st.get("views") or {}).get("n", 0)
print(f"   页面旁路事件 {n} 条" + ("（没部署，或没打开过带账户的页面：这时账本答不了用户看到什么）" if not n else ""))
sa = (st.get("views") or {}).get("salt")
if sa is not None:
    if not sa.get("exists"):
        print("   盐：没有（还没写过事件）")
    else:
        bad = [x for x, ok in (("权限过宽", sa.get("mode_ok")), ("长度不对", sa.get("length_ok"))) if not ok]
        print(f"   盐：存在，权限 {sa.get('mode')}，" + ("、".join(bad) + "：这时不会写事件" if bad else "长度正确") + "（只看属性，不读内容）")
if now >= dead:
    print(f"   过期：{st['next_session']} 已收盘，应该有更新的决策日，查 decision_ledger.log")
PY
# --- decision_ledger end
# --- watchdog begin（tests/v2/test_v2_watchdog.py 截取这一段来测）
HB=$(cut -f1 $L/watchdog_state/heartbeat 2>/dev/null)
if [ -z "$HB" ]; then echo "== 值班心跳：没有（crontab 没装，或值班一轮都没跑过）"
else
  AGE=$(( ($(date +%s) - HB) / 60 ))
  if [ "$AGE" -gt 40 ]; then echo "== 值班心跳：过期 $AGE 分钟（每 15 分钟一轮）：查 crontab -l、cron 服务；下面的告警可能不是最新的"
  else echo "== 值班心跳：$AGE 分钟前"; fi
fi
[ -e $L/watchdog.pause ] && echo "   值班已暂停：$L/watchdog.pause"
echo "== 值班告警（最近 5 条 ALERT，同一天同内容只记一条）："; grep ' ALERT ' $L/watchdog.log 2>/dev/null | tail -5 | cut -c1-160
R4=$(grep ' ALERT rc=4' $L/watchdog.log 2>/dev/null | tail -1 | cut -c1-160); [ -z "$R4" ] || echo "   最近一次 rc=4：$R4"
# --- watchdog end
# --- ens_forward begin（tests/v2/test_m1_forward.py 截取这一段来测）
FR=${QM_FORWARD_REPO:-/home/lenovo/projects/qmv2-integration}
echo "== ENS 前瞻（预登记 M1：到期才显示，写清段数；看点之外不判定）："
if [ -f "$FR/scripts/v2/ens_forward_status.py" ]; then
  PYTHONPATH="$FR" PYTHONDONTWRITEBYTECODE=1 timeout 120 /home/lenovo/miniforge3/envs/quantmind/bin/python "$FR/scripts/v2/ens_forward_status.py" 2>&1 | cut -c1-240
else
  echo "   未部署：$FR 里没有 scripts/v2/ens_forward_status.py"
fi
# --- ens_forward end
echo "== GPU：$(nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv,noheader 2>/dev/null)"
