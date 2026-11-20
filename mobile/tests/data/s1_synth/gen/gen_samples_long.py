# 合成的长账本（300 个交易日，抽点）：只在 /tmp 的副本里跑
import json, math, shutil, sys
from pathlib import Path
root = Path(__file__).resolve().parent
sys.path[:0] = [str(root), str(root / 'tests' / 'v2')]
import test_mobile_export_series as t
out = Path('/tmp/qm_s1_samples_long'); shutil.rmtree(out, ignore_errors=True); (out / 'world').mkdir(parents=True)
paths = t.make_world(out / 'world')
days = t.LONG[t.LONG.index(t.D) - 299:t.LONG.index(t.D) + 1]
f = {'aum_1e5': [1.0] + [1 + 0.0004 * i + 0.03 * math.sin(i / 15) for i in range(1, 300)],
     'aum_1e6': [1.0] + [1 + 0.0002 * i + 0.05 * math.sin(i / 9 + 1) - 0.05 * math.sin(1) for i in range(1, 300)],
     'aum_1e7': [1.0] + [1 + 0.0001 * i + 0.01 * math.sin(i / 20) for i in range(1, 300)]}
trades = {'aum_1e5': [(days[1], 'buy', 0.6)], 'aum_1e6': [(days[1], 'buy', 0.7)], 'aum_1e7': []}
t.write_ledger(paths, days, f, trades)
res = t.export(paths)
print('chart_errors', res['chart_errors'])
gen = paths.out_root / t.D
shutil.copy(gen / 'judge/paper_summary.json', out / 'paper_summary_long.json')
s = json.load(open(out / 'paper_summary_long.json'))['data']
print('note', s['series_note']); se = s['series']
print({k: se[k] for k in ['n_days', 'n_points', 'sampled_every', 'extra_points', 'max_points', 'start', 'end']})
for k, v in se['tiers'].items(): print(k, {kk: (None if vv is None else (min(vv), max(vv))) for kk, vv in v.items()})
