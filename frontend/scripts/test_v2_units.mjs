// V2 前端的离线单元测试（不需要后端、不需要浏览器）。任何一项失败 → 退出码 1。
// 用法：node scripts/test_v2_units.mjs   （Node ≥ 23.6 直接导入 .ts；更老的版本加 --experimental-strip-types）
//   1) format.ts：缺数据一律 “—”、不做兜底数字；正负号与 A 股配色（红涨绿跌）；资金档名由 aum 生成。
//   2) 静态检查：盘前作战室、V2 共享组件、占位页、侧栏只请求现有接口（本批不请求任何 /api/v2/*），不写死日期或兜底数字。
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import { DASH, isNum, fmtNum, fmtInt, fmtPct, fmtYuan, fmtAum, toneCls } from '../src/components/v2/format.ts';

const here = path.dirname(fileURLToPath(import.meta.url));
const src = path.join(here, '..', 'src');
const results = [];
const check = (name, ok, detail = '') => {
  results.push(Boolean(ok));
  console.log(`${ok ? '  PASS' : '  FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
};

// ---------------------------------------------------------------- 1. format.ts
const missing = [undefined, null, NaN, Infinity, -Infinity, '0.5', '', {}, []];
check('U1. 缺数据（undefined / null / NaN / ±Infinity / 字符串 / 对象）一律显示 “—”',
  missing.every((v) => fmtNum(v) === DASH && fmtInt(v) === DASH && fmtPct(v) === DASH && fmtYuan(v) === DASH && fmtAum(v) === DASH),
  missing.map((v) => fmtPct(v)).join(' '));
check('U2. isNum 只认有限数字', isNum(0) && isNum(-1.5) && !isNum(NaN) && !isNum('1') && !isNum(null) && !isNum(Infinity));
check('U3. fmtPct：正数带 +，负数用 “−”（U+2212），0 不带符号；unsigned 时正数不带 +',
  fmtPct(0.01234) === '+1.23%' && fmtPct(-0.0443528) === '−4.44%' && fmtPct(0) === '0.00%' && fmtPct(0.8123877, 2, false) === '81.24%' && fmtPct(-0.2, 1, false) === '−20.0%',
  [fmtPct(0.01234), fmtPct(-0.0443528), fmtPct(0), fmtPct(0.8123877, 2, false), fmtPct(-0.2, 1, false)].join(' '));
check('U4. fmtNum / fmtInt：固定小数位与千分位，0 显示为 0（不当成缺失）',
  fmtNum(4105.3286, 2) === '4,105.33' && fmtNum(0, 2) === '0.00' && fmtInt(0) === '0' && fmtInt(1234567) === '1,234,567' && fmtInt(99.6) === '100',
  [fmtNum(4105.3286, 2), fmtNum(0, 2), fmtInt(0), fmtInt(1234567)].join(' '));
check('U5. fmtYuan：人民币、负数用 “−”', fmtYuan(44276) === '¥44,276' && fmtYuan(-18466.26, 2) === '−¥18,466.26' && fmtYuan(0) === '¥0', [fmtYuan(44276), fmtYuan(-18466.26, 2)].join(' '));
check('U6. fmtAum：档名由接口的 aum 生成（不写死 10 万 / 100 万 / 1000 万）',
  fmtAum(1e5) === '10 万元' && fmtAum(1e6) === '100 万元' && fmtAum(1e7) === '1,000 万元' && fmtAum(2.5e8) === '2.5 亿元' && fmtAum(5000) === '5,000 元',
  [fmtAum(1e5), fmtAum(1e6), fmtAum(1e7), fmtAum(2.5e8), fmtAum(5000)].join(' / '));
check('U7. toneCls：红涨绿跌，0 和缺数据用中性色',
  toneCls(0.01) === 'text-rose-400' && toneCls(-0.01) === 'text-emerald-400' && toneCls(0) === 'text-slate-200' && toneCls(undefined) === 'text-slate-200');

// ---------------------------------------------------------------- 2. 静态检查
const files = [
  ...fs.readdirSync(path.join(src, 'components', 'premarket')).map((f) => path.join(src, 'components', 'premarket', f)),
  ...fs.readdirSync(path.join(src, 'components', 'v2')).map((f) => path.join(src, 'components', 'v2', f)),
  path.join(src, 'components', 'common', 'Sidebar.tsx'),
  // 工作台里 F1 改过的三个组件（验收返工：BrainRadar 的 “?? 6”、FormalPortfolio 的写死档位与现金占比兜底）
  ...['BrainRadar.tsx', 'FormalPortfolio.tsx', 'MarketBarometer.tsx'].map((f) => path.join(src, 'components', 'cockpit', f)),
];
const code = Object.fromEntries(files.map((f) => [path.relative(src, f).replace(/\\/g, '/'), fs.readFileSync(f, 'utf8')]));
// 去掉注释后再查（注释里允许举例）
const strip = (s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:'"`])\/\/.*$/gm, '$1');

const ALLOWED = ['/market/', '/formal/', '/brain/', '/bypass/', '/forward_ic', '/redteam/'];
const calls = [];
for (const [f, s] of Object.entries(code)) {
  if (f.endsWith('v2/useApi.ts')) continue; // 钩子本身的定义，不是调用
  for (const m of strip(s).matchAll(/useApi<[^>]*>\(\s*([^)]*?)\)/g)) calls.push({ f, arg: m[1] });
}
const paths = calls.map((c) => ({ ...c, p: (c.arg.match(/[`'"](\/[^`'"$?]*)/) || [])[1] ?? null }));
const bad = paths.filter((c) => c.p === null || !ALLOWED.some((a) => c.p.startsWith(a)));
check('U8. 盘前作战室 / V2 组件 / 侧栏只请求本批允许的现有接口（market、formal、brain、bypass、forward_ic、redteam）',
  paths.length >= 6 && bad.length === 0, bad.length ? JSON.stringify(bad) : `${paths.length} 处：${[...new Set(paths.map((c) => c.p))].join(' ')}`);
const v2api = Object.entries(code).filter(([, s]) => /\/api\/v2\/|['"`]\/v2\//.test(strip(s))).map(([f]) => f);
const rawFetch = Object.entries(code).filter(([f, s]) => !f.endsWith('useApi.ts') && /\bfetch\(/.test(strip(s))).map(([f]) => f);
check('U9. 不请求还不存在的 /api/v2/*，除 useApi 外不直接 fetch', v2api.length === 0 && rawFetch.length === 0, JSON.stringify({ v2api, rawFetch }));
const dated = Object.entries(code).filter(([, s]) => /\b20\d\d-\d\d-\d\d\b/.test(strip(s))).map(([f]) => f);
check('U10. 代码里（注释除外）没有写死的日期', dated.length === 0, dated.join(' '));
const fallback = Object.entries(code).filter(([, s]) => /\?\?\s*-?\d+(\.\d+)?\s*[)}]|\|\|\s*-?\d*\.\d+/.test(strip(s).replace(/\?\?\s*0\b/g, ''))).map(([f]) => f);
check('U11. 没有 “?? 数字” / “|| 小数” 这类兜底数字（“?? 0” 只用于计数与求和）', fallback.length === 0, fallback.join(' '));
// 三元两个分支（? / :）、?? 和 || 后面直接跟字符串数字都算（原来的现金占比是 “: '100.0'”）
const strFallback = Object.entries(code).filter(([, s]) => /(\?\?|\|\||[?:])\s*['"`]\d+(\.\d+)?%?['"`]/.test(strip(s))).map(([f]) => f);
check('U12. 没有用字符串写死的兜底数字（例如原来的现金占比 “: \'100.0\'”）', strFallback.length === 0, strFallback.join(' '));
const fakeFields = Object.entries(code).filter(([, s]) => /run\??\.(tool_calls|cost_usd|total_tokens|flags_dropped)\b/.test(strip(s))).map(([f]) => f);
check('U13. 不读 /api/brain run 里不存在的字段（tool_calls / cost_usd / total_tokens / flags_dropped）', fakeFields.length === 0, fakeFields.join(' '));
const tierWords = Object.entries(code).filter(([, s]) => /精选\s*\d+\s*只|\d+\s*只(配置|分散)/.test(strip(s))).map(([f]) => f);
check('U14. 资金档描述不写死只数（由接口 top_n 生成）', tierWords.length === 0, tierWords.join(' '));

const failed = results.filter((x) => !x).length;
console.log(`\n${results.length - failed}/${results.length} passed`);
process.exit(failed ? 1 : 0);
