# 只在 /tmp 里的 git archive 副本上跑：用 S1 测试自带的合成世界导出一次，取出三份文件做客户端样例（合成数据）。
import json, shutil, sys
from pathlib import Path
root = Path(__file__).resolve().parent
sys.path[:0] = [str(root), str(root / 'tests' / 'v2')]
import test_mobile_export_series as t
out = Path('/tmp/qm_s1_samples'); shutil.rmtree(out, ignore_errors=True); (out / 'world').mkdir(parents=True)
paths = t.make_world(out / 'world')
t.write_ledger(paths, t.LEDGER_DAYS, t.FACTORS)
t.write_stocks(paths)
t.add_history(paths)
res = t.export(paths)
print('export result keys', sorted(res.keys()) if isinstance(res, dict) else type(res))
print('chart_errors', res.get('chart_errors') if isinstance(res, dict) else None)
gen = paths.out_root / t.D
(out / 'files').mkdir()
for rel in ['judge/paper_summary.json', 'judge/scoreboard.json']:
    shutil.copy(gen / rel, out / 'files' / rel.replace('/', '__'))
for p in sorted((gen / 'research').glob('stock_*.json')):
    shutil.copy(p, out / 'files' / ('research__' + p.name))
print(sorted(x.name for x in (out / 'files').iterdir()))
