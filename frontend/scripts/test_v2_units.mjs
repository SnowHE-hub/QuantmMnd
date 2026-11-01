// V2 前端的离线单元测试（不需要后端、不需要浏览器）。任何一项失败 → 退出码 1。
// 用法：node scripts/test_v2_units.mjs   （Node ≥ 23.6 直接导入 .ts；更老的版本加 --experimental-strip-types）
//   1) format.ts：缺数据一律 “—”、不做兜底数字；正负号与 A 股配色（红涨绿跌）；资金档名由 aum 生成。
//   2) 静态检查：盘前作战室、V2 共享组件、占位页、侧栏只请求现有接口（不请求任何 /api/v2/*），不写死日期或兜底数字；
//   3) F2 持仓页与 F1 遗留修复涉及的文件：同样不写死日期与兜底数字；
//   4) orders.ts（委托可执行性）、format.ts 新增函数；5) api/holdings.ts 的请求头与错误处理（用替身 fetch，不连后端）。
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

const ALLOWED = ['/market/', '/formal/', '/brain/', '/bypass/', '/forward_ic', '/redteam/', '/v2/premarket/'];
// D1：盘前作战的路径集中在 api/premarket.ts 的 premarketPaths（只读 GET）；组件里写 premarketPaths.xxx，这里按那个文件里的字面路径核对
const pmSrc = fs.readFileSync(path.join(src, 'api', 'premarket.ts'), 'utf8');
const pmPaths = [...pmSrc.slice(pmSrc.indexOf('export const premarketPaths')).matchAll(/[`'"](\/v2\/[^`'"$?]*)/g)].map((m) => m[1]);
const calls = [];
for (const [f, s] of Object.entries(code)) {
  if (f.endsWith('v2/useApi.ts')) continue; // 钩子本身的定义，不是调用
  for (const m of strip(s).matchAll(/useApi<[^>]*>\(\s*([^)]*?)\)/g)) calls.push({ f, arg: m[1] });
}
const helperPath = (arg) => { const k = (arg.match(/premarketPaths\.(\w+)/) || [])[1]; return k ? (pmPaths.find((x) => x === `/v2/premarket/${k}`) ?? (k === 'plan' ? pmPaths.find((x) => x === '/v2/premarket/') : null) ?? null) : null; };
const paths = calls.map((c) => ({ ...c, p: (c.arg.match(/[`'"](\/[^`'"$?]*)/) || [])[1] ?? helperPath(c.arg) }));
const bad = paths.filter((c) => c.p === null || !ALLOWED.some((a) => c.p.startsWith(a)));
check('U8. 盘前作战室 / V2 组件 / 侧栏只请求允许的接口（market、formal、brain、bypass、forward_ic、redteam、D1 的 /v2/premarket/*，后者只经 api/premarket.ts）',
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

// ---------------------------------------------------------------- 3. F2 持仓顾问台与 F1 遗留修复涉及的文件：同样的静态检查（U10–U13 的规则）
const more = [
  ...fs.readdirSync(path.join(src, 'components', 'holdings')).map((f) => path.join(src, 'components', 'holdings', f)),
  path.join(src, 'api', 'holdings.ts'),
  path.join(src, 'api', 'client.ts'),
  path.join(src, 'App.tsx'),
  path.join(src, 'components', 'v2', 'orders.ts'),
  path.join(src, 'components', 'research_reader', 'ShadowBooks.tsx'),
  path.join(src, 'components', 'common', 'DailyBriefingExporter.tsx'),
  path.join(src, 'components', 'cockpit', 'OrdersNextOpen.tsx'),
  path.join(src, 'components', 'stock_terminal', 'StockTerminalView.tsx'),
  path.join(src, 'components', 'common', 'StockCompareModal.tsx'),
];
const code2 = Object.fromEntries(more.map((f) => [path.relative(src, f).replace(/\\/g, '/'), fs.readFileSync(f, 'utf8')]));
const lint = (re, pre = (s) => s) => Object.entries(code2).filter(([, s]) => re.test(pre(strip(s)))).map(([f]) => f);
const d2 = lint(/\b20\d\d-\d\d-\d\d\b/);
const f2 = lint(/\?\?\s*-?\d+(\.\d+)?\s*[)}]|\|\|\s*-?\d*\.\d+/, (s) => s.replace(/\?\?\s*0\b/g, ''));
// 字符串数字兜底：排除图表 / 样式的布局尺寸（width、grid 边距、radius 之类）和请求头的 '1'，只看数据显示
const LAYOUT = /style=|width|height|grid:|radius:|left:|right:|top:|bottom:|X-QM-Local/;
const s2 = lint(/(\?\?|\|\||[?:])\s*['"`]\d+(\.\d+)?%?['"`]/, (s) => s.split('\n').filter((l) => !LAYOUT.test(l)).join('\n'));
const n2 = lint(/n_positions\s*\?\?\s*\d|run\??\.(tool_calls|cost_usd|total_tokens|flags_dropped)\b|['"]2026-0\d-01['"]/);
check(`U15. 持仓页、持仓接口封装、F1 遗留修复的 ${more.length} 个文件：没有写死日期（含原来的 K 线起始日）、没有数字兜底（含原来的 “?? 30”“|| 100000”）`,
  d2.length === 0 && f2.length === 0 && s2.length === 0 && n2.length === 0, JSON.stringify({ d2, f2, s2, n2 }));

// ---------------------------------------------------------------- 4. orders.ts：委托可执行性分类（与 formal.py 同语义）
const { execKind, EXEC_LABEL } = await import('../src/components/v2/orders.ts');
const cases = [
  [{ side: 'buy', est_shares: 300, ref_close: 10 }, 'ok'],
  [{ side: 'buy', est_shares: 0, ref_close: 10 }, 'unaffordable'],
  [{ side: 'sell', est_shares: 0, ref_close: 10 }, 'below_lot'],
  [{ side: 'buy', est_shares: 0, ref_close: null }, 'no_ref_skip'],
  [{ side: 'sell', est_shares: 1200, ref_close: NaN }, 'no_ref'],
  [{ side: 'sell', est_shares: 500, ref_close: 9.5 }, 'ok'],
];
const badK = cases.filter(([o, k]) => execKind(o) !== k);
check('U16. execKind：买不起只算有参考价的买单；卖单 est_shares = 0 是“不足一手”；参考价缺失单列（股数为 0 时跳过）',
  badK.length === 0 && EXEC_LABEL.below_lot.text.includes('不足一手') && EXEC_LABEL.unaffordable.text.includes('买不起'), badK.length ? JSON.stringify(badK) : cases.map(([, k]) => k).join(' '));

// ---------------------------------------------------------------- 5. format.ts 新增：上涨占比配色、日期平移
const { breadthTone, BREADTH_RULE, shiftDays } = await import('../src/components/v2/format.ts');
check('U17. breadthTone：上涨占比过半红、不到一半绿、恰好一半与缺失中性；规则文字可见', breadthTone(0.8) === 'text-rose-400' && breadthTone(0.3) === 'text-emerald-400' && breadthTone(0.5) === 'text-slate-200' && breadthTone(null) === 'text-slate-200' && /过半上涨为红/.test(BREADTH_RULE));
check('U18. shiftDays：按 UTC 平移自然日、跨月跨年正确，非法输入返回空串', shiftDays('2026-10-23', -240) === '2026-02-25' && shiftDays('2026-01-05', -10) === '2025-12-26' && shiftDays('2024-03-01', -1) === '2024-02-29' && shiftDays('', -1) === '' && shiftDays('2026-13-45', 1) === '',
  [shiftDays('2026-10-23', -240), shiftDays('2026-01-05', -10), shiftDays('2024-03-01', -1)].join(' '));

// ---------------------------------------------------------------- 6. api/holdings.ts：写请求带 X-QM-Local、读请求不带；账户用 id；导入的 422 照样返回结果
const seen = [];
globalThis.fetch = async (url, init = {}) => {
  seen.push({ url: String(url), method: init.method ?? 'GET', headers: init.headers ?? {}, body: init.body ?? null });
  const u = String(url);
  const json = (obj, status = 200) => new Response(JSON.stringify(obj), { status, headers: { 'Content-Type': 'application/json' } });
  if (u.includes('/import')) return json({ kind: 'lots', rows: 2, imported: 0, valid_rows: 1, dry_run: true, errors: [{ line: 3, field: 'shares', msg: 'x' }], committed: false }, 422);
  if (u.includes('/lots') && init.method === 'POST') return json({ detail: { errors: [{ field: 'ticker', msg: 'a' }, { field: 'price', msg: 'b' }] } }, 422);
  return json([]);
};
const H = await import('../src/api/holdings.ts');
await H.holdingsApi.accounts();
await H.holdingsApi.createAccount({ name: 'x', style_preference: '均衡' });
await H.holdingsApi.deleteAccount(7);
let caught = null;
try { await H.holdingsApi.addLot(7, { ticker: '600000' }); } catch (e) { caught = e; }
const imp = await H.holdingsApi.importCsv(7, 'lots', 'ticker\n', true);
const [g, post, del] = seen;
const okHdr = !('X-QM-Local' in g.headers) && post.method === 'POST' && post.headers['X-QM-Local'] === '1' && post.headers['Content-Type'] === 'application/json'
  && del.method === 'DELETE' && del.headers['X-QM-Local'] === '1' && del.url.endsWith('/api/v2/holdings/accounts/7?confirm=true');
const lotCall = seen[3];
check('U19. 持仓接口封装：读请求不带 X-QM-Local，写请求带 X-QM-Local: 1 与 JSON；删除账户带 confirm=true；URL 里用账户 id', okHdr && lotCall.url.endsWith('/api/v2/holdings/lots?account=7'),
  seen.map((s) => `${s.method} ${s.url.replace('/api/v2/holdings', '')} ${s.headers['X-QM-Local'] ?? '-'}`).join(' | '));
check('U20. 422：校验错误整组交给页面（一次全部显示）；CSV 导入的 422 仍返回逐行结果', caught instanceof H.HoldingsError && caught.status === 422 && caught.errors.length === 2 && imp.status === 422 && imp.result?.errors?.[0]?.line === 3,
  `${caught?.errors?.map((e) => e.field).join(',')} · 导入 ${imp.status} ${imp.result?.valid_rows}/${imp.result?.rows}`);
const directFetch = Object.entries(code2).filter(([f, s]) => f.startsWith('components/holdings/') && /\bfetch\(|['"`]\/api\//.test(strip(s))).map(([f]) => f);
check('U21. 持仓页组件不直接 fetch、不手写 /api 路径（全部经 api/holdings.ts）', directFetch.length === 0, directFetch.join(' '));

// ---------------------------------------------------------------- 7. F3 赛马实验室：同屏净值的对齐、run key 解析、pp 格式；页面源码的措辞与取数约束
const A = await import('../src/components/arena/align.ts');
const nav = (pairs) => pairs.map(([date, equity]) => ({ date: `${date}T00:00:00.000`, equity }));
const al = A.alignNav([
  { key: 'a', nav: nav([['2022-02-14', 100], ['2022-02-15', 110], ['2022-02-16', 121], ['2022-02-17', 99]]) },
  { key: 'b', nav: nav([['2022-02-15', 200], ['2022-02-16', null], ['2022-02-17', 180], ['2022-02-18', 190]]) },
]);
check('U22. 同屏净值对齐：只取所有组合都有总资产的交易日（缺值那天不算），以共同起点为 1，共同区间收益 = 终点 / 起点 − 1',
  JSON.stringify(al.dates) === JSON.stringify(['2022-02-15', '2022-02-17']) && al.series.a[0] === 1 && Math.abs(al.series.a[1] - 0.9) < 1e-12 && al.series.b[1] === 0.9
    && Math.abs(al.periodReturn.a + 0.1) < 1e-12 && Math.abs(al.periodReturn.b + 0.1) < 1e-12 && al.commonStart === '2022-02-15' && al.reason === null,
  JSON.stringify({ d: al.dates, a: al.series.a, pr: al.periodReturn }));
const none = A.alignNav([{ key: 'a', nav: nav([['2022-01-03', 1]]) }, { key: 'b', nav: nav([['2023-01-03', 1]]) }]);
const badNav = A.alignNav([{ key: 'a', nav: nav([['2022-01-03', null]]) }]);
check('U23. 没有共同交易日 / 没有可用总资产 / 没选组合：不画、不补数，给出原因',
  none.dates.length === 0 && /没有共同的交易日/.test(none.reason) && badNav.dates.length === 0 && /没有可用的逐日总资产/.test(badNav.reason) && A.alignNav([]).reason === '还没有选组合',
  [none.reason, badNav.reason].join(' | '));
const pk = A.parseRunKey('LE_ENS_X1_n10_s4_p0_100000_main+chinext');
check('U24. run key 解析（登记格式）与 fmtPp（年化差 → pp，负号 U+2212，缺失 —）',
  pk?.style === 'ENS' && pk.exit === 'X1' && pk.n === 10 && pk.phase === 0 && pk.aum === 100000 && pk.boards === 'main+chinext' && A.parseRunKey('../etc') === null
    && A.fmtPp(-0.045632) === '−4.56pp' && A.fmtPp(0.0174, 1) === '+1.7pp' && A.fmtPp(null) === '—' && A.fmtPp(NaN) === '—',
  [A.fmtPp(-0.045632), A.fmtPp(0.0174, 1)].join(' '));
const arenaFiles = fs.readdirSync(path.join(src, 'components', 'arena')).map((f) => path.join(src, 'components', 'arena', f));
const arenaCode = Object.fromEntries(arenaFiles.map((f) => [path.relative(src, f).replace(/\\/g, '/'), strip(fs.readFileSync(f, 'utf8'))]));
const arenaBad = [];
for (const [f, s] of Object.entries(arenaCode)) {
  if (/\bfetch\(|['"`]\/api\//.test(s)) arenaBad.push(`${f}：直接 fetch 或手写 /api 路径`);
  if (/\b20\d\d-\d\d-\d\d\b/.test(s.replace(/'\d{4}-\d{2}-\d{2}'/g, ''))) arenaBad.push(`${f}：写死日期`);
  if (/\?\?\s*-?\d+(\.\d+)?\s*[)}]|\|\|\s*-?\d*\.\d+/.test(s.replace(/\?\?\s*0\b/g, ''))) arenaBad.push(`${f}：兜底数字`);
  if (/无效|更差|最优|胜出|胜率|赢家|切换到|采用(这个|该|第一)/.test(s)) arenaBad.push(`${f}：超出登记的措辞`);
  if (/spec\??\.(success|interval)/.test(s)) arenaBad.push(`${f}：用了已被改动 5 替换的 spec.success / spec.interval 文字`);
}
for (const [f, s] of Object.entries(arenaCode)) for (const m of s.matchAll(/useApi<[^>]*>\(\s*([^)]*?)\)/g)) if (!/^arenaPaths\./.test(m[1].trim())) arenaBad.push(`${f}：useApi(${m[1]}) 不经 api/arena.ts`);
check('U25. 赛马页源码：只经 api/arena.ts 的 arenaPaths 取数，不直接 fetch、不写死日期或兜底数字，没有“无效 / 更差 / 最优 / 切换到”之类超出登记的措辞，不用过时的 spec.success / spec.interval',
  arenaBad.length === 0 && Object.keys(arenaCode).length >= 2, arenaBad.join('；') || `${Object.keys(arenaCode).length} 个文件`);

// ---------------------------------------------------------------- 8. F4 盘后复盘：取数只经 api/postmarket.ts、账户只用数字 id、页面源码不写死数字与日期、措辞
const PM = await import('../src/api/postmarket.ts');
const pmUrls = [PM.postmarketPaths.attribution('2026-10-30', 7), PM.postmarketPaths.suggestions('latest', 7), PM.postmarketPaths.watch('latest', null), PM.postmarketPaths.market('latest'), PM.postmarketPaths.full('2026-10-30', 7), PM.postmarketPaths.full('latest', null)];
check('U26. 盘后复盘的接口路径：账户参数是数字 id（不带账户名），没有账户时不带 account；日期做 URL 编码',
  pmUrls[0] === '/v2/postmarket/2026-10-30/attribution?account=7' && pmUrls[1] === '/v2/postmarket/latest/suggestions?account=7' && pmUrls[2] === '/v2/postmarket/latest/watch'
    && pmUrls[3] === '/v2/postmarket/latest/market' && pmUrls[4] === '/v2/postmarket/2026-10-30?account=7' && pmUrls[5] === '/v2/postmarket/latest' && PM.isMissing({ status: 'missing', reason: 'x' }) && !PM.isMissing({ status: 'ok' }) && !PM.isMissing(null),
  pmUrls.join(' | '));
const pmFiles = fs.readdirSync(path.join(src, 'components', 'postmarket')).map((f) => path.join(src, 'components', 'postmarket', f));
const pmCode = Object.fromEntries(pmFiles.map((f) => [path.relative(src, f).replace(/\\/g, '/'), strip(fs.readFileSync(f, 'utf8'))]));
const pmBad = [];
for (const [f, s] of Object.entries(pmCode)) {
  if (/\bfetch\(|['"`]\/api\//.test(s)) pmBad.push(`${f}：直接 fetch 或手写 /api 路径`);
  if (/\b20\d\d-\d\d-\d\d\b/.test(s)) pmBad.push(`${f}：写死日期`);
  if (/\?\?\s*-?\d+(\.\d+)?\s*[)}]|\|\|\s*-?\d*\.\d+/.test(s.replace(/\?\?\s*0\b/g, ''))) pmBad.push(`${f}：兜底数字`);
  if (/(\?\?|\|\||[?:])\s*['"`]\d+(\.\d+)?%?['"`]/.test(s)) pmBad.push(`${f}：字符串兜底数字`);
  if (/\.name\b[^;\n]*postmarketPaths|postmarketPaths\.[a-z]+\([^)]*\.name/.test(s)) pmBad.push(`${f}：账户名进了 URL`);
  if (/最优|胜率|切换到|采用(这个|该|第一)/.test(s)) pmBad.push(`${f}：超出登记的措辞`);
  for (const m of s.matchAll(/useApi<[^>]*>\(\s*([^)]*?)\)/g)) if (!/postmarketPaths\.|holdingsApi\.paths\.accounts/.test(m[1])) pmBad.push(`${f}：useApi(${m[1].slice(0, 40)}) 不经 api/postmarket.ts`);
}
const pmTxt = Object.values(pmCode).join('\n');
check('U27. 盘后复盘页源码：只经 api/postmarket.ts 取数（账户列表经 api/holdings.ts），不直接 fetch、不写死日期或兜底数字、账户名不进 URL；写明“按当时数据重算，不是当时页面实际展示的版本”“样本小只给计数”“描述性”',
  pmBad.length === 0 && Object.keys(pmCode).length >= 1 && /按当时数据重算，不是当时页面实际展示的版本/.test(pmTxt) && /样本小只给计数/.test(pmTxt) && /描述性/.test(pmTxt),
  pmBad.join('；') || `${Object.keys(pmCode).length} 个文件`);

// ---------------------------------------------------------------- 9. S2 研究助手侧栏：请求体只含用户输入、徽章 / 轨迹 / 拒绝原因的映射、源码约束
const AS = await import('../src/api/assistant.ts');
// 调用方哪怕把持仓、自选、诊断塞进输入对象，请求体里也只有 AskInput 列出的字段；tickers 只来自用户输入的代码
const leaky = { question: '  大盘怎么样 ', tickers: [], includeHoldings: true, account: '测试账户', holdings: ['600036.SH'], watchlist: ['000858.SZ'], positions: [{ ticker: '600036.SH', shares: 300 }] };
const b1 = AS.buildAskBody(leaky);
const b2 = AS.buildAskBody({ question: '茅台和五粮液', tickers: [' 600519.sh', '600519.SH', '000858.SZ', 'bad', '600519'], asOf: '2026-10-26' });
const b3 = AS.buildAskBody({ question: 'x', tickers: [], asOf: '10/26', includeHoldings: false, account: '测试账户' });
check('U28. buildAskBody：只含 question / tickers / as_of / include_holdings / account；塞进来的持仓、自选、诊断不进请求体；include_holdings 时 tickers 仍为空',
  JSON.stringify(b1) === JSON.stringify({ question: '大盘怎么样', tickers: [], include_holdings: true, account: '测试账户' }) && !JSON.stringify(b1).includes('600036') && !JSON.stringify(b1).includes('000858')
    && JSON.stringify(b2) === JSON.stringify({ question: '茅台和五粮液', tickers: ['600519.SH', '000858.SZ'], include_holdings: false, as_of: '2026-10-26' })
    && JSON.stringify(b3) === JSON.stringify({ question: 'x', tickers: [], include_holdings: false }),
  [JSON.stringify(b1), JSON.stringify(b2), JSON.stringify(b3)].join(' | '));
const pt = AS.parseTickerInput('600519.sh，000858.SZ 600519 abc、830799.BJ');
check('U29. 代码输入：合法的转大写去重，不合法的（缺后缀、乱写）单列出来、不加入', JSON.stringify(pt.tickers) === JSON.stringify(['600519.SH', '000858.SZ', '830799.BJ']) && JSON.stringify(pt.invalid) === JSON.stringify(['600519', 'abc']), JSON.stringify(pt));
const badges = ['verified', 'minor_mismatch', 'binding_mismatch', 'mismatch', 'unsourced_number', 'missing_evidence'].map((s) => AS.claimBadge({ status: s, status_cn: `cn-${s}` }));
check('U30. 核验徽章：verified / minor_mismatch → verified；binding_mismatch 单独一类；其余 → 被删（文字带后端的 status_cn）',
  JSON.stringify(badges.map((x) => x.kind)) === JSON.stringify(['verified', 'verified', 'binding_mismatch', 'removed', 'removed', 'removed']) && badges[3].label.includes('被删') && badges[3].label.includes('cn-mismatch') && badges[2].label.includes('binding_mismatch') && badges[2].label.includes('cn-binding_mismatch') && badges[1].label.includes('cn-minor_mismatch'),
  badges.map((x) => x.label).join(' | '));
const tr = AS.toolTrace({ tools_used: ['financials', 'forecasts', 'financials'], as_of: '2026-10-26' });
check('U31. 工具调用轨迹：按调用顺序、重复调用各占一行，每一步带响应的 as_of；没有调用时为空',
  JSON.stringify(tr) === JSON.stringify([{ seq: 1, name: 'financials', as_of: '2026-10-26' }, { seq: 2, name: 'forecasts', as_of: '2026-10-26' }, { seq: 3, name: 'financials', as_of: '2026-10-26' }]) && AS.toolTrace({ tools_used: [], as_of: 'x' }).length === 0,
  JSON.stringify(tr));
const e422p = AS.classifyAskError(422, { detail: { errors: [{ field: 'question', msg: '问题里写了具体的股数（"… 股 / 手 / shares"），可能是自己的持仓' }, { field: 'question', msg: '按隐私规则这段问题不会发给外部模型' }] } });
const e422i = AS.classifyAskError(422, { detail: { errors: [{ field: 'tickers', msg: '600000.XX 不在股票代码表里' }] } });
const e500f = AS.classifyAskError(500, { detail: { errors: [{ field: 'budget', msg: '本机持仓库查询的过滤条件没有生效，这次不提问：…' }] } });
const e500 = AS.classifyAskError(500, null, 'Internal Server Error');
const e429 = AS.classifyAskError(429, { detail: { errors: [{ field: 'budget', msg: '今天的助手预算已用完' }] } });
const e502 = AS.classifyAskError(502, { detail: '模型服务出错：x' });
const e503 = AS.classifyAskError(503, { detail: '没有配置模型密钥' });
const e422v = AS.classifyAskError(422, { detail: [{ type: 'missing', loc: ['body'], msg: 'Field required' }] });
check('U32. 拒绝原因：422 分隐私拦截 / 输入不合格，500 分过滤未生效 / 其他，429 / 502 / 503 各自说明；后端的原因逐条照原样（含 FastAPI 校验错误、非 JSON）',
  e422p.kind === 'privacy' && e422p.messages.length === 2 && e422p.title.includes('422') && e422i.kind === 'input' && e500f.kind === 'filter' && e500f.title.includes('过滤未生效') && e500f.messages[0].startsWith('本机持仓库')
    && e500.kind === 'server' && e500.messages[0] === '500 Internal Server Error' && e429.kind === 'budget' && e502.kind === 'model' && e502.messages[0] === '模型服务出错：x' && e503.kind === 'no_key' && e422v.kind === 'input' && e422v.messages[0] === 'Field required',
  [e422p, e422i, e500f, e500, e429, e502, e503, e422v].map((e) => `${e.status}:${e.kind}`).join(' '));
const seenAs = [];
globalThis.fetch = async (url, init = {}) => {
  seenAs.push({ url: String(url), method: init.method, headers: init.headers ?? {}, body: init.body ?? null });
  const json = (obj, status) => new Response(JSON.stringify(obj), { status, headers: { 'Content-Type': 'application/json' } });
  return seenAs.length === 1 ? json({ request_id: 'r', status: 'ok', tools_used: [] }, 200)
    : json({ detail: { errors: MANY.map((msg) => ({ field: 'question', msg })) } }, 422);
};
// 多条拒绝原因（S2 Judge M3b：只显示第一条的变异原来抓不到）：三条都要原样、按顺序保留
const MANY = ['问题里出现了本机持仓库的账户名', '问题里写了具体的股数（"… 股 / 手 / shares"），可能是自己的持仓', '按隐私规则这段问题不会发给外部模型'];
const ok1 = await AS.assistantApi.ask(b2);
const ng1 = await AS.assistantApi.ask(b1);
globalThis.fetch = async () => { throw new TypeError('Failed to fetch'); };
const net = await AS.assistantApi.ask(b2);
const s0 = seenAs[0];
const turnSrc = strip(fs.readFileSync(path.join(src, 'components', 'assistant', 'AssistantTurn.tsx'), 'utf8'));
const errBlock = turnSrc.slice(turnSrc.indexOf('const ErrorBlock'), turnSrc.indexOf('export const AssistantTurn'));
check('U33. /ask 调用：POST 相对路径 /api/v2/assistant/ask、带 X-QM-Local: 1 与 JSON、请求体 = buildAskBody 的结果；422 的多条原因全部按顺序保留、错误块逐条显示（不截断）；网络错误不抛异常',
  s0.url === '/api/v2/assistant/ask' && s0.method === 'POST' && s0.headers['X-QM-Local'] === '1' && s0.headers['Content-Type'] === 'application/json' && s0.body === JSON.stringify(b2)
    && ok1.ok && ok1.data.request_id === 'r' && !ng1.ok && ng1.error.kind === 'privacy' && JSON.stringify(ng1.error.messages) === JSON.stringify(MANY)
    && /e\.messages\.map\(/.test(errBlock) && !/messages\.(slice|filter|find)\(|messages\[0\]/.test(errBlock) && !net.ok && net.error.kind === 'network' && net.error.status === 0,
  `${s0.method} ${s0.url} ${s0.headers['X-QM-Local']} · ${ng1.ok ? '' : `${ng1.error.kind} ${ng1.error.messages.length} 条`} · ${net.ok ? '' : net.error.kind}`);
// 源码约束：侧栏组件不直接 fetch、不手写 /api 路径；只读助手预算与账户名列表，不读持仓 / 流水 / 估值 / 诊断 / 自选；
// 不写浏览器存储；没有“带入 / 导入持仓”一类的按钮；不写死日期或兜底数字。
const asDir = path.join(src, 'components', 'assistant');
const asCode = Object.fromEntries(fs.readdirSync(asDir).map((f) => [`components/assistant/${f}`, strip(fs.readFileSync(path.join(asDir, f), 'utf8'))]));
asCode['api/assistant.ts'] = strip(fs.readFileSync(path.join(src, 'api', 'assistant.ts'), 'utf8'));
const asBad = [];
for (const [f, s] of Object.entries(asCode)) {
  const comp = f.startsWith('components/');
  if (comp && /\bfetch\(|['"`]\/api\//.test(s)) asBad.push(`${f}：直接 fetch 或手写 /api 路径`);
  if (/holdingsApi\.(lots|transactions|addLot|exportCsv|importCsv)|paths\.(lots|transactions|valuation|diagnosis|diagnosisTicker)\b|\/v2\/holdings\/(lots|valuation|diagnosis|transactions|watch)|\bwatchlist\b|\bpositions\b/.test(s)) asBad.push(`${f}：读了持仓 / 流水 / 估值 / 诊断 / 自选`);
  if (/localStorage|sessionStorage|indexedDB/.test(s)) asBad.push(`${f}：写浏览器存储`);
  if (/带入|一键.{0,6}持仓|导入.{0,4}持仓|填入.{0,4}持仓|持仓.{0,4}(带入|填入)/.test(s)) asBad.push(`${f}：有“带入持仓”一类的按钮或文字`);
  if (/\b20\d\d-\d\d-\d\d\b/.test(s)) asBad.push(`${f}：写死日期`);
  if (/\?\?\s*-?\d+(\.\d+)?\s*[)}]|\|\|\s*-?\d*\.\d+/.test(s.replace(/\?\?\s*0\b/g, ''))) asBad.push(`${f}：兜底数字`);
  if (/(\?\?|\|\||[?:])\s*['"`]\d+(\.\d+)?%?['"`]/.test(s.split('\n').filter((l) => !/X-QM-Local/.test(l)).join('\n'))) asBad.push(`${f}：字符串兜底数字`);
  for (const m of s.matchAll(/useApi<[^>]*>\(\s*([^)]*?)\)/g)) if (!/^(assistantPaths\.budget|holdingsApi\.paths\.accounts)\b/.test(m[1].trim())) asBad.push(`${f}：useApi(${m[1].slice(0, 40)}) 不是助手预算或账户列表`);
}
// 侧栏的请求体只经 buildAskBody 生成；tickers 只来自代码框（setTickers 只在 addTickers / 移除按钮里调用）
const sb = asCode['components/assistant/AssistantSidebar.tsx'] ?? '';
const setT = [...sb.matchAll(/setTickers\(([^;]*)\)/g)].map((m) => m[1]);
if (!/assistantApi\.ask\(\s*body\s*\)/.test(sb) || !/const body = buildAskBody\(\{ question, tickers, asOf, includeHoldings, account \}\)/.test(sb)) asBad.push('AssistantSidebar：请求体不是只由 buildAskBody 的五个输入生成');
if (setT.length !== 2 || !setT.every((x) => /parseTickerInput|\.\.\.ok|filter\(\(x\) => x !== t\)/.test(x))) asBad.push(`AssistantSidebar：tickers 有代码框以外的来源：${setT.join(' | ')}`);
const appSrc = strip(fs.readFileSync(path.join(src, 'App.tsx'), 'utf8'));
const sbUse = appSrc.match(/<AssistantSidebar\b[\s\S]*?\/>/)?.[0] ?? '';
if (!sbUse || /holding|position|watch|ticker|account/i.test(sbUse)) asBad.push(`App.tsx：侧栏收到了开关以外的东西：${sbUse}`);
check('U34. 助手侧栏源码：只经 api/assistant.ts 取数、只读预算与账户名；不读持仓 / 诊断 / 自选、不写浏览器存储、没有“带入持仓”按钮；请求体只由 buildAskBody 生成、tickers 只来自代码框；App 只传开关；不写死日期或兜底数字',
  asBad.length === 0 && Object.keys(asCode).length >= 3, asBad.join('；') || `${Object.keys(asCode).length} 个文件；${sbUse}`);

// ---------------------------------------------------------------- 10. U14：归因分组标题读接口、404 文案不重复状态码、账户列表全站只读一次
const PM2 = await import('../src/api/postmarket.ts');
const gt = [PM2.groupTitle('by_pillar', { pillar_score_date: '2026-10-27', style_definition: '60 日年化波动在研究池截面（2026-10-29）的三分位' }),
  PM2.groupTitle('by_style', { pillar_score_date: '2026-10-27', style_definition: '60 日年化波动在研究池截面（2026-10-29）的三分位' }),
  PM2.groupTitle('by_pillar', { pillar_score_date: null, style_definition: null }), PM2.groupTitle('by_style', {}), PM2.groupTitle('by_board', null), PM2.groupTitle('by_x', null)];
const pvSrc = strip(fs.readFileSync(path.join(src, 'components', 'postmarket', 'PostmarketView.tsx'), 'utf8'));
check('U35. 归因分组标题：四维用接口的 pillar_score_date、风格用接口的 style_definition（评分滞后时照实写那一天）；接口没给就说没给；页面源码不再写死“前一交易日”“60 日”“五分位”',
  gt[0].includes('2026-10-27') && !gt[0].includes('前一交易日') && gt[1].includes('60 日年化波动在研究池截面（2026-10-29）') && gt[2].includes('没有给出') && gt[3].includes('没有给出') && gt[4] === '按板块' && gt[5] === 'by_x'
    && !/GROUP_CN|前一交易日、研究池五分位|60 日年化波动三分位/.test(pvSrc) && /groupTitle\(g, a\)/.test(pvSrc),
  gt.join(' | '));
const { notFoundDetail } = await import('../src/components/v2/format.ts');
const panelSrc = strip(fs.readFileSync(path.join(src, 'components', 'v2', 'Panel.tsx'), 'utf8'));
check('U36. 404 文案：去掉 useApi 错误里重复的“404：”与没有信息量的 Not Found，只留后端给的原因；Panel 用它',
  notFoundDetail('404：Not Found') === '' && notFoundDetail('404 Not Found') === '' && notFoundDetail('404：2026-10-12 没有正式日报') === '2026-10-12 没有正式日报' && notFoundDetail(null) === '' && notFoundDetail('其他说明') === '其他说明'
    && /notFoundDetail\(error\)/.test(panelSrc),
  [notFoundDetail('404：Not Found'), notFoundDetail('404：2026-10-12 没有正式日报')].join(' | '));
const allSrc = [];
const walk = (dir) => { for (const f of fs.readdirSync(dir, { withFileTypes: true })) { const p = path.join(dir, f.name); if (f.isDirectory()) walk(p); else if (/\.(tsx?|jsx?)$/.test(f.name)) allSrc.push(p); } };
walk(src);
const accUsers = allSrc.filter((f) => !f.endsWith(path.join('api', 'holdings.ts')) && /holdingsApi\s*\.accounts\(|holdingsApi\s*\.paths\s*\.accounts|\/v2\/holdings\/accounts['"`]/.test(strip(fs.readFileSync(f, 'utf8'))))
  .map((f) => path.relative(src, f).replace(/\\/g, '/'));
const appSrc2 = strip(fs.readFileSync(path.join(src, 'App.tsx'), 'utf8'));
const consumers = allSrc.filter((f) => /useAccounts\(/.test(fs.readFileSync(f, 'utf8')) && !f.endsWith('AccountsContext.tsx')).map((f) => path.basename(f));
check('U37. 账户列表只在 AccountsContext 里读（App 层的 AccountsProvider 包住全站），盘前 / 持仓 / 盘后 / 助手都用 useAccounts',
  JSON.stringify(accUsers) === JSON.stringify(['components/v2/AccountsContext.tsx']) && /<AccountsProvider>/.test(appSrc2)
    && ['D1Plan.tsx', 'HoldingsAdvisorView.tsx', 'PostmarketView.tsx', 'AssistantSidebar.tsx'].every((x) => consumers.includes(x)),
  `读取处：${accUsers.join(', ')} · 使用处：${consumers.join(', ')}`);

const failed = results.filter((x) => !x).length;
console.log(`\n${results.length - failed}/${results.length} passed`);
process.exit(failed ? 1 : 0);
