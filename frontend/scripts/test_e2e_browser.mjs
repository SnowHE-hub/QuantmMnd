// 端到端巡检（Edge 无头浏览器 + CDP）：每一项都和后端接口的真实数值逐一核对，任何一项不符就失败（退出码 1）。
// 原版本只记录“按钮点到了没有、页面有没有报错”，功能结果从不断言。
// 用法：先启动后端（8780）和前端（5173），再 node scripts/test_e2e_browser.mjs
// 其他端口：QM_E2E_APP=http://127.0.0.1:5181 QM_E2E_CDP_PORT=9225 node scripts/test_e2e_browser.mjs（默认仍是 5173 / 9223）
// QM_E2E_ONLY=v,w,d,a,p,h,legacy 只跑其中几组（v：V2 导航 / 盘前作战室 / 工作台 V16–V18；w：接口改写构造的情形；d：盘前作战 D1；a：多策略赛马 F3；p：盘后复盘 F4；
//   h：我的持仓顾问台；s：研究助手侧栏 S2；legacy：原有 2–11），供变异测试用；验收跑全套。premarket 是 v 的旧名。
// 研究助手（S 系列）只在替身后端上提问：WSL 里 QM_V2_HOLDINGS_DB=<临时目录下的合成库，不存在时替身后端自己建> QM_V2_ASSISTANT_DIR=<临时目录> PYTHONPATH=.
//   python frontend/scripts/assistant_mock_backend.py --port 8791（离线重放 S1 冒烟夹具，不调用 DeepSeek）；后端不是替身时 S 系列记为失败、不提问。
// 我的持仓（H 系列）会在后端的持仓库里新建、修改、删除一个测试账户：只能对测试库跑，必须显式设 QM_E2E_HOLDINGS_WRITE=1；
//   后端没有 /api/v2/holdings（例如 8780 的生产服务）时只检查页面如实说明“没有接口”，写入项记为失败并说明原因。
//   开发用法：后端 QM_V2_HOLDINGS_DB=<测试库> 起在 8790，前端 QM_API_TARGET=http://127.0.0.1:8790 npx vite --port 5181。
import { spawn, spawnSync } from 'child_process';
import fs from 'fs';
import path from 'path';
import os from 'os';

const EDGE_PATH = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const DEBUG_PORT = Number(process.env.QM_E2E_CDP_PORT || 9223);
const APP = (process.env.QM_E2E_APP || 'http://localhost:5173').replace(/\/$/, '');
// Edge 的配置目录：固定在 <QM_E2E_PROFILE_ROOT>\<CDP 端口>（默认 D:\MCS_26S2课程资料\quantmind\e2e_profiles），
// 运行前清空、结束后删除。原来每次在 %TEMP% 下新建 edge-e2e-*，被杀掉的运行删不掉，累积占满 C 盘（10-31：91 个、21 GB）。
const PROFILE_ROOT = process.env.QM_E2E_PROFILE_ROOT || 'D:\\MCS_26S2课程资料\\quantmind\\e2e_profiles';
const PROFILE_DIR = path.join(PROFILE_ROOT, String(DEBUG_PORT));
// 结束所有用这个配置目录的 Edge 进程：msedge 启动器常常很快退出、把浏览器进程留成孤儿，taskkill /T 找不到它们，
// 它们会一直占着目录里的文件（删不掉），无头的还会一直占着 CDP 端口。按命令行里的目录匹配，只会碰到本脚本起的 Edge。
const killProfileEdges = () => {
  const ps = `Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains('${PROFILE_DIR.replace(/'/g, "''")}') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }`;
  try { spawnSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', ps], { stdio: 'ignore', timeout: 30000 }); } catch {}
};
const rmProfile = () => fs.rmSync(PROFILE_DIR, { recursive: true, force: true, maxRetries: 40, retryDelay: 500 });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (p) => {
  const r = await fetch(`${APP}/api${p}`);
  if (!r.ok) throw new Error(`api ${p} -> ${r.status}`);
  return r.json();
};

const results = [];
const check = (name, ok, detail = '') => {
  results.push({ name, ok: Boolean(ok), detail });
  console.log(`${ok ? '  PASS' : '  FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
};

// ================================================================ V2：导航分区、盘前作战室 v0、占位页（F1）
// 每一项都把页面上显示的数字解析回来，和接口返回值在显示精度内比较；缺数据的日期必须显示“—”或如实说明，不能出现委托行。
const numOf = (s) => Number(String(s ?? '').replace(/−/g, '-').replace(/[^0-9.+-]/g, ''));
const decimals = (s) => String(s ?? '').match(/\.(\d+)/)?.[1].length ?? 0;
// 页面文字 s 与接口值 v × scale 在显示精度内相等；v 缺失时页面必须显示 “—”
const near = (s, v, scale = 1) => {
  if (v === null || v === undefined || !Number.isFinite(v)) return String(s ?? '').trim().startsWith('—');
  return Number.isFinite(numOf(s)) && Math.abs(numOf(s) - v * scale) <= 0.5 * 10 ** -decimals(s) + 1e-9;
};
const signOk = (s, v) => !(Number.isFinite(v) && v > 0) || String(s).trim().startsWith('+'); // 正数带 +
// 配色：class 里有 rose = 红（涨 / 盈利 / 买入），emerald = 绿（跌 / 亏损 / 卖出），都没有 = 中性
const toneOf = (cls) => (/\brose-/.test(String(cls)) ? 1 : /\bemerald-/.test(String(cls)) ? -1 : 0);
const sgn = (v) => (!Number.isFinite(v) || v === 0 ? 0 : v > 0 ? 1 : -1);
const ACTION_CN = { avoid_new_buy: '不建议新开仓', caution: '谨慎', review_holding: '复核持仓' };
// 委托的可执行性标签（按后端 formal.py 的语义独立写的期望，不引用前端代码）：参考价缺失 → 无参考价；
// 有参考价、est_shares = 0：买单 → 买不起，卖单 → 不足一手（不卖出）；否则可执行
const expectExec = (o) => {
  const zero = !Number.isFinite(o?.est_shares) || o.est_shares === 0;
  if (!Number.isFinite(o?.ref_close)) return zero ? '无参考价，跳过' : '无参考价';
  if (zero) return o.side === 'sell' ? '不足一手' : '买不起';
  return '可执行';
};

async function premarketChecks({ d, dates, formal, ev, waitFor, text, apiResponses }) {
  const market = await api(`/market/${d}`);
  const brain = !dates.brain || dates.brain.includes(d) ? await api(`/brain/${d}`) : null;
  const bypassMajor = await api(`/bypass/${d}?importance=major`);
  const rt = await api(`/redteam/${d}?source=formal&horizon=5&version=v2`);
  const ic = await api('/forward_ic?horizon=5');

  // V1 导航分区：四个分区都在，新页面和原有页面的入口都在
  await waitFor(`document.querySelector('[data-testid="sidebar-latest-run"]')?.innerText === ${JSON.stringify(d)}`);
  const nav = await ev(`({
    sections: [...document.querySelectorAll('[data-testid^="nav-section-"]')].map(x => x.dataset.testid.replace('nav-section-', '')),
    keys: [...document.querySelectorAll('[data-testid^="nav-"]')].map(x => x.dataset.testid).filter(x => !x.startsWith('nav-section-')),
    status: document.querySelector('[data-testid="sidebar-status"]')?.innerText ?? '' })`);
  const needKeys = ['premarket', 'postmarket', 'holdings', 'arena', 'cockpit', 'brokerage', 'stock_terminal', 'research_reader', 'data_observatory', 'topology', 'runbook'].map((k) => `nav-${k}`);
  check('V1. 导航分区：今日作战 / 我的持仓 / 策略实验室 / 研究与系统，新旧页面入口齐全',
    ['今日作战', '我的持仓', '策略实验室', '研究与系统'].every((x) => nav.sections.includes(x)) && needKeys.every((k) => nav.keys.includes(k)),
    `${nav.sections.join(' / ')}；${nav.keys.length} 个入口`);
  const lastFormal = (dates.formal || []).slice(-1)[0] ?? '—';
  const sideFormal = await text('[data-testid="sidebar-last-formal"]');
  check('V1b. 侧栏底部只显示接口状态：最新运行日 = /api/health，最近的正式日报 = /api/dates（不再写死 “6 Agents”“4 族 ENS”“19 / 19 (100%)”）',
    nav.status.includes(d) && sideFormal === lastFormal && !/19 \/ 19|6 Agents|100%|4 族/.test(nav.status),
    nav.status.replace(/\n/g, ' '));

  // V2 默认进入盘前作战室 v0
  await waitFor(`document.querySelector('[data-testid="premarket-view"]')`);
  check('V2. 默认页 = 盘前作战室，标注 D1，截面 = 最新运行日', (await text('[data-testid="pm-v0-badge"]'))?.trim() === 'D1' && (await text('[data-testid="pm-date"]')) === d);

  // V3–V5 市场态势横幅 = /api/market 的字段
  const names = Object.keys(market.trend || {});
  await waitFor(`document.querySelector('[data-testid="regime-close-${names[0]}"]')`);
  const reg = await ev(`(() => { const q = (id) => document.querySelector('[data-testid="' + id + '"]')?.innerText ?? null; const o = { idx: {} };
    const k = (id) => document.querySelector('[data-testid="' + id + '"]')?.className ?? '';
    for (const n of ${JSON.stringify(names)}) o.idx[n] = { close: q('regime-close-' + n), ma20: q('regime-ma20-' + n), ma60: q('regime-ma60-' + n), ma20Cls: k('regime-ma20-' + n), ma60Cls: k('regime-ma60-' + n) };
    o.cls = { rs20: k('regime-rs20'), rs60: k('regime-rs60'), margin5d: k('regime-margin-5d'), upShare: k('regime-up-share') };
    o.breadthRule = q('regime-breadth-rule');
    for (const k of ['har', 'rv20', 'rv20-pct3y', 'up-share', 'above-ma20', 'above-ma60', 'hi-lo', 'rs20', 'rs60', 'rs60-pct3y', 'amount-ratio', 'margin', 'margin-5d', 'ma-count']) o[k] = q('regime-' + k);
    return o; })()`);
  const badIdx = names.filter((n) => {
    const t = market.trend[n];
    const r = reg.idx[n];
    return !(r && near(r.close, t.close) && near(r.ma20, t.vs_ma20, 100) && near(r.ma60, t.vs_ma60, 100) && signOk(r.ma20, t.vs_ma20) && signOk(r.ma60, t.vs_ma60));
  });
  check('V3. 态势横幅：每个指数的收盘、相对 MA20 / MA60 = /api/market 的 trend', names.length > 0 && badIdx.length === 0,
    `${names.length} 个指数${badIdx.length ? '，不符：' + badIdx.join('、') + ' ' + JSON.stringify(reg.idx[badIdx[0]]) : ''}；例 ${names[0]} 收盘 ${reg.idx[names[0]]?.close}、MA20 ${reg.idx[names[0]]?.ma20}`);
  // V3b 配色：相对 MA20 / MA60、风格强弱、两融 5 日变化按正负红绿（A 股红涨绿跌），0 与缺数据中性
  const toneBad = names.filter((n) => toneOf(reg.idx[n].ma20Cls) !== sgn(market.trend[n].vs_ma20) || toneOf(reg.idx[n].ma60Cls) !== sgn(market.trend[n].vs_ma60));
  const st0 = market.style || {};
  const mg0 = market.margin || {};
  const up0 = (market.breadth || {}).up_share;
  const toneBad2 = [['rs20', st0.csi2000_vs_hs300_rs20], ['rs60', st0.csi2000_vs_hs300_rs60], ['margin5d', mg0.chg_5d], ['upShare', Number.isFinite(up0) ? up0 - 0.5 : null]]
    .filter(([key, val]) => toneOf(reg.cls[key]) !== sgn(val)).map(([key]) => key);
  const ruleShown = /过半上涨为红/.test(reg.breadthRule ?? '');
  check('V3b. 态势横幅配色：相对 MA20 / MA60、风格强弱、两融 5 日变化按正负红涨绿跌；上涨占比按是否过半着色，规则写在页面上', names.length > 0 && toneBad.length === 0 && toneBad2.length === 0 && ruleShown,
    toneBad.length || toneBad2.length || !ruleShown ? `不符：${[...toneBad, ...toneBad2].join('、')}${ruleShown ? '' : ' 没有可见的着色规则'}` : `${names[0]} 相对 MA20 ${reg.idx[names[0]].ma20}（${toneOf(reg.idx[names[0]].ma20Cls) < 0 ? '绿' : toneOf(reg.idx[names[0]].ma20Cls) > 0 ? '红' : '中性'}）· 上涨 ${reg['up-share']}（${toneOf(reg.cls.upShare) > 0 ? '红' : toneOf(reg.cls.upShare) < 0 ? '绿' : '中性'}）`);
  const v = market.volatility_hs300 || {};
  const b = market.breadth || {};
  const st = market.style || {};
  const mg = market.margin || {};
  const [hi, lo] = String(reg['hi-lo']).split('/').map((x) => x.trim());
  const regOk = {
    har: near(reg.har, v.next_day_vol_ann, 100),
    rv20: near(reg.rv20, v.realized_vol_20d_ann, 100),
    rv20pct: near(reg['rv20-pct3y'], v.realized_vol_20d_pct3y, 100),
    up: near(reg['up-share'], b.up_share, 100),
    a20: near(reg['above-ma20'], b.above_ma20_share, 100),
    a60: near(reg['above-ma60'], b.above_ma60_share, 100),
    hilo: near(hi, b.new_high_20d) && near(lo, b.new_low_20d),
    rs20: near(reg.rs20, st.csi2000_vs_hs300_rs20, 100) && signOk(reg.rs20, st.csi2000_vs_hs300_rs20),
    rs60: near(reg.rs60, st.csi2000_vs_hs300_rs60, 100) && signOk(reg.rs60, st.csi2000_vs_hs300_rs60),
    rs60pct: near(reg['rs60-pct3y'], st.rs60_pct3y, 100),
    amount: near(reg['amount-ratio'], st.amount_ratio_20d),
    margin: near(reg.margin, mg.balance_yuan, 1e-12),
    margin5d: near(reg['margin-5d'], mg.chg_5d, 100),
  };
  const regBad = Object.entries(regOk).filter(([, ok]) => !ok).map(([k]) => k);
  check('V4. 态势横幅：HAR 次日波动、20 日已实现波动与分位、广度、新高新低、风格、两融 = /api/market', regBad.length === 0,
    regBad.length ? `不符：${regBad.join('、')} ${JSON.stringify(reg)}` : `HAR ${reg.har} · 上涨 ${reg['up-share']} · 站上 MA20 ${reg['above-ma20']} · 新高/新低 ${reg['hi-lo']} · rs60 分位 ${reg['rs60-pct3y']} · 两融 ${reg.margin} 万亿`);
  const n20 = names.filter((n) => market.trend[n].vs_ma20 > 0).length;
  const n60 = names.filter((n) => market.trend[n].vs_ma60 > 0).length;
  check('V5. “站上 MA20 / MA60 的指数”计数与接口一致', Boolean(reg['ma-count']?.includes(`${n20}/${names.length}`) && reg['ma-count']?.includes(`${n60}/${names.length}`)), reg['ma-count']);

  // V6–V7 三个资金档的委托：笔数、每笔股数 / 参考价 / 金额、买不起的标记、汇总 = /api/formal；每笔的红队、大脑、事件 = 各自接口
  const tierKeys = Object.entries(formal.tiers).sort((x, y) => x[1].aum - y[1].aum).map(([k]) => k);
  const subjects = new Set();
  for (const t of Object.values(formal.tiers)) {
    t.orders_next_open.forEach((o) => subjects.add(o.ticker));
    t.holdings.forEach((h) => subjects.add(h.ticker));
  }
  const rtBy = Object.fromEntries(rt.rows.map((r) => [r.ticker, r.rules.join(',')]));
  const flagBy = Object.fromEntries((brain?.memo?.flags || []).map((f) => [f.ticker, f.action]));
  const majorSet = new Set(bypassMajor.filter((e) => e.importance === 'major').map((e) => e.ticker));
  for (const k of tierKeys) {
    const t = formal.tiers[k];
    const want = t.orders_next_open;
    await ev(`document.querySelector('[data-testid="pm-tier-tab-${k}"]').click(), true`);
    await waitFor(`document.querySelectorAll('[data-testid="pm-orders-table-${k}"] [data-testid="pm-order-row"]').length === ${want.length} && document.querySelector('[data-testid="pm-orders-table-${k}"] [data-testid="pm-order-row"] [data-rules]')`, 8000);
    const dom = await ev(`(() => { const q = (s) => document.querySelector(s)?.innerText ?? null;
      const rows = [...document.querySelectorAll('[data-testid="pm-orders-table-${k}"] [data-testid="pm-order-row"]')].map(r => { const t = r.dataset.ticker; const c = (p) => r.querySelector('[data-testid="' + p + t + '"]');
        return { t, side: c('pm-side-').innerText, sideCls: c('pm-side-').className, shares: c('pm-shares-').innerText, ref: c('pm-ref-').innerText, value: c('pm-value-').innerText, skip: c('pm-skip-').innerText, brain: c('pm-brain-').innerText, rules: c('pm-rt-').dataset.rules, bypass: c('pm-bypass-').innerText }; });
      return { tab: q('[data-testid="pm-tier-count-${k}"]'), rows, unaff: q('[data-testid="pm-unaffordable-${k}"]'), buySum: q('[data-testid="pm-buy-sum-${k}"]'), cash: q('[data-testid="pm-cash-${k}"]'), hold: q('[data-testid="pm-holdings-count-${k}"]') }; })()`);
    const byT = Object.fromEntries(want.map((o) => [o.ticker, o]));
    const badRows = dom.rows.filter((r) => {
      const o = byT[r.t];
      return !o || Number(r.shares.replace(/,/g, '')) !== o.est_shares || !near(r.ref, o.ref_close) || !near(r.value, o.est_value) || !r.skip.includes(expectExec(o));
    });
    const nz = want.filter((o) => o.side === 'buy' && o.est_shares === 0 && Number.isFinite(o.ref_close)).length;
    const buySum = want.filter((o) => o.side === 'buy').reduce((s, o) => s + (o.est_value ?? 0), 0);
    check(`V6 ${k}. 委托笔数 = /api/formal（标签与表格）`, Number(dom.tab) === want.length && dom.rows.length === want.length, `${dom.tab} / ${dom.rows.length} vs ${want.length}`);
    check(`V6 ${k}. 每笔股数、参考价、金额、“买不起”标记 = 接口`, badRows.length === 0 && dom.rows.length === want.length, badRows.length ? JSON.stringify(badRows[0]) : `${want.length} 笔逐一核对`);
    check(`V6 ${k}. 买不起只数、计划买入金额合计、现金、持仓只数 = 接口`, numOf(dom.unaff) === nz && near(dom.buySum, buySum) && near(dom.cash, t.cash) && numOf(dom.hold) === t.holdings.length,
      `买不起 ${dom.unaff}（接口 ${nz}）· 合计 ${dom.buySum}（接口 ${buySum.toFixed(0)}）· 现金 ${dom.cash}`);
    const badSide = dom.rows.filter((r) => {
      const o = byT[r.t];
      return o.side === 'buy' ? !(r.side.includes('买入') && toneOf(r.sideCls) === 1) : !(r.side.includes('卖出') && toneOf(r.sideCls) === -1);
    });
    check(`V7b ${k}. 委托方向与配色：买入红、卖出绿（与 /api/formal 的 side 一致）`, badSide.length === 0 && dom.rows.length === want.length,
      badSide.length ? JSON.stringify(badSide[0]) : `买 ${want.filter((o) => o.side === 'buy').length} 笔红、卖 ${want.filter((o) => o.side === 'sell').length} 笔绿`);
    const badRt = dom.rows.filter((r) => r.rules !== (rtBy[r.t] ?? ''));
    const badBrain = dom.rows.filter((r) => (flagBy[r.t] ? !r.brain.includes(ACTION_CN[flagBy[r.t]] ?? flagBy[r.t]) : !/无标记|—/.test(r.brain)));
    const badBy = dom.rows.filter((r) => r.bypass.includes('重大') !== majorSet.has(r.t));
    check(`V7 ${k}. 每笔委托的红队规则 = /api/redteam?source=formal、大脑标记 = /api/brain、重大事件 = /api/bypass`, badRt.length === 0 && badBrain.length === 0 && badBy.length === 0,
      badRt.length ? `红队不符 ${JSON.stringify(badRt[0])}` : badBrain.length ? `大脑不符 ${JSON.stringify(badBrain[0])}` : badBy.length ? `事件不符 ${JSON.stringify(badBy[0])}` : `命中红队 ${dom.rows.filter((r) => r.rules).length} 笔、大脑标记 ${dom.rows.filter((r) => flagBy[r.t]).length} 笔、重大事件 ${dom.rows.filter((r) => majorSet.has(r.t)).length} 笔`);
  }

  // V8 红队面板的汇总
  const rtDom = await ev(`({ n: document.querySelector('[data-testid="pm-rt-n"]')?.innerText, share: document.querySelector('[data-testid="pm-rt-flagged-share"]')?.innerText,
    rules: Object.fromEntries([...document.querySelectorAll('[data-testid^="pm-rt-rule-"]')].map(x => [x.dataset.testid.replace('pm-rt-rule-', ''), Number(x.innerText.replace(/,/g, ''))])) })`);
  const ruleWant = Object.fromEntries(Object.keys(rt.meta.rules).map((r) => [r, rt.rows.filter((x) => x.rules.includes(r)).length]));
  check('V8. 红队面板：评估对象数、标记比例、每条规则的命中只数 = /api/redteam', numOf(rtDom.n) === rt.meta.n_subjects && near(rtDom.share, rt.meta.flagged_share, 100) && JSON.stringify(rtDom.rules) === JSON.stringify(ruleWant),
    `${rtDom.n} 只 · ${rtDom.share} · ${JSON.stringify(rtDom.rules)}`);

  // V9 大脑：标记条数、标记的股票与动作、研究请求条数 = /api/brain
  if (brain) {
    const bd = await ev(`({ n: document.querySelector('[data-testid="pm-brain-flag-count"]')?.innerText, items: [...document.querySelectorAll('[data-testid="pm-brain-flag"]')].map(x => x.dataset.ticker + ':' + x.dataset.action),
      rr: document.querySelector('[data-testid="pm-brain-rr-count"]')?.innerText, rrItems: document.querySelectorAll('[data-testid="pm-brain-rr"]').length,
      tools: document.querySelector('[data-testid="pm-brain-tool-calls"]')?.innerText ?? null })`);
    const fw = brain.memo.flags.map((f) => `${f.ticker}:${f.action}`);
    const nTools = brain.run?.n_tool_calls;
    const toolsOk = Number.isFinite(nTools) ? numOf(bd.tools) === nTools : String(bd.tools).trim() === '—';
    check('V9. 大脑标记条数与内容、研究请求条数、工具调用次数 = /api/brain', Number(bd.n) === fw.length && JSON.stringify(bd.items) === JSON.stringify(fw) && Number(bd.rr) === brain.memo.research_requests.length && bd.rrItems === brain.memo.research_requests.length && toolsOk,
      `标记 ${bd.n}（接口 ${fw.length}）· 研究请求 ${bd.rr}（接口 ${brain.memo.research_requests.length}）· 工具调用 ${bd.tools}（接口 ${nTools}）`);
  }

  // V10 重大事件：全市场只数、涉及持仓 / 委托的股票 = /api/bypass 与 /api/formal 的交集
  const relevant = [...majorSet].filter((t) => subjects.has(t)).sort();
  const byd = await ev(`({ total: document.querySelector('[data-testid="pm-bypass-total"]')?.innerText, rel: document.querySelector('[data-testid="pm-bypass-relevant-count"]')?.innerText,
    rows: [...document.querySelectorAll('[data-testid="pm-bypass-row"]')].map(x => x.dataset.ticker).sort() })`);
  check('V10. 重大事件：全市场只数、涉及持仓或委托的股票 = /api/bypass ∩ /api/formal', numOf(byd.total) === majorSet.size && numOf(byd.rel) === relevant.length && JSON.stringify(byd.rows) === JSON.stringify(relevant),
    `全市场 ${byd.total} · 相关 ${byd.rel}：${byd.rows.join('、')}`);

  // V11 前瞻验证 = /api/forward_ic
  await waitFor(`document.querySelector('[data-testid="pm-ic-summary"]')`);
  const icText = await text('[data-testid="pm-ic-summary"]');
  const icRows = await ev(`document.querySelectorAll('[data-testid="pm-ic-row"]').length`);
  check('V11. 前瞻验证摘要与逐日行数 = /api/forward_ic', icText.includes(`已到期 ${ic.n_dates} 个`) && (ic.mean_ic === null ? icText.includes('—') : icText.includes(ic.mean_ic.toFixed(3))) && icRows === ic.rows.length, `${icText}；${icRows} 行`);

  // V12 每个面板都有出处脚注（接口路径 + as_of，as_of 与接口返回的一致）
  const prov = await ev(`Object.fromEntries(['regime-banner', 'pm-orders', 'pm-brain', 'pm-bypass', 'pm-redteam', 'pm-forward-ic'].map(id => [id,
    [...document.querySelectorAll('[data-testid="' + id + '"] [data-testid="provenance"] [data-endpoint]')].map(x => ({ e: x.dataset.endpoint, a: x.dataset.asof }))]))`);
  const has = (id, ep, asOf) => (prov[id] || []).some((x) => x.e === ep && (asOf === undefined || x.a === asOf));
  const lastIc = ic.rows.filter((r) => r.ic !== null).slice(-1)[0]?.as_of ?? '';
  const provOk = has('regime-banner', `/api/market/${d}`, market.as_of) && has('pm-orders', `/api/formal/${d}`, formal.as_of) && has('pm-bypass', `/api/bypass/${d}?importance=major`, d) &&
    has('pm-redteam', `/api/redteam/${d}?source=formal&horizon=5&version=v2`, rt.meta.as_of) && has('pm-forward-ic', '/api/forward_ic?horizon=5', lastIc) && (!brain || has('pm-brain', `/api/brain/${d}`, brain.memo.as_of));
  check('V12. 每个面板的出处脚注写明接口路径和 as_of（与接口返回一致）', provOk, JSON.stringify(Object.fromEntries(Object.entries(prov).map(([k, xs]) => [k, xs.map((x) => `${x.e}@${x.a}`)]))));

  // V13 前瞻 IC 图真正画出来
  await sleep(800);
  const px = await ev(`[...document.querySelectorAll('[data-testid="pm-forward-ic"] canvas')].map(c => { try { const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 0; i < d.length; i += 64) if (d[i + 3] > 0) n++; return n; } catch { return -1; } })`);
  check('V13. 盘前作战室的前瞻 IC 图已绘制', ic.rows.some((r) => r.ic !== null) ? px.length > 0 && px.every((n) => n > 50) : px.length === 0, `${px.length} 张画布，像素 ${px.join('/')}`);

  // V13b 最新运行日的各项产物都存在，页面只请求现有接口：到这里为止不应有任何 /api 的 404（例如请求了还不存在的 V2 接口）
  // 后端确实没有盘前作战接口（例如 8780 的生产服务）时，/api/v2/premarket/meta 的 404 是页面探测接口的预期结果，不算
  const pmAbsent = (await fetch(`${APP}/api/v2/premarket/meta`)).status === 404;
  const miss = apiResponses.filter((r) => r.status === 404).map((r) => r.url.replace(/^https?:\/\/[^/]+/, '')).filter((u) => !(pmAbsent && u === '/api/v2/premarket/meta'));
  const premarketEps = [...new Set(apiResponses.map((r) => r.url.replace(/^https?:\/\/[^/]+\/api\//, '').split(/[/?]/)[0]))].sort();
  check('V13b. 最新运行日：页面只请求现有接口，没有 404', miss.length === 0 && apiResponses.length > 0,
    miss.length ? `404：${miss.slice(0, 4).join('、')}` : `${apiResponses.length} 个请求，接口：${premarketEps.join(' ')}`);

  // V14（已删）：占位页都已接入真实接口（我的持仓 F2、多策略赛马 F3、盘后复盘 F4），见 H / A / P 系列

  // V15 缺数据的历史日期：没有正式日报 → 如实说明、不出现任何委托行；态势横幅换成那一天的 /api/market
  const d0 = dates.runs.find((x) => !(dates.formal || []).includes(x));
  if (d0) {
    const m0 = await api(`/market/${d0}`);
    const n0 = Object.keys(m0.trend || {})[0];
    const setDate = (x) => ev(`(() => { const s = document.querySelector('select'); Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, ${JSON.stringify(x)}); s.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
    await ev(`document.querySelector('[data-testid="nav-premarket"]').click(), true`);
    await waitFor(`document.querySelector('[data-testid="premarket-view"]')`);
    await setDate(d0);
    await waitFor(`document.querySelector('[data-testid="pm-date"]')?.innerText === ${JSON.stringify(d0)} && document.querySelector('[data-testid="regime-banner"] [data-endpoint="/api/market/${d0}"]') && document.querySelector('[data-testid="regime-ma20-${n0}"]') && document.querySelector('[data-testid="pm-bypass"]') && !document.querySelector('[data-testid="pm-bypass"]').innerText.includes('读取')`, 15000);
    const h0 = await ev(`({ noFormal: document.querySelector('[data-testid="pm-no-formal"]')?.innerText ?? '', rows: document.querySelectorAll('[data-testid="pm-order-row"]').length, orders: !!document.querySelector('[data-testid="pm-orders"]'),
      asOf: document.querySelector('[data-testid="regime-banner"] [data-endpoint="/api/market/${d0}"]')?.dataset.asof ?? null,
      ma20: document.querySelector('[data-testid="regime-ma20-${n0}"]')?.innerText, brain: document.querySelector('[data-testid="pm-brain"]')?.innerText ?? '', rel: document.querySelector('[data-testid="pm-bypass-relevant-count"]')?.innerText ?? null,
      rt: document.querySelector('[data-testid="pm-redteam"]')?.innerText ?? '' })`);
    const brainOk = (dates.brain || []).includes(d0) || h0.brain.includes('这一天没有 Agent 大脑意见');
    check(`V15. 没有正式日报的 ${d0}：如实说明、没有委托行、大脑与红队缺失如实说明、“涉及委托”显示 —、态势横幅（数值与出处 as_of）= 那天的 /api/market`,
      h0.noFormal.includes('这一天没有正式日报') && h0.rows === 0 && !h0.orders && brainOk && h0.rt.includes('无从评估') && (h0.rel === null || h0.rel.trim() === '—') && near(h0.ma20, m0.trend[n0].vs_ma20, 100) && h0.asOf === m0.as_of,
      `${h0.noFormal.slice(0, 30)}… 委托行 ${h0.rows} · 事件相关 ${h0.rel} · ${n0} 相对 MA20 ${h0.ma20}（接口 ${m0.trend[n0].vs_ma20}）· 出处 as_of ${h0.asOf}（接口 ${m0.as_of}）`);
    await setDate(d);
    await waitFor(`document.querySelector('[data-testid="pm-date"]')?.innerText === ${JSON.stringify(d)}`, 10000);
  }
}

// ================================================================ V16–V18：工作台里 F1 改过的三个组件（验收返工：读错字段的兜底值、红绿颠倒）
async function cockpitV2Checks({ d, dates, formal, ev, waitFor }) {
  const brain = !dates.brain || dates.brain.includes(d) ? await api(`/brain/${d}`) : null;
  const market = await api(`/market/${d}`);
  await ev(`document.querySelector('[data-testid="nav-cockpit"]').click(), true`);

  // V16 大脑雷达的工具调用 = /api/brain 的 run.n_tool_calls（原来读不存在的 tool_calls 再兜底 6）
  if (brain) {
    await waitFor(`document.querySelector('[data-testid="brain-tool-calls"]')`, 15000);
    const t = await ev(`document.querySelector('[data-testid="brain-tool-calls"]')?.innerText ?? null`);
    const n = brain.run?.n_tool_calls;
    check('V16. 工作台大脑雷达：工具调用次数 = /api/brain run.n_tool_calls（缺失显示 —）', Number.isFinite(n) ? numOf(t) === n : String(t).trim() === '—', `页面 ${t} · 接口 ${n}`);
  }

  // V17 正式账户各档：总资产、现金、现金占比、成立以来收益率与等权基准 = /api/formal；收益率红涨绿跌、0 中性
  const tierKeys = Object.entries(formal.tiers).sort((x, y) => x[1].aum - y[1].aum).map(([k]) => k);
  const bad = [];
  let sample = '';
  for (const k of tierKeys) {
    const t = formal.tiers[k];
    const okBtn = await waitFor(`document.querySelector('[data-testid="fp-tier-btn-${k}"]')`, 10000);
    if (!okBtn) { bad.push(`${k}: 没有档位按钮`); continue; }
    await ev(`document.querySelector('[data-testid="fp-tier-btn-${k}"]').click(), true`);
    await waitFor(`document.querySelector('[data-testid="fp-tier-btn-${k}"]')?.className.includes('bg-blue-600')`, 5000);
    const g = await ev(`(() => { const q = (id) => document.querySelector('[data-testid="' + id + '"]'); return { eq: q('fp-equity')?.innerText, cash: q('fp-cash')?.innerText, pct: q('fp-cash-pct')?.innerText,
      ret: q('fp-return')?.innerText, retCls: q('fp-return')?.className, pool: q('fp-pool-ew')?.innerText, poolCls: q('fp-pool-ew')?.className, btn: q('fp-tier-btn-${k}')?.title }; })()`);
    const share = Number.isFinite(t.equity) && t.equity > 0 && Number.isFinite(t.cash) ? t.cash / t.equity : null;
    const ok = near(g.eq, t.equity) && near(g.cash, t.cash) && near(g.pct, share, 100) && near(g.ret, t.return_since_start, 100) && toneOf(g.retCls) === sgn(t.return_since_start)
      && near(g.pool, t.pool_ew_since_start, 100) && toneOf(g.poolCls) === sgn(t.pool_ew_since_start) && String(g.btn).includes(`目标 ${t.top_n.toLocaleString('zh-CN')} 只`);
    if (!ok) bad.push(`${k}: ${JSON.stringify(g)} vs equity ${t.equity} cash ${t.cash} ret ${t.return_since_start} pool ${t.pool_ew_since_start} top_n ${t.top_n}`);
    if (!sample) sample = `${k} 总资产 ${g.eq} · 现金 ${g.cash}（${g.pct}）· 收益 ${g.ret}（${toneOf(g.retCls) > 0 ? '红' : toneOf(g.retCls) < 0 ? '绿' : '中性'}）· ${g.btn}`;
  }
  check('V17. 工作台正式账户：各档总资产 / 现金 / 现金占比 / 收益率 / 等权基准 / 目标只数 = /api/formal，收益率红涨绿跌、0 为中性', tierKeys.length > 0 && bad.length === 0, bad[0] ?? sample);
  // 恢复默认档位（后面的 2 号断言按 10 万档核对委托表）
  await ev(`document.querySelector('[data-testid="fp-tier-btn-${tierKeys[0]}"]')?.click(), true`);

  // V18 晴雨表：今日上涨占比（过半上涨红、过半下跌绿）与两融 5 日变动（正红负绿）的数值与配色
  const br = market.breadth || {};
  const mg = market.margin || {};
  await waitFor(`document.querySelector('[data-testid="mb-up-share"]')`, 10000);
  const mb = await ev(`(() => { const q = (id) => document.querySelector('[data-testid="' + id + '"]'); return { up: q('mb-up-share')?.innerText, upCls: q('mb-up-share')?.className, m5: q('mb-margin-5d')?.innerText, m5Cls: q('mb-margin-5d')?.className,
    ma20: q('mb-hs300-ma20')?.innerText, ma20Cls: q('mb-hs300-ma20')?.className, rule: q('mb-breadth-rule')?.innerText ?? '' }; })()`);
  const hs = (market.trend || {})['沪深300'] || {};
  const upOk = near(mb.up, br.up_share, 100) && toneOf(mb.upCls) === (Number.isFinite(br.up_share) ? sgn(br.up_share - 0.5) : 0) && /过半上涨为红/.test(mb.rule);
  const m5Ok = near(mb.m5, mg.chg_5d, 100) && toneOf(mb.m5Cls) === sgn(mg.chg_5d);
  const maOk = near(mb.ma20, hs.vs_ma20, 100) && toneOf(mb.ma20Cls) === sgn(hs.vs_ma20);
  check('V18. 工作台晴雨表：今日上涨占比、两融 5 日变动、沪深300 较 MA20 的数值 = /api/market，配色按正负（0 中性），上涨占比的着色规则写在页面上', upOk && m5Ok && maOk,
    `上涨 ${mb.up}（${toneOf(mb.upCls) > 0 ? '红' : toneOf(mb.upCls) < 0 ? '绿' : '中性'}，接口 ${br.up_share}）· 两融 5 日 ${mb.m5}（${toneOf(mb.m5Cls) > 0 ? '红' : toneOf(mb.m5Cls) < 0 ? '绿' : '中性'}，接口 ${mg.chg_5d}）· 较 MA20 ${mb.ma20}（接口 ${hs.vs_ma20}）`);
}

// ================================================================ W 系列：接口改写（CDP Fetch 在响应阶段改字段），构造真实数据里今天没有的情形
// 卖单（可执行 / 不足一手）、参考价缺失、正负收益、缺 n_tool_calls、上涨占比不到一半、较 MA20 恰为 0、两融为正、HAR 缺失。
// 页面以为是接口原样返回；断言的期望值按改写后的数据算。改写只在这一段生效，结束后关闭拦截并重新载入页面。
async function rewriteChecks({ d, formal, ev, waitFor, send, setRewrite }) {
  const tierKeys = Object.entries(formal.tiers).sort((x, y) => x[1].aum - y[1].aum).map(([k]) => k);
  const [k0, k1] = tierKeys;
  const f = JSON.parse(JSON.stringify(formal));
  const o0 = f.tiers[k0].orders_next_open;
  if (o0.length < 3) {
    check('W0. 接口改写需要最小资金档至少 3 笔委托', false, `${k0} 只有 ${o0.length} 笔`);
    return;
  }
  Object.assign(o0[0], { side: 'sell', est_shares: 500, est_value: 500 * o0[0].ref_close });   // 卖单，可执行
  Object.assign(o0[1], { side: 'sell', est_shares: 0, est_value: 0 });                          // 卖单不足一手
  Object.assign(o0[2], { side: 'buy', est_shares: 0, ref_close: null, est_value: null });       // 买单无参考价
  Object.assign(f.tiers[k0], { return_since_start: -0.0234, pool_ew_since_start: 0.0123 });
  if (k1) Object.assign(f.tiers[k1], { return_since_start: 0.0456, pool_ew_since_start: -0.0078 });
  const changedOrders = o0.slice(0, 3);
  setRewrite((url, j) => {
    if (url.includes(`/api/formal/${d}`)) return f;
    if (url.includes(`/api/brain/${d}`)) { const b = JSON.parse(JSON.stringify(j)); delete b.run.n_tool_calls; return b; }
    if (url.includes(`/api/market/${d}`)) {
      const m = JSON.parse(JSON.stringify(j));
      m.breadth.up_share = 0.3;
      m.trend['沪深300'].vs_ma20 = 0;
      m.margin.chg_5d = 0.012;
      m.volatility_hs300.next_day_vol_ann = null;
      return m;
    }
    return undefined;
  });
  await send('Fetch.enable', { patterns: ['*/api/formal/*', '*/api/brain/*', '*/api/market/*'].map((u) => ({ urlPattern: u, requestStage: 'Response' })) });
  try {
    await send('Page.navigate', { url: APP + '/' });
    await waitFor(`document.querySelector('[data-testid="pm-orders-table-${k0}"] [data-testid="pm-order-row"]')`, 30000);
    await ev(`document.querySelector('[data-testid="pm-tier-tab-${k0}"]').click(), true`);
    await waitFor(`document.querySelectorAll('[data-testid="pm-orders-table-${k0}"] [data-testid="pm-order-row"]').length === ${o0.length}`, 10000);
    const rows = await ev(`[...document.querySelectorAll('[data-testid="pm-orders-table-${k0}"] [data-testid="pm-order-row"]')].map(r => { const t = r.dataset.ticker; const c = (p) => r.querySelector('[data-testid="' + p + t + '"]');
      return { t, side: c('pm-side-')?.innerText, sideCls: c('pm-side-')?.className, skip: c('pm-skip-')?.innerText, ref: c('pm-ref-')?.innerText, value: c('pm-value-')?.innerText }; })`);
    const byT = Object.fromEntries(rows.map((r) => [r.t, r]));
    const bad = changedOrders.filter((o) => {
      const r = byT[o.ticker];
      const sideOk = o.side === 'buy' ? r?.side?.includes('买入') && toneOf(r.sideCls) === 1 : r?.side?.includes('卖出') && toneOf(r.sideCls) === -1;
      return !r || !sideOk || !r.skip.includes(expectExec(o)) || !near(r.ref, o.ref_close) || !near(r.value, o.est_value);
    });
    check('W1. 改写委托：卖单显示绿色“卖出”，不足一手的卖单标“不足一手，不卖出”，参考价缺失标“无参考价，跳过”、参考价与金额显示 —', bad.length === 0,
      bad.length ? JSON.stringify(bad.map((o) => [o.ticker, byT[o.ticker]])) : changedOrders.map((o) => `${o.ticker}:${byT[o.ticker].side}/${byT[o.ticker].skip}`).join(' · '));
    const nUnaff = o0.filter((o) => o.side === 'buy' && Number.isFinite(o.ref_close) && o.est_shares === 0).length;
    const cnt = await ev(`({ unaff: document.querySelector('[data-testid="pm-unaffordable-${k0}"]')?.innerText, below: document.querySelector('[data-testid="pm-belowlot-${k0}"]')?.innerText,
      noref: document.querySelector('[data-testid="pm-noref-${k0}"]')?.innerText, bs: document.querySelector('[data-testid="pm-buy-sell-${k0}"]')?.innerText,
      ret: document.querySelector('[data-testid="pm-return-${k0}"]')?.innerText, retCls: document.querySelector('[data-testid="pm-return-${k0}"]')?.className,
      pool: document.querySelector('[data-testid="pm-pool-${k0}"]')?.innerText, poolCls: document.querySelector('[data-testid="pm-pool-${k0}"]')?.className })`);
    const nb = o0.filter((o) => o.side === 'buy').length;
    check('W2. 改写委托的汇总：买不起只算买单、卖单不足一手与无参考价分开计数、买 / 卖笔数', numOf(cnt.unaff) === nUnaff && numOf(cnt.below) === 1 && numOf(cnt.noref) === 1 && cnt.bs?.replace(/\s/g, '') === `${nb}/${o0.length - nb}`,
      `买不起 ${cnt.unaff}（期望 ${nUnaff}）· 不足一手 ${cnt.below} · 无参考价 ${cnt.noref} · 买/卖 ${cnt.bs}`);
    check('W3. 盘前：开始以来收益 −2.34% 为绿、同期等权 +1.23% 为红', near(cnt.ret, -0.0234, 100) && toneOf(cnt.retCls) === -1 && near(cnt.pool, 0.0123, 100) && toneOf(cnt.poolCls) === 1,
      `${cnt.ret}（${cnt.retCls?.match(/text-\w+-\d+/)?.[0]}）· ${cnt.pool}（${cnt.poolCls?.match(/text-\w+-\d+/)?.[0]}）`);
    await waitFor(`document.querySelector('[data-testid="pm-brain-tool-calls"]') && document.querySelector('[data-testid="regime-up-share"]') && document.querySelector('[data-testid="regime-ma20-沪深300"]')`, 15000);
    const tools = await ev(`document.querySelector('[data-testid="pm-brain-tool-calls"]')?.innerText`);
    const reg = await ev(`(() => { const q = (id) => document.querySelector('[data-testid="' + id + '"]');
      return { up: q('regime-up-share')?.innerText, upCls: q('regime-up-share')?.className, ma: q('regime-ma20-沪深300')?.innerText, maCls: q('regime-ma20-沪深300')?.className,
        m5: q('regime-margin-5d')?.innerText, m5Cls: q('regime-margin-5d')?.className, har: q('regime-har')?.innerText ?? '' }; })()`);
    check('W4. 盘前：缺 n_tool_calls → 工具调用 —；上涨 30% 为绿、较 MA20 恰为 0 中性、两融 +1.2% 为红、HAR 缺失 —',
      String(tools).trim() === '—' && near(reg.up, 0.3, 100) && toneOf(reg.upCls) === -1 && near(reg.ma, 0, 100) && toneOf(reg.maCls) === 0 && near(reg.m5, 0.012, 100) && toneOf(reg.m5Cls) === 1 && reg.har.trim() === '—',
      `工具调用 ${tools} · 上涨 ${reg.up} · 较MA20 ${reg.ma}（${reg.maCls.match(/text-\w+-\d+/)?.[0]}）· 两融 ${reg.m5} · HAR ${reg.har}`);

    // 工作台：同样的改写
    await ev(`document.querySelector('[data-testid="nav-cockpit"]').click(), true`);
    await waitFor(`document.querySelector('[data-testid="fp-return"]') && document.querySelector('[data-testid="mb-up-share"]') && document.querySelector('[data-testid="brain-tool-calls"]')`, 20000);
    const ck = await ev(`(() => { const q = (id) => document.querySelector('[data-testid="' + id + '"]'); return { ret: q('fp-return')?.innerText, retCls: q('fp-return')?.className, pool: q('fp-pool-ew')?.innerText, poolCls: q('fp-pool-ew')?.className,
      tools: q('brain-tool-calls')?.innerText, up: q('mb-up-share')?.innerText, upCls: q('mb-up-share')?.className, ma: q('mb-hs300-ma20')?.innerText, maCls: q('mb-hs300-ma20')?.className,
      m5: q('mb-margin-5d')?.innerText, m5Cls: q('mb-margin-5d')?.className, other: q('orders-other-skips')?.innerText ?? '' }; })()`);
    let ck1 = null;
    if (k1) {
      await ev(`document.querySelector('[data-testid="fp-tier-btn-${k1}"]')?.click(), true`);
      await waitFor(`document.querySelector('[data-testid="fp-tier-btn-${k1}"]')?.className.includes('bg-blue-600')`, 5000);
      ck1 = await ev(`({ ret: document.querySelector('[data-testid="fp-return"]')?.innerText, retCls: document.querySelector('[data-testid="fp-return"]')?.className })`);
      await ev(`document.querySelector('[data-testid="fp-tier-btn-${k0}"]')?.click(), true`);
    }
    check('W5. 工作台正式账户：−2.34% 绿 / +1.23% 红；另一档 +4.56% 红',
      near(ck.ret, -0.0234, 100) && toneOf(ck.retCls) === -1 && near(ck.pool, 0.0123, 100) && toneOf(ck.poolCls) === 1 && (!k1 || (near(ck1.ret, 0.0456, 100) && toneOf(ck1.retCls) === 1)),
      `${ck.ret} / ${ck.pool} / ${ck1?.ret ?? '—'}`);
    check('W6. 工作台：缺 n_tool_calls → —；晴雨表上涨 30% 绿、较 MA20 为 0 中性、两融 +1.20% 红；委托表单列“不足一手”与“无参考价”',
      String(ck.tools).trim() === '—' && near(ck.up, 0.3, 100) && toneOf(ck.upCls) === -1 && toneOf(ck.maCls) === 0 && near(ck.m5, 0.012, 100) && toneOf(ck.m5Cls) === 1 && /1 只卖单/.test(ck.other) && /1 只没有参考价/.test(ck.other),
      `工具调用 ${ck.tools} · 上涨 ${ck.up} · 较MA20 ${ck.ma} · 两融 ${ck.m5} · ${ck.other.replace(/\n/g, ' ')}`);
  } finally {
    setRewrite(null);
    await send('Fetch.disable');
    await send('Page.navigate', { url: APP + '/' });
    await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 20000);
  }
}

// ================================================================ P 系列：盘后复盘中心（F4）——页面数字 = /api/v2/postmarket/*；构造无接口 / 接口出错 / 缺数据 / 恒等式不通过
// 期望独立写在这里：红涨绿跌；“昨日建议”写明按当时数据重算、不是当时页面实际展示的版本、样本小只给计数、描述性；命中率样本不足只给计数；赛马只展示；账户只用数字 id 进 URL。
async function postmarketChecks({ d, dates, ev, waitFor, send, setRewrite, apiResponses }) {
  const tx = (tid) => ev(`document.querySelector('[data-testid="${tid}"]')?.innerText ?? null`);
  const dvv = (tid) => ev(`document.querySelector('[data-testid="${tid}"]')?.dataset.value ?? null`);
  const cls = (tid) => ev(`document.querySelector('[data-testid="${tid}"]')?.className ?? ''`);
  const setSel = (tid, v) => ev(`(() => { const el = document.querySelector('[data-testid="${tid}"]'); if (!el) return false;
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(el, ${JSON.stringify(String(v))});
    el.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
  const open = async () => {
    await send('Page.navigate', { url: APP + '/' });
    await waitFor(`document.querySelector('[data-testid="nav-postmarket"]')`, 20000);
    await ev(`document.querySelector('[data-testid="nav-postmarket"]').click(), true`);
    await waitFor(`document.querySelector('[data-testid="postmarket-view"]')`, 15000);
  };
  // P9（U14，F4 Judge §8.4）：一次页面加载里，盘前（D1）、盘后复盘、我的持仓、研究助手的账户选择都用到账户列表，
  // /api/v2/holdings/accounts 只请求 1 次（原来每页各读一次，StrictMode 下再翻倍）
  // 先离开当前页面（还没返回的请求随之取消），再记起点：否则上一个页面迟到的响应会被算进来
  const blank = async () => { await send('Page.navigate', { url: 'about:blank' }); await sleep(800); };
  await blank();
  const nA0 = apiResponses.length;
  await open();
  await waitFor(`document.querySelector('[data-testid="pmr-account-select"]')`, 15000);
  await ev(`document.querySelector('[data-testid="nav-holdings"]').click(), true`);
  await waitFor(`document.querySelector('[data-testid="holdings-view"]') && (document.querySelector('[data-testid="hv-account-select"]') || document.querySelector('[data-testid="hv-unavailable"]') || document.querySelector('[data-testid="hv-meta-error"]'))`, 20000);
  await ev(`document.querySelector('[data-testid="hdr-assistant"]')?.click(), true`);
  await ev(`(() => { const c = document.querySelector('[data-testid="as-include-holdings"]'); if (c && !c.checked) c.click(); return true; })()`);
  await waitFor(`document.querySelector('[data-testid="as-account"], [data-testid="as-account-none"], [data-testid="as-account-missing"]')`, 10000);
  await sleep(1500);
  const accCalls = apiResponses.slice(nA0).filter((r) => /\/api\/v2\/holdings\/accounts(\?|$)/.test(r.url));
  const pagesSeen = await ev(`({ hold: !!document.querySelector('[data-testid="holdings-view"]'), asAcc: !!document.querySelector('[data-testid="as-account"], [data-testid="as-account-none"]') })`);
  check('P9. 一次页面加载里进盘前、盘后复盘、我的持仓、打开研究助手的账户选择：/api/v2/holdings/accounts 只请求 1 次（App 层共享）',
    accCalls.length === 1 && pagesSeen.hold && pagesSeen.asAcc, `${accCalls.length} 次 · 持仓页 ${pagesSeen.hold ? '已显示' : '未显示'} · 助手账户框 ${pagesSeen.asAcc ? '已显示' : '未显示'}`);
  await ev(`(() => { const c = document.querySelector('[data-testid="as-include-holdings"]'); if (c && c.checked) c.click(); document.querySelector('[data-testid="as-close"]')?.click(); return true; })()`);

  // 页面只调用整页接口一次（D2 Judge：每次请求都重建参考数据）；这里也用整页结果逐项核对
  const mR = await fetch(`${APP}/api/v2/postmarket/${d}`);
  await open();
  if (mR.status === 404) {
    const ok = await waitFor(`document.querySelector('[data-testid="pmr-market"]')?.innerText.includes('404')`, 15000);
    check('P0. 后端没有盘后复盘接口：页面如实说明 404，不显示任何复盘数字', ok);
    check('P*. 盘后复盘的数值核对需要挂载了 /api/v2/postmarket 的 V2 后端', false, '在 V2 后端上重跑');
    return;
  }
  const pg = await mR.json();
  const mk = pg.market;

  // P1 市场回顾 = /market：指数收盘 / 当日 / 20 日（红涨绿跌）、广度、涨跌停、态势（含态势自己的日期）
  await waitFor(`document.querySelectorAll('[data-testid="pmr-index-row"]').length === ${Array.isArray(mk.indices) ? mk.indices.length : 0} && document.querySelector('[data-testid="pmr-regime"]')`, 30000);
  const idxBad = [];
  for (const x of Array.isArray(mk.indices) ? mk.indices : []) {
    const c = await dvv(`pmr-idx-close-${x.code}`);
    const r1 = await dvv(`pmr-idx-1d-${x.code}`);
    const r20 = await dvv(`pmr-idx-20d-${x.code}`);
    const t1 = toneOf(await cls(`pmr-idx-1d-${x.code}`));
    const t20 = toneOf(await cls(`pmr-idx-20d-${x.code}`));
    if (c !== sv(x.close) || r1 !== sv(x.ret_1d) || r20 !== sv(x.ret_20d) || t1 !== sgn(x.ret_1d) || t20 !== sgn(x.ret_20d)) idxBad.push(x.code);
  }
  const br = mk.breadth?.status === 'missing' ? null : mk.breadth;
  const brOk = !br || ['up_share_pct', 'above_ma20_share_pct', 'new_high_20d', 'new_low_20d', 'margin_chg_5d_pct'].every((k) => true) && (await dvv('pmr-breadth-up_share_pct')) === sv(br.up_share_pct)
    && (await dvv('pmr-breadth-new_low_20d')) === sv(br.new_low_20d) && (await dvv('pmr-breadth-margin_chg_5d_pct')) === sv(br.margin_chg_5d_pct) && toneOf(await cls('pmr-breadth-margin_chg_5d_pct')) === sgn(br.margin_chg_5d_pct);
  const lm = mk.limits?.status === 'missing' ? null : mk.limits;
  const lmOk = !lm || ((await dvv('pmr-limit-up')) === sv(lm.limit_up_close) && (await dvv('pmr-limit-down')) === sv(lm.limit_down_close) && (await dvv('pmr-suspended')) === sv(lm.suspended));
  const rg = await ev(`({ s: document.querySelector('[data-testid="pmr-regime"]')?.dataset.state ?? null, d: document.querySelector('[data-testid="pmr-regime"]')?.dataset.date ?? null, t: document.querySelector('[data-testid="pmr-regime"]')?.innerText ?? '' })`);
  const rgOk = !mk.regime || mk.regime.status === 'missing' ? rg.t.includes(mk.regime?.reason ?? '—') : rg.s === mk.regime.state && rg.d === mk.regime.date && (mk.regime.date === mk.date || rg.t.includes(`态势标注只算到 ${mk.regime.date}`));
  check('P1. 市场回顾 = /api/v2/postmarket/{date}/market：指数收盘 / 当日 / 近 20 日（红涨绿跌）、广度、涨跌停与停牌家数、市场态势（态势日期早于复盘日时写明只算到哪天）',
    idxBad.length === 0 && brOk && lmOk && rgOk && (await tx('pmr-date')) === mk.date,
    `${(mk.indices || []).length} 个指数${idxBad.length ? '，不符：' + idxBad.join('、') : ''} · 广度 ${brOk ? '一致' : '不符'} · 涨跌停 ${lmOk ? '一致' : '不符'} · 态势 ${rg.t.slice(0, 50)}`);

  // P2 命中率 = /hitrates：样本不足只给计数（命中率 —）
  await waitFor(`document.querySelector('[data-testid="pmr-hitrates"] [data-testid="provenance"] [data-endpoint]') && !document.querySelector('[data-testid="pmr-hitrates"]').innerText.includes('读取命中率')`, 120000);
  const hr = pg.hitrates;
  const hBad = [];
  const rateCheck = async (prefix, s, label) => {
    const n = await dvv(`${prefix}-n`), h = await dvv(`${prefix}-hits`), r = await dvv(`${prefix}-rate`), rt = await tx(`${prefix}-rate`);
    if (n !== sv(s.n) || h !== sv(s.hits) || r !== sv(s.rate) || (s.rate === null && String(rt).trim() !== '—')) hBad.push(label);
  };
  if (hr.pillars && hr.pillars.status !== 'missing') for (const [i, r] of (hr.pillars.rows || []).entries()) await rateCheck(`pmr-hit-p${i}`, r, `四维 ${r.pillar}`);
  else if (!String(await tx('pmr-hit-pillars-missing')).includes(hr.pillars?.reason ?? '')) hBad.push('四维缺失说明');
  if (hr.agents && hr.agents.status !== 'missing') for (const [k, r] of Object.entries(hr.agents.rules || {})) await rateCheck(`pmr-hit-a-${k}`, r, `规则 ${k}`);
  if (Array.isArray(hr.f7_by_role)) for (const r of hr.f7_by_role) await rateCheck(`pmr-hit-f-${r.role}`, r, `F7 ${r.role}`);
  const small = [...(hr.pillars?.rows || []), ...Object.values(hr.agents?.rules || {}), ...(Array.isArray(hr.f7_by_role) ? hr.f7_by_role : [])].filter((r) => r.rate === null).length;
  check('P2. 命中率 = /hitrates：四维、红队 / 大脑规则、F7 各角色的样本数、命中数、命中率逐项一致；样本不足的只给计数（命中率显示 —）',
    hBad.length === 0, hBad.slice(0, 4).join('、') || `样本不足只给计数的 ${small} 项`);

  // P3 赛马 = /postmarket/arena：只展示，除资金档切换外没有按钮
  const ar = pg.arena;
  const lb = ar.leaderboard && ar.leaderboard.status !== 'missing' ? ar.leaderboard : null;
  const k0 = lb ? Object.keys(lb.tiers || {}).sort((a, b) => Number(a) - Number(b))[0] : null;
  let arOk = true;
  if (k0) {
    await waitFor(`document.querySelector('[data-testid="pmr-arena-table"]')?.dataset.tier === '${k0}'`, 20000);
    const got = await ev(`[...document.querySelectorAll('[data-testid="pmr-arena-row"]')].map((r, i) => [r.dataset.style, r.dataset.exit, document.querySelector('[data-testid="pmr-arena-ret-' + i + '"]')?.dataset.value, document.querySelector('[data-testid="pmr-arena-ret-' + i + '"]')?.className ?? ''])`);
    arOk = got.length === lb.tiers[k0].rows.length && lb.tiers[k0].rows.every((r, i) => got[i][0] === r.style && got[i][1] === r.exit && got[i][2] === sv(r.ret_mean) && toneOf(got[i][3]) === sgn(r.ret_mean));
  }
  const arBtns = await ev(`[...document.querySelectorAll('[data-testid="pmr-arena"] button')].map(b => b.dataset.testid ?? b.innerText)`);
  check('P3. 赛马近期排名 = /api/v2/postmarket/arena（红涨绿跌）；只展示：面板里除资金档切换外没有任何按钮',
    arOk && arBtns.every((x) => String(x).startsWith('pmr-arena-tab-')), `${k0 ?? '无排行'} · 按钮 ${arBtns.length} 个`);

  // P4–P6 带账户的部分（写测试库，需 QM_E2E_HOLDINGS_WRITE=1）：建测试账户、录两笔 → 选中 → 归因 / 昨日建议 / 明日观察 = 接口；URL 里只有数字 id
  if (process.env.QM_E2E_HOLDINGS_WRITE === '1') {
    const nm = `E2E-F4-${Date.now() % 100000}`;
    const acc = await apiw('POST', '/v2/holdings/accounts', { name: nm, style_preference: '均衡', capital: 300000, boards: ['MAIN', 'CHINEXT', 'STAR', 'BSE'] });
    const id = acc.body?.id;
    try {
      const buy = dates.runs[0];
      for (const [t, n] of [['600000.SH', 1000], ['300750.SZ', 100]]) {
        const px = (await api(`/stock/${t}/prices?start=${buy}&end=${buy}`)).slice(-1)[0]?.close;
        await apiw('POST', `/v2/holdings/lots?account=${id}`, { ticker: t, buy_date: buy, shares: n, price: px, fees: 5 });
      }
      await blank();                                 // 上一个页面还在算的整页请求先取消，不算进 P8
      const n0 = apiResponses.length;
      await open();
      await waitFor(`[...(document.querySelector('[data-testid="pmr-account-select"]')?.options ?? [])].some(o => o.value === '${id}')`, 30000);
      const n1 = apiResponses.length;
      await setSel('pmr-account-select', id);
      await waitFor(`document.querySelector('[data-testid="pmr-attr-total"]') && (document.querySelector('[data-testid="pmr-attribution"] [data-testid="provenance"] [data-endpoint]')?.dataset.endpoint ?? '').includes('account=${id}')`, 120000);
      await sleep(1500);
      const pmCalls = apiResponses.slice(n1).map((r) => r.url.replace(/^https?:\/\/[^/]+/, '')).filter((u) => u.startsWith('/api/v2/postmarket'));
      const fa = await api(`/v2/postmarket/${d}?account=${id}`);
      const at = fa.attribution;
      const rows = await ev(`[...document.querySelectorAll('[data-testid="pmr-attr-row"]')].map(r => [r.dataset.ticker, document.querySelector('[data-testid="pmr-attr-pnl-' + r.dataset.ticker + '"]')?.dataset.value, document.querySelector('[data-testid="pmr-attr-pnl-' + r.dataset.ticker + '"]')?.className ?? ''])`);
      const groups = await ev(`Object.fromEntries([...document.querySelectorAll('[data-testid^="pmr-group-by_"]')].filter(x => !x.dataset.testid.startsWith('pmr-group-check')).map(x => [x.dataset.testid.slice(10), [...x.querySelectorAll('[data-testid="pmr-group-row"]')].map(r => [r.dataset.group, r.querySelector('[data-value]')?.dataset.value])]))`);
      const checks = await ev(`Object.fromEntries([...document.querySelectorAll('[data-testid^="pmr-group-check-"]')].map(x => [x.dataset.testid.slice(16), x.dataset.value]))`);
      const ckEl = await ev(`({ p: document.querySelector('[data-testid="pmr-attr-checks"]')?.dataset.passed, t: document.querySelector('[data-testid="pmr-attr-checks"]')?.innerText ?? '' })`);
      const rowsOk = rows.length === at.rows.length && at.rows.every((r) => { const g = rows.find((x) => x[0] === r.ticker); return g && g[1] === sv(r.day_pnl) && toneOf(g[2]) === sgn(r.day_pnl); });
      const grpOk = Object.entries(at.groups || {}).every(([g, rs]) => JSON.stringify(groups[g]) === JSON.stringify(rs.map((x) => [x.group, sv(x.day_pnl)])) && checks[g] === sv(at.checks?.[`${g}_sum_minus_total`]));
      const totalOk = (await dvv('pmr-attr-total')) === sv(at.total_day_pnl) && toneOf(await cls('pmr-attr-total')) === sgn(at.total_day_pnl);
      check('P4. 持仓当日盈亏归因（本机账户）= /attribution：总盈亏与每只股票的当日盈亏（红涨绿跌）、三种分组的各组盈亏、每种分组“各组之和 − 总盈亏”的接口核对值与通过与否都在页面上',
        at.rows.length > 0 && rowsOk && grpOk && totalOk && ckEl.p === String(at.checks?.passed) && ckEl.t.includes(at.checks?.passed ? '通过' : '未通过'),
        `总 ${at.total_day_pnl} · ${at.rows.length} 只 · 分组 ${Object.keys(at.groups || {}).join('/')} · 核对 ${ckEl.t.slice(0, 40)}`);

      await waitFor(`document.querySelector('[data-testid^="pmr-sugg-h-"]') && !document.querySelector('[data-testid="pmr-suggestions"]').innerText.includes('读取昨日建议')`, 300000);
      const sg = fa.suggestions;
      const label = (await tx('pmr-sugg-label')) ?? '';
      const sBad = [];
      for (const hb of sg.by_horizon) for (const k of ['holdings', 'premarket', 'formal']) {
        const b = hb[k];
        if (!b) continue;
        const tid = `pmr-sugg-${hb.horizon_td}-${k}`;
        if (b.status === 'missing') { if (!String(await tx(`${tid}-reason`)).includes(b.reason)) sBad.push(`${tid} 缺失原因`); continue; }
        const s = await ev(`(() => { const e = document.querySelector('[data-testid="${tid}-summary"]'); return e ? { n: e.dataset.n, h: e.dataset.hits, r: e.dataset.rate, t: e.innerText } : null; })()`);
        if (!s || s.n !== sv(b.summary?.n) || s.h !== sv(b.summary?.hits) || s.r !== sv(b.summary?.rate) || (b.summary?.rate === null && /%/.test(s.t)) || (b.summary?.note && !s.t.includes(b.summary.note))) sBad.push(`${tid} 计数`);
        if (b.recomputed && !String(await tx(`${tid}-recomputed`)).includes(b.recomputed_note)) sBad.push(`${tid} 重算说明`);
        const nRows = await ev(`document.querySelectorAll('[data-testid="${tid}-row"]').length`);
        if (nRows !== (b.rows || []).length) sBad.push(`${tid} 行数`);
      }
      check('P5. 昨日建议 = /suggestions：页面写明“按当时数据重算，不是当时页面实际展示的版本；样本小只给计数；描述性”；每个周期 × 来源的算对数 / 样本数（样本不足不给比例并写明门槛）、重算说明、逐条结果、缺失原因 = 接口',
        /按当时数据重算，不是当时页面实际展示的版本/.test(label) && /样本小只给计数/.test(label) && /描述性/.test(label) && sBad.length === 0,
        sBad.slice(0, 3).join('、') || `${sg.by_horizon.length} 个周期一致`);

      await waitFor(`document.querySelector('[data-testid="pmr-watch-items"], [data-testid="pmr-watch-empty"], [data-testid="pmr-watch-missing"]')`, 120000);
      const wt = fa.watch;
      const items = await ev(`[...document.querySelectorAll('[data-testid="pmr-watch-item"]')].map(x => [x.dataset.ticker, x.dataset.kind, x.innerText])`);
      const wItems = wt.holdings?.items || [];
      check('P6. 明日观察 = /watch：下一交易日、观察窗口、态势与每条持仓相关事项（代码、类型、原文）',
        items.length === wItems.length && wItems.every((x, i) => items[i][0] === x.ticker && items[i][1] === x.kind && items[i][2].includes(x.text)) && String(await tx('pmr-watch')).includes(wt.next_session ?? '—'),
        `${wItems.length} 条 · 下一交易日 ${wt.next_session}`);

      const pmUrls = apiResponses.slice(n0).map((r) => r.url).filter((u) => u.includes('/api/v2/postmarket/') && u.includes('account='));
      const badUrl = pmUrls.filter((u) => !/[?&]account=\d+(&|$)/.test(u) || u.includes(encodeURIComponent(nm)) || u.includes('E2E-F4'));
      // 进页面到这里的全部盘后复盘请求：只能是整页接口（不调分部分接口）；进页面按默认账户 1 次 + 选中测试账户 1 次，不重复
      const allPm = apiResponses.slice(n0).map((r) => r.url.replace(/^https?:\/\/[^/]+/, '')).filter((u) => u.startsWith('/api/v2/postmarket'));
      const partCalls = allPm.filter((u) => !/^\/api\/v2\/postmarket\/[^/?]+(\?account=\d+)?$/.test(u));
      const mine = allPm.filter((u) => u === `/api/v2/postmarket/${d}?account=${id}`);
      check('P8. 盘后复盘页只调用整页接口：进页面 1 次（默认账户）、选中账户后 1 次，不调分部分接口、不重复（D2 Judge：每次请求都重建参考数据、重复做 B4 诊断与 D1 重算）',
        partCalls.length === 0 && mine.length === 1 && allPm.length <= 2 && pmCalls.length >= 1, allPm.join('、') || '没有请求');
      check('P7. 带账户的复盘请求在 URL 里只有账户的数字 id（账户名不进地址栏 / 访问日志）', pmUrls.length >= 1 && badUrl.length === 0, `${pmUrls.length} 个带账户的请求${badUrl.length ? '，违规：' + badUrl[0] : ''}`);
    } finally {
      if (id) await apiw('DELETE', `/v2/holdings/accounts/${id}?confirm=true`);
    }
  } else {
    check('P4. 持仓归因 / 昨日建议 / 明日观察的核对需要 QM_E2E_HOLDINGS_WRITE=1（确认后端用的是测试库）', false, '未设置，没有执行');
  }

  // PW 构造：没有接口（404）、接口出错（500）、缺数据与恒等式不通过
  const pat = { patterns: [{ urlPattern: '*/api/v2/postmarket/*', requestStage: 'Response' }] };
  for (const [code, must, name] of [[404, '404', 'PW1. 构造后端没有盘后复盘接口（404）'], [500, '读取', 'PW2. 构造盘后复盘接口出错（500）']]) {
    setRewrite((url) => (/\/api\/v2\/postmarket\//.test(url) ? { __status: code, body: { detail: code === 404 ? 'Not Found' : '测试构造的内部错误' } } : undefined));
    await send('Fetch.enable', pat);
    let u = null;
    try {
      await open();
      await waitFor(`['pmr-market', 'pmr-hitrates', 'pmr-arena'].every(t => /失败|404/.test(document.querySelector('[data-testid="' + t + '"]')?.innerText ?? ''))`, 30000);
      u = await ev(`({ txt: ['pmr-market', 'pmr-hitrates', 'pmr-arena'].map(t => document.querySelector('[data-testid="' + t + '"]')?.innerText ?? ''),
        vals: [...document.querySelectorAll('[data-testid="postmarket-view"] [data-value]')].filter(x => x.dataset.value !== '').length,
        rows: document.querySelectorAll('[data-testid="pmr-index-row"], [data-testid="pmr-attr-row"], [data-testid="pmr-arena-row"]').length })`);
    } finally {
      setRewrite(null);
      await send('Fetch.disable');
    }
    const okTxt = u && (code === 404 ? u.txt.every((t) => t.includes('这一天没有') || t.includes('404')) : u.txt.every((t) => t.includes('失败') && t.includes('500')));
    check(`${name}：每个面板如实说明（${code === 404 ? '404 没有这项' : '读取失败 + 500'}），没有任何带数值的格子或结果行`, !!okTxt && u.vals === 0 && u.rows === 0,
      u ? `带数值 ${u.vals} · 结果行 ${u.rows} · ${u.txt[0].slice(0, 50)}` : '没有出现');
  }
  // PW3 缺数据 / 恒等式不通过：市场回顾的广度与涨跌停缺失、态势缺失；命中率四维缺失、F7 缺失、规则全部样本不足；赛马没有排行
  setRewrite((url, j) => {
    if (!/\/api\/v2\/postmarket\/[^/?]+(\?|$)/.test(url) || !j.market) return undefined;
    const m = j.market;
    const h = j.hitrates || {};
    return { ...j,
      market: { ...m, breadth: { status: 'missing', reason: '构造：没有广度' }, limits: { status: 'missing', reason: '构造：没有涨跌停' }, regime: { status: 'missing', reason: '构造：没有态势' }, indices: m.indices.map((x, i) => (i === 0 ? { ...x, ret_1d: null, close: null } : x)) },
      hitrates: { ...h, pillars: { status: 'missing', reason: '构造：那天没有四维评分' }, f7_by_role: { status: 'missing', reason: '构造：没有 F7 声明' }, agents: { ...h.agents, rules: Object.fromEntries(Object.entries(h.agents?.rules || { r: {} }).map(([k, v]) => [k, { ...v, n: 3, hits: 2, rate: null, note: '构造：样本 3 < 30，只给计数' }])) } },
      arena: { ...(j.arena || {}), leaderboard: { status: 'missing', reason: '构造：还没有赛马报告' } } };
  });
  await send('Fetch.enable', pat);
  let w3 = null;
  let shown3 = false;
  const first = Array.isArray(mk.indices) && mk.indices[0] ? mk.indices[0].code : '';
  try {
    await open();
    // U14（F4 Judge §8.2）：等不到缺数据说明时判 FAIL 并结束 P 组（原来继续往下读 null，TypeError 让整个脚本崩掉）
    shown3 = await waitFor(`document.querySelector('[data-testid="pmr-breadth-missing"]') && document.querySelector('[data-testid="pmr-hit-pillars-missing"]') && document.querySelector('[data-testid="pmr-arena-missing"]')`, 60000);
    if (shown3) w3 = await ev(`(() => { const q = (t) => document.querySelector('[data-testid="' + t + '"]')?.innerText ?? '';
      return { br: q('pmr-breadth-missing'), lm: q('pmr-limits-missing'), rg: q('pmr-regime'), close: q('pmr-idx-close-${first}'), r1: q('pmr-idx-1d-${first}'), r1c: document.querySelector('[data-testid="pmr-idx-1d-${first}"]')?.className ?? '',
        pil: q('pmr-hit-pillars-missing'), f7: q('pmr-hit-f7-missing'), arena: q('pmr-arena-missing'),
        rates: [...document.querySelectorAll('[data-testid^="pmr-hit-a-"][data-testid$="-rate"]')].map(x => x.innerText.trim()), notes: document.querySelector('[data-testid="pmr-hit-agents"]')?.innerText ?? '' }; })()`);
  } finally {
    setRewrite(null);
    await send('Fetch.disable');
  }
  if (!shown3 || !w3) {
    check('PW3. 构造缺数据：广度 / 涨跌停 / 四维命中率 / 赛马的缺失说明', false, '60 s 内页面没有出现缺失说明（广度 / 四维命中率 / 赛马），P 组到此结束');
    return;
  }
  check('PW3. 构造缺数据：广度 / 涨跌停 / 态势 / 四维命中率 / F7 / 赛马缺失都照写原因；缺收盘与当日涨跌的指数显示 — 且不着色；规则样本不足只显示计数（命中率 —）和门槛说明',
    !!w3 && w3.br.includes('构造：没有广度') && w3.lm.includes('构造：没有涨跌停') && w3.rg.includes('构造：没有态势') && w3.close?.trim() === '—' && w3.r1?.trim() === '—' && toneOf(w3.r1c) === 0
      && w3.pil.includes('构造：那天没有四维评分') && w3.f7.includes('构造：没有 F7 声明') && w3.arena.includes('构造：还没有赛马报告') && w3.rates.length > 0 && w3.rates.every((x) => x === '—') && w3.notes.includes('只给计数'),
    w3 ? JSON.stringify(w3).slice(0, 260) : '没有出现');
  // PW4 恒等式不通过（构造）：页面照接口显示“未通过”和各组之和的偏差，不自己改数
  if (process.env.QM_E2E_HOLDINGS_WRITE === '1') {
    const acc = await apiw('POST', '/v2/holdings/accounts', { name: `E2E-F4b-${Date.now() % 100000}`, style_preference: '均衡', capital: 100000, boards: ['MAIN'] });
    const id = acc.body?.id;
    try {
      const px = (await api(`/stock/600000.SH/prices?start=${dates.runs[0]}&end=${dates.runs[0]}`)).slice(-1)[0]?.close;
      await apiw('POST', `/v2/holdings/lots?account=${id}`, { ticker: '600000.SH', buy_date: dates.runs[0], shares: 1000, price: px, fees: 5 });
      setRewrite((url, j) => (/\/api\/v2\/postmarket\/[^/?]+\?account=/.test(url) && j.attribution?.checks ? { ...j, attribution: { ...j.attribution, checks: { ...j.attribution.checks, by_board_sum_minus_total: 12.34, passed: false } } } : undefined));
      await send('Fetch.enable', pat);
      let w4 = null;
      let why4 = null;
      try {
        await open();
        // U14：每一步等不到都判 FAIL 并结束（不再带着 null 往下走）
        if (!(await waitFor(`[...(document.querySelector('[data-testid="pmr-account-select"]')?.options ?? [])].some(o => o.value === '${id}')`, 30000))) why4 = '30 s 内账户下拉框里没有测试账户';
        else {
          await setSel('pmr-account-select', id);
          if (!(await waitFor(`document.querySelector('[data-testid="pmr-attr-checks"]')?.dataset.passed === 'false'`, 120000))) why4 = '120 s 内没有出现“未通过”的恒等式核对';
          else w4 = await ev(`({ t: document.querySelector('[data-testid="pmr-attr-checks"]')?.innerText ?? '', cls: document.querySelector('[data-testid="pmr-attr-checks"]')?.className ?? '', b: document.querySelector('[data-testid="pmr-group-check-by_board"]')?.dataset.value ?? null })`);
        }
      } finally {
        setRewrite(null);
        await send('Fetch.disable');
      }
      if (why4 || !w4) {
        check('PW4. 构造归因恒等式不通过：页面照接口写“未通过”', false, `${why4 ?? '没有读到页面'}，P 组到此结束`);
        return;
      }
      check('PW4. 构造归因恒等式不通过：页面照接口写“未通过”（红色）并显示按板块“各组之和 − 总盈亏 = 12.34”，不自己改数', !!w4 && w4.t.includes('未通过') && /rose/.test(w4.cls) && w4.b === '12.34', w4 ? `${w4.t.slice(0, 40)} · 偏差 ${w4.b}` : '没有出现');
    } finally {
      if (id) await apiw('DELETE', `/v2/holdings/accounts/${id}?confirm=true`);
    }
  }
  await send('Page.navigate', { url: APP + '/' });
  await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 20000);
}

// ================================================================ A 系列：策略实验室 · 多策略赛马（F3）——页面数字 = /api/v2/arena/*；措辞照登记；构造空矩阵 / 单档 / 缺字段
// 期望按 V2-G2 的登记原文与 Judge P3.2-G3 独立写在这里：结论只用“检测到 / 未检测到”，不写“无效 / 更差 / 最优”之类；描述性部分每一块都带“未校正多重比较”提示；排行榜不提供任何操作。
const FORBIDDEN_WORDS = /无效|更差|最优|胜出|胜率|赢家|切换到|采用这个|采用第一/;
const ppTxt = (v) => (Number.isFinite(v) ? `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v * 100).toFixed(2)}pp` : '—');

async function arenaChecks({ ev, waitFor, send, setRewrite, apiResponses }) {
  const tx = (tid) => ev(`document.querySelector('[data-testid="${tid}"]')?.innerText ?? null`);
  const dvv = (tid) => ev(`document.querySelector('[data-testid="${tid}"]')?.dataset.value ?? null`);
  const setVal = (tid, v) => ev(`(() => { const el = document.querySelector('[data-testid="${tid}"]'); if (!el) return false;
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(el, ${JSON.stringify(String(v))});
    el.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
  const click = (tid) => ev(`(() => { const el = document.querySelector('[data-testid="${tid}"]'); if (!el) return false; el.click(); return true; })()`);
  const openArena = async () => {
    await send('Page.navigate', { url: APP + '/' });
    await waitFor(`document.querySelector('[data-testid="nav-arena"]')`, 20000);
    await click('nav-arena');
    await waitFor(`document.querySelector('[data-testid="arena-view"]')`, 15000);
  };
  const confR = await fetch(`${APP}/api/v2/arena/confirmatory`);
  await openArena();
  if (confR.status === 404) {
    const ok = await waitFor(`document.querySelector('[data-testid="ar-confirmatory"]')?.innerText.includes('404')`, 15000);
    check('A0. 后端没有赛马接口：赛马页如实说明 404，不显示任何结果', ok && !(await ev(`!!document.querySelector('[data-testid="ar-conf-row"]')`)));
    check('A*. 赛马页的数值核对需要挂载了 /api/v2/arena 的 V2 后端（例如 8790）', false, '在 V2 后端上重跑');
    return;
  }
  const conf = await confR.json();
  const cfg = await api('/v2/arena/configs');
  await waitFor(`document.querySelectorAll('[data-testid="ar-conf-row"]').length === ${conf.results.length} || document.querySelector('[data-testid="ar-conf-empty"]')`, 30000);

  // A1 确认性比较 = /confirmatory；措辞照登记原文；必写的定位与功效说明
  const rows = conf.results;
  const pg = await ev(`[...document.querySelectorAll('[data-testid="ar-conf-row"]')].map(r => { const id = r.dataset.id; const q = (p) => document.querySelector('[data-testid="' + p + id + '"]');
    return { id, theta: q('ar-conf-theta-')?.dataset.value, thetaTxt: q('ar-conf-theta-')?.innerText, thetaCls: q('ar-conf-theta-')?.className ?? '', p: q('ar-conf-p-')?.dataset.value, pTxt: q('ar-conf-p-')?.innerText,
      th: q('ar-conf-holm-th-')?.dataset.value, rej: q('ar-conf-holm-')?.dataset.reject, status: q('ar-conf-status-')?.innerText, concl: q('ar-conf-conclusion-')?.innerText,
      ci95: q('ar-conf-ci95-')?.innerText, ci9875: q('ar-conf-ci9875-')?.innerText, sample: q('ar-conf-sample-')?.innerText, mde: q('ar-conf-mde-')?.dataset.value }; })`);
  const ciTxt = (ci) => (Array.isArray(ci) && ci.length === 2 ? `[${ci.map((x) => (Number.isFinite(x) ? `${x > 0 ? '+' : x < 0 ? '−' : ''}${Math.abs(x * 100).toFixed(1)}pp` : '—')).join(', ')}]` : '—');
  const badConf = rows.filter((r) => {
    const x = pg.find((y) => y.id === r.id);
    return !x || x.theta !== sv(r.main?.theta) || x.thetaTxt !== ppTxt(r.main?.theta) || toneOf(x.thetaCls) !== sgn(r.main?.theta) || x.p !== sv(r.main?.p_one_sided)
      || !x.pTxt.startsWith(Number.isFinite(r.main?.p_one_sided) ? r.main.p_one_sided.toFixed(3) : '—') || x.th !== sv(r.holm?.threshold) || x.rej !== String(Boolean(r.holm?.reject))
      || x.status !== r.status || x.concl !== r.conclusion || x.ci95 !== ciTxt(r.main?.ci95) || x.ci9875 !== ciTxt(r.main?.['ci98.75'])
      || !x.sample.includes(r.diagnostics?.common_start ?? '—') || !x.sample.replace(/,/g, '').includes(String(r.diagnostics?.n_days ?? '')) || x.mde !== sv(r.mde?.['alpha_0.05']);
  });
  const mdes = rows.map((r) => r.mde?.['alpha_0.05']).filter(Number.isFinite);
  const mdeWant = mdes.length ? `${(Math.min(...mdes) * 100).toFixed(1)}–${(Math.max(...mdes) * 100).toFixed(1)}pp` : '—';
  const caveat = (await tx('ar-conf-caveat')) ?? '';
  const statuses = [...new Set(rows.map((r) => r.status))];
  const summary = (await tx('ar-conf-summary')) ?? '';
  const fullText = (await ev(`document.querySelector('[data-testid="arena-view"]')?.innerText ?? ''`)) ?? '';
  check('A1. 确认性比较 = /api/v2/arena/confirmatory：每档 θ（配色）、单侧 p、Holm 阈值与是否拒绝、结论与结论全文（照登记原文）、双侧 95% / 98.75%（展示用）、共同样本、MDE',
    rows.length > 0 && pg.length === rows.length && badConf.length === 0, badConf.length ? `不符：${badConf[0].id} ${JSON.stringify(pg.find((y) => y.id === badConf[0].id))}` : pg.map((x) => `${x.id} ${x.thetaTxt} p=${x.p?.slice(0, 5)} ${x.status}`).join(' · '));
  check('A1b. 确认性比较的定位照实写：“历史增量检验，不是独立样本确认；检验功效低（MDE 约年化 x–ypp），未检测到不等于没有效应”（x、y 来自接口的 mde）；汇总行用接口的结论原文；接口的定位原文、判定规则原文都在页面上',
    caveat.includes('历史增量检验，不是独立样本确认') && caveat.includes(`MDE 约年化 ${mdeWant}`) && caveat.includes('未检测到不等于没有效应')
      && summary.startsWith(`${rows.length} 档`) && statuses.every((s) => summary.includes(s)) && (!conf.positioning || fullText.includes(conf.positioning.slice(0, 40)))
      && (!conf.rules || (await ev(`document.querySelector('[data-testid="ar-conf-rules"]')?.textContent ?? ''`)) === conf.rules),
    `${summary} · ${caveat.slice(0, 60)}…`);
  const staleSpec = rows.some((r) => r.spec?.success && fullText.includes(r.spec.success.slice(0, 12)));
  check('A1c. 页面没有超出登记的措辞（“无效 / 更差 / 最优 / 胜率 / 切换到”），也不显示已被改动 5 替换的旧判定文字（spec.success：“95% 区间下限 > 0 → 写检测到”）',
    !FORBIDDEN_WORDS.test(fullText) && !staleSpec, `${fullText.match(FORBIDDEN_WORDS)?.[0] ?? '无违规措辞'} · 旧判定文字${staleSpec ? '出现了' : '没有出现'}`);
  const est = await ev(`[...document.querySelectorAll('[data-testid="ar-est-row"]')].map(r => { const id = r.dataset.id; const v = (p) => document.querySelector('[data-testid="' + p + id + '"]')?.dataset.value ?? null;
    return { id, cagr: v('ar-est-cagr-'), tw: v('ar-est-tw-'), mdd: v('ar-est-mdd-'), cash: v('ar-est-cash-') }; })`);
  const estOk = rows.every((r) => { const x = est.find((y) => y.id === r.id); const e = r.estimands || {};
    return x && x.cagr === sv(e.cagr_diff) && x.tw === sv(e.terminal_wealth_diff) && x.mdd === sv(e.max_drawdown_diff) && x.cash === sv(e.avg_cash_diff); });
  const rwTxt = await tx('ar-conf-rw');
  const rwWant = conf.joint?.romano_wolf ? (conf.joint.romano_wolf.rejected?.length ? conf.joint.romano_wolf.rejected.join('、') : '无') : '—';
  check('A1d. 必须同时报告的估计对象（年化复利差、终值差、最大回撤差、平均现金差）与敏感性（Romano–Wolf、各块长下 Holm）= 接口', estOk && rwTxt === rwWant,
    `${est.length} 档 · Romano–Wolf 拒绝：${rwTxt}`);

  // A2 描述性部分每一块都带提示
  const notes = await ev(`['ar-nav-note', 'ar-metrics-note', 'ar-segments-note', 'ar-lb-note'].map(t => [t, document.querySelector('[data-testid="' + t + '"]')?.innerText ?? ''])`);
  check('A2. 描述性部分（同屏净值、指标表、市场阶段分段、排行榜）每一块都写“未校正多重比较，只能作为待验证的假设”',
    notes.every(([, t]) => t.includes('未校正多重比较') && t.includes('只能作为待验证的假设')), notes.filter(([, t]) => !t.includes('未校正多重比较')).map(([k]) => k).join('、') || '4 块都有');

  // A3 指标表 = /report（四张表，按资金档）
  const tiers = Object.keys(cfg.tiers || {}).map(Number).sort((a, b) => a - b);
  const aum = tiers[0];
  const COLS = { style_effect: ['ann_return_median', 'ann_return_min', 'ann_return_max', 'max_drawdown_median', 'sharpe_median', 'excess_ann_vs_pool_median', 'turnover_ann_median', 'cost_share_of_aum_median', 'avg_cash_share_median'],
    exit_effect: ['n_phases', 'd_ann_return_median', 'd_max_drawdown_median', 'd_sharpe_median', 'd_cost_share_of_aum_median', 'd_avg_cash_share_median'],
    n_effect: ['n', 'ann_return_median', 'max_drawdown_median', 'sharpe_median', 'turnover_ann_median', 'cost_share_of_aum_median'],
    step_effect: ['step4_ann_return_median', 'step2_ann_return_median', 'd_ann_return_median', 'd_turnover_ann_median', 'd_cost_share_of_aum_median'] };
  const mtBad = [];
  for (const [t, cols] of Object.entries(COLS)) {
    const rep = await api(`/v2/arena/report?table=${t}&aum=${aum}`);
    await click(`ar-mt-tab-${t}`);
    await waitFor(`document.querySelector('[data-testid="ar-metrics-table"]')?.dataset.table === '${t}' && Number(document.querySelector('[data-testid="ar-metrics-table"]')?.dataset.n) === ${rep.rows.length}`, 20000);
    const got = await ev(`[...document.querySelectorAll('[data-testid="ar-mt-row"]')].map((r, i) => ({ s: r.dataset.style, e: r.dataset.exit, v: ${JSON.stringify(cols)}.map(c => document.querySelector('[data-testid="ar-mt-' + i + '-' + c + '"]')?.dataset.value ?? null) }))`);
    rep.rows.forEach((r, i) => { const g = got[i];
      if (!g || g.s !== String(r.style ?? '') || g.e !== String(r.exit ?? '') || JSON.stringify(g.v) !== JSON.stringify(cols.map((c) => sv(r[c])))) mtBad.push(`${t} 第 ${i} 行`); });
    if (got.length !== rep.rows.length) mtBad.push(`${t} 行数 ${got.length} ≠ ${rep.rows.length}`);
  }
  check(`A3. 指标表（${aum} 档）：风格 × 退出、退出规则 − X0、持股数、调仓周期四张表的行（顺序照接口）与每个数 = /api/v2/arena/report`, mtBad.length === 0, mtBad.slice(0, 3).join('；') || '四张表一致');

  // A4 市场阶段分段 = /report?table=segments
  const seg = await api(`/v2/arena/report?table=segments&aum=${aum}&limit=20000`);
  const segs = [...new Set(seg.rows.map((r) => r.segmentation))];
  const segBad = [];
  for (const sg of segs) {
    await click(`ar-seg-tab-${sg}`);
    await waitFor(`document.querySelector('[data-testid="ar-seg-table"]')?.dataset.seg === '${sg}'`, 10000);
    const cells = await ev(`Object.fromEntries([...document.querySelectorAll('[data-testid^="ar-seg-"][data-ann]')].map(x => [x.dataset.testid, [x.dataset.ann, x.dataset.ex, x.dataset.days]]))`);
    for (const r of seg.rows.filter((x) => x.segmentation === sg)) {
      const c = cells[`ar-seg-${r.style}-${r.exit}-n${r.n ?? ''}-s${r.step ?? ''}-${r.window ?? ''}-${r.label}`];
      if (!c || c[0] !== sv(r.ann_return_median) || c[1] !== sv(r.mean_daily_excess_ann_median) || c[2] !== sv(r.days_median)) segBad.push(`${sg} ${r.style}/${r.exit}/${r.label}`);
    }
  }
  check(`A4. 市场阶段分段（${aum} 档，${segs.length} 种划分）：每个风格 × 退出 × 阶段的年化、日均超额 × 252、天数（中位）= 接口`, segs.length > 0 && segBad.length === 0, segBad.slice(0, 3).join('；') || `${seg.rows.length} 格一致`);

  // A5 排行榜 = /leaderboard；只展示，没有任何操作
  const lb = await api('/v2/arena/leaderboard');
  const lbBad = [];
  for (const [k, t] of Object.entries(lb.tiers)) {
    await click(`ar-lb-tab-${k}`);
    await waitFor(`document.querySelector('[data-testid="ar-lb-table"]')?.dataset.tier === '${k}'`, 10000);
    const got = await ev(`[...document.querySelectorAll('[data-testid="ar-lb-row"]')].map((r, i) => ({ s: r.dataset.style, e: r.dataset.exit, rank: document.querySelector('[data-testid="ar-lb-rank-' + i + '"]')?.innerText, ret: document.querySelector('[data-testid="ar-lb-ret-' + i + '"]')?.dataset.value, cls: document.querySelector('[data-testid="ar-lb-ret-' + i + '"]')?.className ?? '' }))`);
    t.rows.forEach((r, i) => { const g = got[i];
      if (!g || g.s !== r.style || g.e !== r.exit || numOf(g.rank) !== r.rank || g.ret !== sv(r.ret_mean) || toneOf(g.cls) !== sgn(r.ret_mean)) lbBad.push(`${k} 第 ${i} 行`); });
    if (got.length !== t.rows.length) lbBad.push(`${k} 行数`);
  }
  const lbButtons = await ev(`[...document.querySelectorAll('[data-testid="ar-leaderboard"] button')].map(b => b.dataset.testid ?? b.innerText)`);
  const lbSrc = await ev(`(() => { const e = document.querySelector('[data-testid="ar-lb-source"]'); return e ? { s: e.dataset.source, a: e.dataset.asof, t: e.innerText } : null; })()`);
  const lbSrcOk = !!lbSrc && lbSrc.s === String(lb.source ?? '') && lbSrc.a === String(lb.as_of ?? '') && (lb.source !== 'daily' || lbSrc.t.includes(`每日增量（as_of ${lb.as_of}）`));
  if (!lbSrcOk) lbBad.push(`来源 / as_of 不符：页面 ${JSON.stringify(lbSrc)}，接口 ${lb.source} / ${lb.as_of}`);
  check('A5. 近 20 日排行榜：来源（每日增量 / G3 报告）与 as_of、每档的名次、风格、退出、净收益（红涨绿跌）= /api/v2/arena/leaderboard；面板里除资金档切换外没有任何按钮（不提供“切换到第一名”之类操作）',
    lbBad.length === 0 && Object.keys(lb.tiers).length > 0 && lbButtons.every((x) => String(x).startsWith('ar-lb-tab-')), lbBad.slice(0, 3).join('；') || `${Object.keys(lb.tiers).length} 档一致；按钮 ${lbButtons.length} 个都是资金档切换`);

  // A6 同屏净值：选 3 个组合（含 LE 与 L 两种窗口）→ 共同区间、归一化、区间收益（红涨绿跌）= 由 /run/{key} 的逐日总资产算出；指标 = summary.metrics；超过上限不能再加
  const runs = await api(`/v2/arena/runs?set=matrix&aum=${aum}`);
  const pickKeys = [];
  for (const want of [(c) => c.window === 'LE' && c.exit === 'X1', (c) => c.window === 'LE' && c.exit === 'X0', (c) => c.window === 'L' && c.style === 'DEF']) {
    const r = runs.runs.find((x) => want(x.config) && !pickKeys.includes(x.key));
    if (r) pickKeys.push(r.key);
  }
  // 先等选择器就绪、候选 key 完整（没有空字段造成的连续下划线）；任何一步失败都直接判 FAIL 并写明，不再继续点击（F3 Judge B1）
  const pickerOk = await waitFor(`document.querySelector('[data-testid="ar-nav-picker"]') && !/__/.test(document.querySelector('[data-testid="ar-nav-add"]')?.dataset.candidate ?? '__')`, 60000);
  const navSteps = [];
  if (!pickerOk) navSteps.push('60 s 内同屏净值的选择器没有就绪');
  for (const k of pickerOk ? pickKeys : []) {
    const c = runs.runs.find((x) => x.key === k).config;
    const setOk = [];
    for (const f of ['window', 'style', 'exit', 'n', 'step', 'phase']) setOk.push(await setVal(`ar-pick-${f}`, c[f]));
    if (setOk.includes(false)) { navSteps.push(`${k}：下拉框不存在`); break; }
    const ready = await waitFor(`document.querySelector('[data-testid="ar-nav-add"]')?.dataset.candidate === ${JSON.stringify(k)} && !document.querySelector('[data-testid="ar-nav-add"]')?.disabled`, 10000);
    if (!ready) { navSteps.push(`${k}：候选没有变成这个组合（${await ev(`document.querySelector('[data-testid="ar-nav-add"]')?.dataset.candidate ?? '无按钮'`)}）`); break; }
    await click('ar-nav-add');
    if (!(await waitFor(`document.querySelector('[data-testid="ar-nav-row"][data-key="${k}"]')`, 10000))) { navSteps.push(`${k}：点“加入对比”后没有出现在表里`); break; }
  }
  if (navSteps.length) {
    check('A6. 同屏净值：选组合的步骤', false, navSteps.join('；'));
    check('A6b. 同屏净值最多 N 个组合', false, '前一步没有完成，跳过');
  } else {
  await waitFor(`document.querySelectorAll('[data-testid="ar-nav-row"]').length === ${pickKeys.length} && document.querySelector('[data-testid="ar-nav-common"]') && ${JSON.stringify(pickKeys)}.every(k => document.querySelector('[data-testid="ar-nav-pr-' + k + '"]')?.dataset.value)`, 60000);
  const rowKeys = await ev(`[...document.querySelectorAll('[data-testid="ar-nav-row"]')].map(r => r.dataset.key)`);
  if (JSON.stringify(rowKeys) !== JSON.stringify(pickKeys)) console.log('A6 debug rows', JSON.stringify(rowKeys), 'want', JSON.stringify(pickKeys));
  const details = await Promise.all(pickKeys.map((k) => api(`/v2/arena/run/${encodeURIComponent(k)}`)));
  const maps = details.map((dd) => new Map(dd.nav.filter((p) => Number.isFinite(p.equity) && p.equity > 0).map((p) => [p.date.slice(0, 10), p.equity])));
  const common = [...maps[0].keys()].filter((dt) => maps.every((m) => m.has(dt))).sort();
  const navBad = [];
  const pc = await ev(`({ start: document.querySelector('[data-testid="ar-nav-common"]')?.dataset.start, end: document.querySelector('[data-testid="ar-nav-common"]')?.dataset.end, n: Number(document.querySelector('[data-testid="ar-nav-common"]')?.dataset.n) })`);
  if (pc.start !== common[0] || pc.end !== common[common.length - 1] || pc.n !== common.length) navBad.push(`共同区间 ${JSON.stringify(pc)} ≠ ${common[0]}~${common[common.length - 1]}/${common.length}`);
  for (const [i, k] of pickKeys.entries()) {
    const want = maps[i].get(common[common.length - 1]) / maps[i].get(common[0]) - 1;
    const got = Number(await dvv(`ar-nav-pr-${k}`));
    const cls = await ev(`document.querySelector('[data-testid="ar-nav-pr-${k}"]')?.className ?? ''`);
    const m = details[i].summary.metrics;
    if (!(Math.abs(got - want) < 1e-12) || toneOf(cls) !== sgn(want)) navBad.push(`${k} 区间收益 ${got} ≠ ${want}`);
    if ((await dvv(`ar-nav-tr-${k}`)) !== sv(m.total_return) || (await dvv(`ar-nav-ann-${k}`)) !== sv(m.ann_return) || (await dvv(`ar-nav-mdd-${k}`)) !== sv(m.max_drawdown) || (await dvv(`ar-nav-sharpe-${k}`)) !== sv(m.sharpe)) navBad.push(`${k} 指标`);
  }
  const chart = await ev(`(() => { const el = document.querySelector('[data-testid="ar-nav"] canvas'); if (!el) return 0; const d = el.getContext('2d').getImageData(0, 0, el.width, el.height).data; let n = 0; for (let i = 0; i < d.length; i += 64) if (d[i + 3] > 0) n++; return n; })()`);
  check(`A6. 同屏净值：选 ${pickKeys.length} 个组合（LE / L 两种窗口）→ 共同区间与天数、以共同起点为 1 的区间收益（红涨绿跌）= 由 /run/{key} 的逐日总资产算出；全窗口指标 = summary.metrics；图已绘制`,
    pickKeys.length === 3 && navBad.length === 0 && chart > 50, navBad.slice(0, 3).join('；') || `${common[0]} ~ ${common[common.length - 1]}（${common.length} 天）· 像素 ${chart}`);
  // 加到上限：再加 3 个后“加入对比”不可点，并说明上限
  const more = runs.runs.filter((x) => !pickKeys.includes(x.key)).slice(0, 4);
  let added = pickKeys.length;
  for (const r of more) {
    for (const f of ['window', 'style', 'exit', 'n', 'step', 'phase']) await setVal(`ar-pick-${f}`, r.config[f]);
    if (!(await waitFor(`document.querySelector('[data-testid="ar-nav-add"]')?.dataset.candidate === ${JSON.stringify(r.key)}`, 10000))) continue;
    const dis = await ev(`document.querySelector('[data-testid="ar-nav-add"]')?.disabled`);
    if (!dis) { await click('ar-nav-add'); added += 1; }
  }
  const nRows = await ev(`document.querySelectorAll('[data-testid="ar-nav-row"]').length`);
  const msg = (await tx('ar-nav-pick-msg')) ?? '';
  const maxN = Number((await tx('ar-nav'))?.match(/最多 (\d+) 个组合/)?.[1]);
  check('A6b. 同屏净值最多 N 个组合：加满后“加入对比”不可点、写明“先移除一个”，表格行数 = N；移除一个后恢复',
    Number.isFinite(maxN) && nRows === maxN && /先移除一个/.test(msg) && (await ev(`document.querySelector('[data-testid="ar-nav-add"]')?.disabled`)),
    `上限 ${maxN} · 行数 ${nRows} · ${msg}`);
  await click(`ar-nav-remove-${pickKeys[0]}`);
  await waitFor(`document.querySelectorAll('[data-testid="ar-nav-row"]').length === ${maxN - 1}`, 5000);
  }

  // AW 构造：空矩阵、单档、缺字段
  const arPat = { patterns: [{ urlPattern: '*/api/v2/arena/*', requestStage: 'Response' }] };
  const why = '测试构造：还没有矩阵结果';
  setRewrite((url, j) => {
    if (/\/api\/v2\/arena\/confirmatory/.test(url)) return { ...j, results: [], joint: null, rules: null, positioning: null, empty_reason: why };
    if (/\/api\/v2\/arena\/leaderboard/.test(url)) return { batch: null, report: null, tiers: {}, empty_reason: why };
    if (/\/api\/v2\/arena\/runs/.test(url)) return { ...j, batch: null, batches: [], n: 0, runs: [], empty_reason: why };
    if (/\/api\/v2\/arena\/report/.test(url)) return { batch: null, report: null, table: j.table, rows: [], empty_reason: why };
    return undefined;
  });
  await send('Fetch.enable', arPat);
  let w1 = null;
  try {
    await openArena();
    await waitFor(`document.querySelector('[data-testid="ar-conf-empty"]') && document.querySelector('[data-testid="ar-lb-empty"]') && document.querySelector('[data-testid="ar-nav-empty"]') && document.querySelector('[data-testid="ar-metrics-empty"]') && document.querySelector('[data-testid="ar-segments-empty"]')`, 60000);
    w1 = await ev(`({ txt: ['ar-conf-empty', 'ar-lb-empty', 'ar-nav-empty', 'ar-metrics-empty', 'ar-segments-empty'].map(t => document.querySelector('[data-testid="' + t + '"]')?.innerText ?? ''),
      rows: document.querySelectorAll('[data-testid="ar-conf-row"], [data-testid="ar-lb-row"], [data-testid="ar-mt-row"], [data-testid="ar-seg-row"]').length,
      vals: [...document.querySelectorAll('[data-testid="arena-view"] [data-value]')].filter(x => x.dataset.value !== '').length, canvas: document.querySelectorAll('[data-testid="arena-view"] canvas').length })`);
  } finally {
    setRewrite(null);
    await send('Fetch.disable');
  }
  check('AW1. 构造空矩阵：确认性比较、排行榜、同屏净值、指标表、分段都如实写出接口的 empty_reason，不出现任何结果行、带数值的格子或图',
    !!w1 && w1.txt.every((t) => t.includes(why)) && w1.rows === 0 && w1.vals === 0 && w1.canvas === 0, w1 ? `结果行 ${w1.rows} · 带数值的格子 ${w1.vals} · 图 ${w1.canvas}${w1.txt.some((t) => !t.includes(why)) ? ' · 说明不符：' + JSON.stringify(w1.txt.map((t) => t.slice(0, 40))) : ''}` : '没有出现');

  const one = conf.results[0];
  const lbKey = Object.keys(lb.tiers)[0];
  setRewrite((url, j) => {
    if (/\/api\/v2\/arena\/confirmatory/.test(url)) {
      const r0 = JSON.parse(JSON.stringify(j.results[0]));
      r0.main = { ...r0.main, theta: null, p_one_sided: null, p_mc_se: null, ci95: null };
      delete r0.mde;
      r0.holm = null;
      delete r0.estimands;
      return { ...j, results: [r0], joint: { ...j.joint, romano_wolf: null } };
    }
    if (/\/api\/v2\/arena\/leaderboard/.test(url)) {
      const t = JSON.parse(JSON.stringify(j.tiers[lbKey]));
      t.rows[0].ret_mean = null;
      delete t.rows[0].ret_by_phase;
      return { ...j, tiers: { [lbKey]: t } };
    }
    return undefined;
  });
  await send('Fetch.enable', arPat);
  let w2 = null;
  try {
    await openArena();
    await waitFor(`document.querySelectorAll('[data-testid="ar-conf-row"]').length === 1 && document.querySelector('[data-testid="ar-lb-table"]')`, 30000);
    w2 = await ev(`(() => { const id = ${JSON.stringify(one.id)}; const q = (p) => document.querySelector('[data-testid="' + p + '"]');
      return { n: document.querySelectorAll('[data-testid="ar-conf-row"]').length, summary: q('ar-conf-summary')?.innerText ?? '', theta: q('ar-conf-theta-' + id)?.innerText, p: q('ar-conf-p-' + id)?.innerText,
        holm: q('ar-conf-holm-' + id)?.innerText, th: q('ar-conf-holm-th-' + id)?.innerText, ci: q('ar-conf-ci95-' + id)?.innerText, mde: q('ar-conf-mde-' + id)?.innerText, cav: q('ar-conf-mde')?.innerText,
        est: ['ar-est-cagr-', 'ar-est-tw-', 'ar-est-mdd-', 'ar-est-cash-'].map(p => q(p + id)?.innerText), rw: q('ar-conf-rw')?.innerText, status: q('ar-conf-status-' + id)?.innerText,
        lbTabs: document.querySelectorAll('[data-testid^="ar-lb-tab-"]').length, ret0: q('ar-lb-ret-0')?.innerText, ph0: q('ar-lb-phases-0')?.innerText }; })()`);
  } finally {
    setRewrite(null);
    await send('Fetch.disable');
  }
  const dash = (x) => String(x ?? '').trim().startsWith('—');
  check('AW2. 构造单档 + 缺字段：只显示 1 档（汇总写“1 档”、结论照原文）；缺 θ / p / 区间 / Holm / MDE / 估计对象 / Romano–Wolf 的都显示 —；排行榜只剩 1 档，缺收益的行显示 —',
    !!w2 && w2.n === 1 && w2.summary.startsWith('1 档') && w2.status === one.status && [w2.theta, w2.p, w2.holm, w2.th, w2.ci, w2.mde, w2.cav, w2.rw, ...w2.est].every(dash) && w2.lbTabs === 1 && dash(w2.ret0) && dash(w2.ph0),
    w2 ? JSON.stringify(w2).slice(0, 300) : '没有出现');
  await send('Page.navigate', { url: APP + '/' });
  await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 20000);
}

// ================================================================ D 系列：盘前作战（D1）——页面数字 = /api/v2/premarket/{date}；构造的缺数据 / 无接口 / 接口出错情形
// 期望（申报单位、费用、涨跌停以内、仓位 = min(三项)、配色）按规格独立写在这里，不引用前端代码。
const LOT_SPEC = { MAIN: [100, 100], CHINEXT: [100, 100], STAR: [200, 1], BSE: [100, 1] };
const ACTION_HUE_D = { 坚定持有: 'slate', 分批止盈: 'rose', 止损卖出: 'emerald', 逻辑证伪清仓: 'amber', 弱转强加仓: 'sky', 换股调仓: 'purple' };
const hueOfD = (c) => String(c).match(/\bbg-(slate|rose|emerald|amber|sky|purple|red|green|blue|gray)-/)?.[1] ?? null;
const sv = (v) => (v === null || v === undefined || !Number.isFinite(v) ? '' : String(v)); // 组件 data-value 的写法：缺失为空串

async function premarketD1Checks({ d, dates, ev, waitFor, send, setRewrite, apiResponses }) {
  // 本金是个人数据：盘前计划的任何请求 URL 里都不应出现 capital（apiResponses 记录每个 /api 响应的 URL）
  const apiUrlsWithCapital = () => (apiResponses || []).map((r) => r.url).filter((u) => u.includes('/api/v2/premarket') && /capital/i.test(u));
  const tx = (tid) => ev(`document.querySelector('[data-testid="${tid}"]')?.innerText ?? null`);
  const setVal = (tid, v) => ev(`(() => { const el = document.querySelector('[data-testid="${tid}"]'); if (!el) return false;
    const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${JSON.stringify(String(v))});
    el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
  const click = (tid) => ev(`(() => { const el = document.querySelector('[data-testid="${tid}"]'); if (!el) return false; el.click(); return true; })()`);
  const home = async () => {
    await send('Page.navigate', { url: APP + '/' });
    await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 20000);
  };
  const EP = `document.querySelector('[data-testid="pm-candidates"] [data-testid="provenance"] [data-endpoint]')?.dataset.endpoint`;
  const planEp = () => ev(`${EP} ?? null`);
  const planReady = `(document.querySelector('[data-testid="pm-cand"]') || document.querySelector('[data-testid="pm-cand-empty"]')) && !document.querySelector('[data-testid="pm-candidates"] [data-testid="panel-refreshing"]') && !document.querySelector('[data-testid="pm-d1-loading"]')`;

  await home();
  const metaR = await fetch(`${APP}/api/v2/premarket/meta`);
  if (metaR.status === 404) {
    const ok = await waitFor(`document.querySelector('[data-testid="pm-d1-unavailable"]')?.innerText.includes('没有盘前作战接口')`, 15000);
    check('D0. 后端没有盘前作战接口：盘前作战室如实说明，不显示任何示意数据，下方现有面板照常', ok && !(await ev(`!!document.querySelector('[data-testid="pm-d1"]')`)));
    check('D*. 盘前作战的数值核对需要挂载了 /api/v2/premarket 的 V2 后端（例如 8790）', false, '在 V2 后端上重跑：QM_API_TARGET=http://127.0.0.1:8790 起 vite');
    return;
  }
  const meta = await metaR.json();
  await waitFor(planReady, 120000);
  const ep = await planEp();
  const plan = ep ? await (await fetch(APP + ep)).json() : null;
  if (!plan?.candidates) {
    check('D1. 盘前计划出现', false, `页面没有盘前计划（接口 ${ep}）：${(await tx('pm-d1-missing')) ?? (await tx('pm-d1-plan-error')) ?? ''}`);
    return;
  }

  // D1 态势定调 = 接口 regime
  const r = plan.regime;
  const pr = await ev(`(() => { const q = (id) => document.querySelector('[data-testid="' + id + '"]');
    return { state: q('pm-regime-state')?.innerText, key: q('pm-regime-state')?.dataset.state, raw: q('pm-regime-raw')?.innerText, days: q('pm-regime-days')?.innerText,
      hits: Object.fromEntries([...document.querySelectorAll('[data-testid^="pm-regime-hit-"]')].map(x => [x.dataset.testid.slice(14), x.dataset.hit === 'true'])),
      metrics: Object.fromEntries([...document.querySelectorAll('[data-testid^="pm-regime-metric-"]')].map(x => [x.dataset.testid.slice(17), x.dataset.value])),
      ev: q('pm-regime-evidence')?.dataset.ids ?? null, asof: q('pm-d1-asof')?.innerText, next: q('pm-d1-next')?.innerText }; })()`);
  const hitsOk = JSON.stringify(Object.entries(pr.hits).sort()) === JSON.stringify(Object.entries(r.rule_hits || {}).sort());
  const metOk = Object.entries(r.metrics || {}).every(([k, v]) => pr.metrics[k] === sv(v)) && Object.keys(pr.metrics).length === Object.keys(r.metrics || {}).length;
  check('D1. 态势定调：态势、原始态势、持续天数、各条规则是否命中、输入指标、证据编号 = /api/v2/premarket；决策日 = 所选截面',
    plan.as_of === d && pr.asof === d && pr.next === plan.next_session && pr.state === r.state_cn && pr.key === r.state && pr.raw === (r.raw_state_cn ?? r.raw_state) && numOf(pr.days) === r.days_in_state && hitsOk && metOk && pr.ev === r.evidence_id,
    `${pr.state}（${pr.key}）· 原始 ${pr.raw} · ${pr.days} 天 · 规则 ${Object.keys(pr.hits).length} 条${hitsOk ? '' : ' 不符'} · 指标 ${Object.keys(pr.metrics).length} 项${metOk ? '' : ' 不符'} · ${pr.ev}`);

  // D2 推荐风格：页面 = 接口；接口 = 配置里的规则映射（meta.style_by_regime），并写明“现有证据不支持”（A5 不支持按态势调权优于固定权重，G3 未检测到止损规则的改善）
  const s = plan.style;
  const ps = { style: await tx('pm-style'), cap: await ev(`document.querySelector('[data-testid="pm-style-cap"]')?.dataset.value ?? null`), label: await tx('pm-style-label'),
    why: await tx('pm-style-why'), ev: await ev(`document.querySelector('[data-testid="pm-style-evidence"]')?.dataset.ids ?? null`), note: await tx('pm-style-account-note') };
  const mp = meta.style_by_regime[r.state] || {};
  check('D2. 推荐风格与仓位上限 = 接口；接口 = configs/v2/premarket.yaml 的态势 → 风格映射；页面写明“现有证据不支持”（A5 / G3），不再是读作“还没检验”的“未经 A5 / G3 验证”',
    ps.style === s.style && ps.cap === sv(s.exposure_cap) && ps.label === s.label && /现有证据不支持/.test(ps.label ?? '') && /A5/.test(ps.label ?? '') && /G3/.test(ps.label ?? '') && !/未经 A5/.test(ps.label ?? '') && ps.why === s.why && ps.ev === s.evidence_id
      && mp.style === s.style && mp.exposure_cap === s.exposure_cap && (ps.note ?? null) === (s.account_note ?? null),
    `${ps.style} · 上限 ${ps.cap} · ${String(ps.label).slice(0, 30)}…`);

  // D3 精选候选：顺序、四维分、仓位公式每一步、股数 / 金额 / 费用、挂单区间、涨跌停、参考止损、证据编号 = 接口；涨停红、跌停与止损绿
  const rows = plan.candidates.rows;
  const readCards = () => ev(`[...document.querySelectorAll('[data-testid="pm-cand"]')].map(c => { const t = c.dataset.ticker; const q = (id) => document.querySelector('[data-testid="' + id + t + '"]');
    const bv = (id) => q(id)?.dataset.value ?? null; const kind = (id) => q(id)?.closest('[data-kind]')?.className ?? '';
    return { t, rank: Number(c.dataset.rank), comp: bv('pm-cand-composite-'), pil: ['fundamental', 'events', 'flow', 'price'].map(k => document.querySelector('[data-testid="pm-cand-pillar-' + t + '-' + k + '"]')?.dataset.value ?? null),
      wvt: q('pm-cand-wvt-')?.innerText, wk: q('pm-cand-wkelly-')?.innerText, w: q('pm-cand-weight-')?.innerText, bind: q('pm-cand-binding-')?.innerText ?? '',
      value: q('pm-cand-value-')?.innerText, shares: q('pm-cand-shares-')?.innerText, gross: q('pm-cand-gross-')?.innerText, fees: q('pm-cand-fees-')?.innerText, cash: q('pm-cand-cash-')?.innerText,
      reasons: q('pm-cand-reasons-')?.innerText ?? '', lo: bv('pm-cand-entry-low-'), hi: bv('pm-cand-entry-high-'), up: bv('pm-cand-limit-up-'), dn: bv('pm-cand-limit-down-'), stop: bv('pm-cand-stop-'),
      upCls: kind('pm-cand-limit-up-'), dnCls: kind('pm-cand-limit-down-'), stopCls: kind('pm-cand-stop-'),
      ens: q('pm-cand-ens-pct-')?.innerText, ev: q('pm-cand-evidence-')?.dataset.ids ?? '', nLogic: Number(q('pm-cand-logic-')?.dataset.n ?? 0), nRisk: Number(q('pm-cand-risk-')?.dataset.n ?? 0) }; })`);
  const PIL = ['fundamental', 'events', 'flow', 'price'];
  // 页面卡片与接口逐项比较；返回 [不符的行, 配色不符的股票, 顺序是否一致, 卡片]
  const cmpCards = async (pl) => {
    const rows = pl.candidates.rows;
    const cards = await readCards();
    const byT = Object.fromEntries(cards.map((c) => [c.t, c]));
    const bad = rows.filter((x) => {
      const c = byT[x.ticker];
      const z = x.sizing;
      if (!c) return true;
      return !(c.rank === x.rank && c.comp === sv(x.composite) && JSON.stringify(c.pil) === JSON.stringify(PIL.map((k) => sv(x.pillars[k]?.score)))
        && near(c.wvt, z.w_vol_target, 100) && near(c.wk, z.w_kelly, 100) && near(c.w, z.weight, 100) && (z.binding ? c.bind.includes(z.binding) : c.bind.includes('—'))
        && near(c.value, z.value) && near(c.shares, z.shares) && near(c.gross, z.gross) && near(c.fees, z.fees?.total) && near(c.cash, z.cash_needed)
        && c.reasons === z.reasons.join('；') && c.lo === sv(x.entry.low) && c.hi === sv(x.entry.high) && c.up === sv(x.limits.up) && c.dn === sv(x.limits.down) && c.stop === sv(x.stop?.stop)
        && near(c.ens, x.ens.pct) && c.ev === x.evidence_ids.join(' ') && c.nLogic === x.logic.length && c.nRisk === x.risks.length);
    });
    const tone = cards.filter((c) => !(toneOf(c.upCls) === 1 && toneOf(c.dnCls) === -1 && toneOf(c.stopCls) === -1)).map((c) => c.t);
    const order = JSON.stringify(cards.map((c) => c.t)) === JSON.stringify(rows.map((x) => x.ticker));
    return { bad, tone, order, cards, byT };
  };
  // 接口给的数本身符合规格（独立核对）：股数按申报单位、费用 = max(万 2.5, 5) + 过户费 0.001% 且买入无印花税、需要现金 ≤ 金额、
  // 挂单区间在涨跌停以内、权重 = min(波动目标, 凯利上限, 单票上限)、合计不超新开仓额度、每条建议都有证据编号
  const specCheck = (pl) => {
    const out = [];
    let used = 0;
    let nBuy = 0;
    for (const x of pl.candidates.rows) {
      const z = x.sizing;
      const [lo, step] = LOT_SPEC[x.board] ?? [100, 100];
      if (Number.isFinite(z.shares) && z.shares > 0) {
        nBuy += 1;
        if (z.shares < lo || (z.shares - lo) % step !== 0 || !Number.isInteger(z.shares)) out.push(`${x.ticker} 股数 ${z.shares}`);
        const com = Math.max(z.gross * 0.00025, 5);
        if (Math.abs(z.gross - z.shares * z.inputs.price) > 1e-6) out.push(`${x.ticker} 成交额 ≠ 股数 × 价`);
        if (Math.abs(z.fees.commission - com) > 1e-6 || Math.abs(z.fees.transfer - z.gross * 0.00001) > 1e-6 || z.fees.stamp !== 0 || Math.abs(z.fees.total - z.fees.commission - z.fees.transfer) > 1e-6) out.push(`${x.ticker} 费用`);
        if (z.cash_needed > z.value + 1e-6) out.push(`${x.ticker} 现金 > 金额`);
        used += z.cash_needed;
      }
      const e = x.entry;
      if (Number.isFinite(e.low) && !(e.low <= e.high && (x.limits.down === null || x.limits.down <= e.low + 1e-9) && (x.limits.up === null || e.high <= x.limits.up + 1e-9))) out.push(`${x.ticker} 挂单区间 ${e.low}–${e.high} 超出 ${x.limits.down}–${x.limits.up}`);
      if ([z.w_vol_target, z.w_kelly, z.w_max].every(Number.isFinite) && Math.abs(z.weight - Math.min(z.w_vol_target, z.w_kelly, z.w_max)) > 1e-12) out.push(`${x.ticker} 权重 ≠ min`);
      if (!x.evidence_ids.length || [...x.logic, ...x.risks].some((y) => !y.evidence_ids?.length)) out.push(`${x.ticker} 缺证据编号`);
    }
    const avail = pl.candidates.budget?.available_before;
    if (Number.isFinite(avail) && used > avail + 1e-6) out.push(`合计 ${used} > 额度 ${avail}`);
    return { out, used, nBuy, avail };
  };
  const c3 = await cmpCards(plan);
  check('D3. 精选候选：顺序、四维分、波动目标 / 凯利上限 / 建议权重与约束项、金额 / 股数 / 成交额 / 费用 / 需要现金、不给仓位的原因、挂单区间、涨跌停、参考止损、ENS 百分位、证据编号 = 接口；涨停红、跌停与止损绿',
    rows.length > 0 && c3.order && c3.bad.length === 0 && c3.tone.length === 0,
    c3.bad.length ? `不符：${c3.bad[0].ticker} ${JSON.stringify(c3.byT[c3.bad[0].ticker]).slice(0, 400)}` : c3.tone.length ? `配色不符：${c3.tone.join('、')}` : `${rows.length} 只（本金 ${plan.capital ?? '—'}）；例 ${c3.cards[0]?.t} 权重 ${c3.cards[0]?.w} · ${c3.cards[0]?.shares} 股 · 挂单 ${c3.cards[0]?.lo}–${c3.cards[0]?.hi}`);
  const sp = specCheck(plan);
  check('D3b. 接口的建议符合规格：申报单位取整（主板 / 创业板 100、科创板 200 起 1 股递增、北交所 100 起 1 股递增）、费用 max(万 2.5, 5 元) + 过户费 0.001%、买入无印花税、挂单在涨跌停以内、权重 = 三项最小、合计不超额度、每条附证据编号',
    sp.out.length === 0, sp.out.length ? sp.out.slice(0, 4).join('；') : `${rows.length} 只全部符合；给出股数的 ${sp.nBuy} 只，已用额度 ${sp.used.toFixed(2)} / ${sp.avail ?? '—'}`);

  // D4 排除原因与只数、额度；D5 未经验证 / 临时的部分
  const exPage = await ev(`[...document.querySelectorAll('[data-testid="pm-excluded-row"]')].map(x => [x.dataset.reason, Number(x.dataset.n)])`);
  const exApi = Object.entries(plan.candidates.excluded).map(([k, v]) => [k, v.n]);
  const b = plan.candidates.budget || {};
  const pb = { cap: await tx('pm-budget-cap-amount'), hold: await tx('pm-budget-holdings'), avail: await tx('pm-budget-available'), left: await tx('pm-budget-left') };
  check('D4. 没进候选的原因与只数 = 接口；额度（仓位上限 × 本金、现有持仓、新开仓额度、扣减后剩余）= 接口',
    JSON.stringify(exPage) === JSON.stringify(exApi) && near(pb.cap, b.cap_amount) && near(pb.hold, b.holdings_mv) && near(pb.avail, b.available_before) && near(pb.left, b.left_after),
    `${exPage.map(([k, n]) => `${k.slice(0, 10)}… ${n}`).join(' · ')} · 额度 ${pb.cap} / ${pb.avail} / 剩 ${pb.left}`);
  const im = await ev(`[...document.querySelectorAll('[data-testid="pm-interim-item"]')].map(x => [x.dataset.what, x.innerText])`);
  check('D5. “未经验证 / 临时”的部分逐条照实标出（推荐风格、候选排序、凯利 μ 的来源、持仓诊断）与免责声明 = 接口',
    im.length === plan.interim.length && plan.interim.every((x, i) => im[i][0] === x.what && im[i][1].includes(x.label)) && (await tx('pm-disclaimer')) === plan.disclaimer,
    im.map((x) => x[0]).join(' · '));

  // D6 本金输入：填 123456 → 本金放在请求头 X-QM-Capital（不进 URL / 浏览器历史 / 出处脚注）、计算用本金与来源、额度 = 本金 × 仓位上限；清空后恢复
  const capReady = (v) => `document.querySelector('[data-testid="pm-capital"]')?.dataset.requested === '${v}' && ${v ? '' : '!'}(document.querySelector('[data-testid="pm-capital-source"]')?.innerText ?? '').includes('X-QM-Capital') && ${planReady}`;
  await setVal('pm-capital-input', '123456');
  await click('pm-capital-apply');
  await waitFor(capReady('123456'), 90000);
  const ep2 = await planEp();
  const plan2 = await (await fetch(APP + ep2, { headers: { 'X-QM-Capital': '123456' } })).json();
  const pc = { cap: await tx('pm-capital'), src: await tx('pm-capital-source'), amt: await tx('pm-budget-cap-amount') };
  const urlHasCap = apiUrlsWithCapital();
  check('D6. 本金输入 123456 元：本金只在请求头 X-QM-Capital（页面所有盘前请求的 URL 与出处脚注里都没有 capital）；页面的计算用本金与来源、仓位上限 × 本金 = 接口（= 123456 × 上限）',
    !String(ep2).includes('capital') && urlHasCap.length === 0 && near(pc.cap, 123456) && String(pc.src).includes('请求头 X-QM-Capital') && near(pc.amt, plan2.candidates.budget.cap_amount)
      && Math.abs(plan2.candidates.budget.cap_amount - 123456 * plan2.style.exposure_cap) < 1e-6,
    `${pc.cap} ${pc.src} · 额度 ${pc.amt}${urlHasCap.length ? ' · URL 里出现了 capital：' + urlHasCap[0] : ''}`);
  const c6 = await cmpCards(plan2);
  const sp6 = specCheck(plan2);
  check('D6b. 有本金时（123456 元）：每只候选的金额、股数、成交额、费用、需要现金、剩余额度扣减 = 接口，且符合申报单位与费用规格；至少一只给出了股数',
    c6.order && c6.bad.length === 0 && sp6.out.length === 0 && sp6.nBuy > 0 && near(await tx('pm-budget-left'), plan2.candidates.budget.left_after),
    c6.bad.length ? `不符：${c6.bad[0].ticker} ${JSON.stringify(c6.byT[c6.bad[0].ticker]).slice(0, 300)}` : sp6.out.length ? sp6.out.slice(0, 3).join('；')
      : `${sp6.nBuy} 只给出股数，已用 ${sp6.used.toFixed(2)} / ${sp6.avail}；例 ${plan2.candidates.rows.filter((x) => x.sizing.shares > 0).slice(0, 2).map((x) => `${x.ticker} ${x.sizing.shares} 股 需 ${x.sizing.cash_needed.toFixed(2)}`).join('、')}`);
  await setVal('pm-capital-input', '');
  await click('pm-capital-apply');
  await waitFor(capReady(''), 90000);

  // D7 持仓操作清单（写测试库，需 QM_E2E_HOLDINGS_WRITE=1）：建一个测试账户、录一笔 600000.SH → 选中 → 清单 = 接口（动作与配色、规则、股数、止损、证据）、
  //    已持有的不进候选、额度扣掉持仓市值、账户风格与推荐风格不同时写明；选“不指定账户” → 如实说明；最后删掉测试账户
  if (process.env.QM_E2E_HOLDINGS_WRITE === '1') {
    const A = '600000.SH';
    const cA = (await api(`/stock/${A}/prices?start=${d}&end=${d}`)).slice(-1)[0]?.close;
    const acc = await apiw('POST', '/v2/holdings/accounts', { name: `E2E-D1-${Date.now() % 100000}`, style_preference: '激进', capital: 300000, boards: ['MAIN', 'CHINEXT', 'STAR', 'BSE'] });
    const id = acc.body?.id;
    try {
      const lot = await apiw('POST', `/v2/holdings/lots?account=${id}`, { ticker: A, buy_date: dates.runs[0], shares: 1000, price: Math.round(cA * 0.9 * 100) / 100, fees: 5 });
      await home();
      await waitFor(`[...(document.querySelector('[data-testid="pm-account-select"]')?.options ?? [])].some(o => o.value === '${id}')`, 30000);
      await setVal('pm-account-select', String(id));
      await waitFor(`(${EP} ?? '').includes('account=${id}') && document.querySelector('[data-testid="pm-hold-row"]') && ${planReady}`, 120000);
      const ep3 = await planEp();
      const p3 = await (await fetch(APP + ep3)).json();
      const hp = await ev(`({ rows: [...document.querySelectorAll('[data-testid="pm-hold-row"]')].map(r => { const t = r.dataset.ticker; const q = (id) => document.querySelector('[data-testid="' + id + t + '"]');
          return { t, action: q('pm-hold-action-')?.innerText, cls: q('pm-hold-action-')?.className ?? '', rules: q('pm-hold-rules-')?.dataset.rules, shares: q('pm-hold-shares-')?.innerText, sell: q('pm-hold-sell-')?.innerText,
            stop: q('pm-hold-stop-')?.dataset.value ?? null, ev: q('pm-hold-evidence-')?.dataset.ids ?? '' }; }),
        cands: [...document.querySelectorAll('[data-testid="pm-cand"]')].map(c => c.dataset.ticker), note: document.querySelector('[data-testid="pm-style-account-note"]')?.innerText ?? null,
        hold: document.querySelector('[data-testid="pm-budget-holdings"]')?.innerText, mv: document.querySelector('[data-testid="pm-hold-mv"]')?.innerText })`);
      const hr = p3.holdings.rows;
      const badH = hr.filter((x) => { const c = hp.rows.find((y) => y.t === x.ticker);
        return !c || c.action !== x.action || hueOfD(c.cls) !== ACTION_HUE_D[x.action] || c.rules !== x.triggered_rules.join(',') || !near(c.shares, x.shares) || !near(c.sell, x.suggested_shares) || c.stop !== sv(x.stop) || c.ev !== x.evidence_ids.join(' '); });
      const noteOk = p3.style.style === '激进' ? hp.note === null || hp.note === p3.style.account_note : hp.note === p3.style.account_note && /激进/.test(hp.note ?? '');
      check('D7. 选中测试账户：持仓操作清单（动作与配色、触发规则、持有 / 建议卖出股数、止损、证据编号）= 接口；已持有的 600000.SH 不进候选；额度扣掉持仓市值；账户风格偏好与推荐风格不同时写明',
        lot.status === 201 && p3.holdings.status === 'ok' && hr.length === 1 && badH.length === 0 && !hp.cands.includes(A) && near(hp.hold, p3.candidates.budget.holdings_mv) && near(hp.mv, p3.holdings.market_value) && noteOk,
        badH.length || hr.length !== 1 ? JSON.stringify(hp.rows).slice(0, 300) : `${hr[0].ticker} ${hr[0].action}（${hr[0].triggered_rules.join(',') || '无'}）· 持仓 ${hp.hold} · ${String(hp.note).slice(0, 30)}`);
      await setVal('pm-account-select', '');
      await waitFor(`document.querySelector('[data-testid="pm-hold-reason"]')?.dataset.status === 'no_account' && !(${EP} ?? 'account=').includes('account=') && ${planReady}`, 90000);
      check('D7b. 选“不指定账户”：持仓操作清单如实说明没有指定账户（不显示任何持仓），请求不带 account',
        String(await tx('pm-hold-reason')).includes('没有指定账户') && !(await ev(`!!document.querySelector('[data-testid="pm-hold-row"]')`)), String(await tx('pm-hold-reason')).slice(0, 40));
    } finally {
      if (id) await apiw('DELETE', `/v2/holdings/accounts/${id}?confirm=true`);
    }
  } else {
    check('D7. 持仓操作清单的核对需要 QM_E2E_HOLDINGS_WRITE=1（确认后端用的是测试库）', false, '未设置，没有执行');
  }

  // DW 构造：/meta 404（没有接口）、/meta 500（接口出错）、计划里缺数据、这一天没有计划
  const pmPat = { patterns: [{ urlPattern: '*/api/v2/premarket/*', requestStage: 'Response' }] };
  for (const [code, tid, must, mustNot, name] of [[404, 'pm-d1-unavailable', '没有盘前作战接口', 'pm-d1-error', 'DW1. 构造后端没有盘前作战接口（/meta 404）'],
    [500, 'pm-d1-error', '接口出错', 'pm-d1-unavailable', 'DW2. 构造盘前作战接口出错（/meta 500）']]) {
    setRewrite((url) => (/\/api\/v2\/premarket\/meta/.test(url) ? { __status: code, body: { detail: code === 404 ? 'Not Found' : '测试构造的内部错误' } } : undefined));
    await send('Fetch.enable', pmPat);
    let u = null;
    try {
      await home();
      await waitFor(`document.querySelector('[data-testid="${tid}"]') && document.querySelector('[data-testid="regime-banner"]')`, 20000);
      u = await ev(`({ txt: document.querySelector('[data-testid="${tid}"]')?.innerText ?? '', other: !!document.querySelector('[data-testid="${mustNot}"]'), d1: !!document.querySelector('[data-testid="pm-d1"]'),
        banner: !!document.querySelector('[data-testid="regime-banner"]'),
        digits: (document.querySelector('[data-testid="${tid}"]')?.innerText ?? '').replace(/\\b(404|500|v2|8780|5173|518\\d|879\\d)\\b/gi, '').match(/.{0,6}\\d.{0,6}/g) ?? [] })`);
    } finally {
      setRewrite(null);
      await send('Fetch.disable');
    }
    check(`${name}：如实说明“${must}”，不显示盘前计划、没有示意数字，下方现有面板照常`, !!u && u.txt.includes(must) && !u.other && !u.d1 && u.banner && u.digits.length === 0,
      u ? `${u.txt.slice(0, 40)}… · 其他数字 ${u.digits.length}${u.digits.length ? '：' + u.digits.slice(0, 2).join(' | ') : ''}` : '没有出现说明');
  }
  // DW3 计划里缺数据：态势、风格缺失；第 1 只候选缺 σ（不给仓位）、缺 ATR（不给挂单区间）、缺涨跌停与止损；第 2 只买不起一个申报单位；持仓诊断失败
  const r0 = rows[0];
  const r1 = rows[1];
  const planUrl = new RegExp(`/api/v2/premarket/${d}`);
  setRewrite((url, j) => {
    if (!planUrl.test(url)) return undefined;
    const x = JSON.parse(JSON.stringify(j));
    x.regime = { state: null, state_cn: null, reason: '构造：没有态势标注', evidence_id: null };
    x.style = { style: null, exposure_cap: null, reason: '构造：没有态势，无法给出推荐风格', label: j.style.label };
    x.holdings = { status: 'unavailable', rows: [], market_value: null, reason: '构造：持仓诊断失败' };
    const c0 = x.candidates.rows[0];
    Object.assign(c0.sizing, { w_vol_target: null, w_kelly: null, weight: null, value: null, shares: null, gross: null, fees: null, cash_needed: null, binding: null, reasons: ['构造：缺 HAR 年化波动 σ'] });
    c0.entry = { ...c0.entry, low: null, high: null, clipped: [], reason: '构造：缺 ATR14' };
    c0.limits = { ...c0.limits, up: null, down: null };
    c0.stop = { stop: null, reason: '构造：缺建仓参考价' };
    if (x.candidates.rows[1]) Object.assign(x.candidates.rows[1].sizing, { shares: 0, gross: null, fees: null, cash_needed: null, value: 1234.5, reasons: ['构造：买不起一个最小申报单位'] });
    return x;
  });
  await send('Fetch.enable', pmPat);
  let w3 = null;
  try {
    await home();
    await waitFor(`document.querySelector('[data-testid="pm-regime-missing"]') && document.querySelector('[data-testid="pm-cand"][data-ticker="${r0.ticker}"]')`, 120000);
    w3 = await ev(`(() => { const q = (id) => document.querySelector('[data-testid="' + id + '"]')?.innerText ?? null; const dv = (id) => document.querySelector('[data-testid="' + id + '"]')?.dataset.value ?? null;
      const t = ${JSON.stringify(r0.ticker)}; const t1 = ${JSON.stringify(r1?.ticker ?? '')};
      return { reg: q('pm-regime-missing'), sty: q('pm-style-missing'), hold: q('pm-hold-reason'), holdRow: !!document.querySelector('[data-testid="pm-hold-row"]'),
        c0: ['pm-cand-wvt-', 'pm-cand-wkelly-', 'pm-cand-weight-', 'pm-cand-value-', 'pm-cand-shares-', 'pm-cand-cash-', 'pm-cand-fees-'].map(p => q(p + t)),
        lv: ['pm-cand-entry-low-', 'pm-cand-entry-high-', 'pm-cand-limit-up-', 'pm-cand-limit-down-', 'pm-cand-stop-'].map(p => [dv(p + t), q(p + t)]),
        why: q('pm-cand-reasons-' + t), card: document.querySelector('[data-testid="pm-cand"][data-ticker="' + t + '"]')?.innerText ?? '',
        s1: t1 ? q('pm-cand-shares-' + t1) : null, why1: t1 ? q('pm-cand-reasons-' + t1) : null }; })()`);
  } finally {
    setRewrite(null);
    await send('Fetch.disable');
  }
  check('DW3. 构造缺数据：态势 / 风格 / 持仓诊断缺失照实写原因；缺 σ 的候选权重、金额、股数、费用全是 —，缺 ATR / 涨跌停 / 止损的价位全是 —，并写出原因；买不起一个单位的显示 0 股和原因',
    !!w3 && w3.reg === '构造：没有态势标注' && w3.sty === '构造：没有态势，无法给出推荐风格' && w3.hold === '构造：持仓诊断失败' && !w3.holdRow
      && w3.c0.every((x) => String(x).trim() === '—') && w3.lv.every(([v, t]) => v === '' && String(t).trim() === '—') && w3.why === '构造：缺 HAR 年化波动 σ' && w3.card.includes('构造：缺 ATR14')
      && (!r1 || (w3.s1 === '0' && w3.why1 === '构造：买不起一个最小申报单位')),
    w3 ? `权重等 ${w3.c0.join('/')} · 价位 ${w3.lv.map((x) => x[1]).join('/')} · ${w3.why} · 第 2 只 ${w3.s1} 股` : '页面没有出现');
  // DW4 这一天没有计划（404）：如实说明并给出最近有评分的一天（来自 /meta），不显示任何计划数字
  setRewrite((url) => (planUrl.test(url) ? { __status: 404, body: { detail: '构造：这一天没有四维评分' } } : undefined));
  await send('Fetch.enable', pmPat);
  let w4 = null;
  try {
    await home();
    await waitFor(`document.querySelector('[data-testid="pm-d1-missing"]')`, 60000);
    w4 = await ev(`({ txt: document.querySelector('[data-testid="pm-d1-missing"]')?.innerText ?? '', cards: document.querySelectorAll('[data-testid="pm-cand"]').length, reg: !!document.querySelector('[data-testid="pm-regime"]') })`);
  } finally {
    setRewrite(null);
    await send('Fetch.disable');
  }
  check('DW4. 构造这一天没有盘前计划（404）：如实说明接口给的原因与最近有评分的一天（/meta latest_date），不显示任何候选或态势',
    !!w4 && w4.txt.includes('构造：这一天没有四维评分') && w4.txt.includes(meta.latest_date ?? '—') && w4.cards === 0 && !w4.reg, w4 ? w4.txt.slice(0, 80) : '没有出现');
  await home();
}

// ================================================================ H 系列：我的持仓顾问台（F2）——录入一笔持仓 → 诊断出现 → 删除，页面数字 = /api/v2/holdings/*
// 只写测试库：必须显式设 QM_E2E_HOLDINGS_WRITE=1（确认后端的 QM_V2_HOLDINGS_DB 指向测试库）；测试只新建、修改、删除它自己建的账户。
const apiw = async (method, p, body) => {
  const r = await fetch(`${APP}/api${p}`, { method, headers: { 'X-QM-Local': '1', 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
  let j = null;
  try { j = await r.json(); } catch {}
  return { status: r.status, body: j };
};
const satBefore = (d) => { const t = new Date(`${d}T00:00:00Z`); do { t.setUTCDate(t.getUTCDate() - 1); } while (t.getUTCDay() !== 6); return t.toISOString().slice(0, 10); };

async function holdingsChecks({ d, dates, ev, waitFor, send, setRewrite, apiResponses }) {
  const setVal = (tid, v) => ev(`(() => { const el = document.querySelector('[data-testid="${tid}"]'); if (!el) return false;
    const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${JSON.stringify(String(v))});
    el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
  const click = (tid) => ev(`(() => { const el = document.querySelector('[data-testid="${tid}"]'); if (!el) return false; el.click(); return true; })()`);
  const tx = (tid) => ev(`document.querySelector('[data-testid="${tid}"]')?.innerText ?? null`);
  const cls = (tid) => ev(`document.querySelector('[data-testid="${tid}"]')?.className ?? ''`);

  const metaR = await fetch(`${APP}/api/v2/holdings/meta`);
  if (metaR.status !== 404) {
    // H00 构造“后端没有 V2 持仓接口”（8780 上的生产服务就是这样）：/meta 改成 404 → 页面如实说明，不显示任何持仓面板或示意数据，也不再请求账户
    // H00b 构造“接口在但出错”（/meta 500）：页面要说“接口出错”，不能写成“没有接口”（F2 Judge S2）
    for (const [code, tid, must, mustNot, name] of [
      [404, 'hv-unavailable', '没有 V2 个人持仓接口', 'hv-meta-error', 'H00. 构造后端没有 V2 持仓接口（/meta 404）：持仓页如实说明“没有接口”'],
      [500, 'hv-meta-error', '接口出错', 'hv-unavailable', 'H00b. 构造持仓接口出错（/meta 500）：持仓页说明“接口出错”，不写成“没有接口”']]) {
      setRewrite((url) => (/\/api\/v2\/holdings\//.test(url) ? { __status: code, body: { detail: code === 404 ? 'Not Found' : '测试构造的内部错误' } } : undefined));
      await send('Fetch.enable', { patterns: [{ urlPattern: '*/api/v2/holdings/*', requestStage: 'Response' }] });
      let u = null;
      try {
        await send('Page.navigate', { url: APP + '/' });
        await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 20000);
        await ev(`document.querySelector('[data-testid="nav-holdings"]').click(), true`);
        await waitFor(`document.querySelector('[data-testid="${tid}"]')`, 10000);
        u = await ev(`({ txt: document.querySelector('[data-testid="${tid}"]')?.innerText ?? '', other: !!document.querySelector('[data-testid="${mustNot}"]'),
          panels: ['hv-accounts', 'hv-positions', 'hv-diag', 'hv-csv'].filter(t => document.querySelector('[data-testid="' + t + '"]')),
          digits: (document.querySelector('[data-testid="holdings-view"]')?.innerText ?? '').replace(/\\d{4}-\\d{2}-\\d{2}/g, '').replace(/\\b(404|500|v2|8780|5173|518\\d|879\\d)\\b/gi, '').match(/.{0,6}\\d.{0,6}/g) ?? [] })`);
      } finally {
        setRewrite(null);
        await send('Fetch.disable');
      }
      check(`${name}，不显示账户 / 持仓 / 诊断 / CSV 面板，页面上除日期、状态码与端口号外没有数字`,
        !!u && u.txt.includes(must) && !u.other && u.panels.length === 0 && u.digits.length === 0,
        u ? `${u.txt.slice(0, 40)}… · 面板 ${u.panels.join(',') || '无'} · 另一种说明 ${u.other ? '也出现了' : '没有'} · 其他数字 ${u.digits.length} 处${u.digits.length ? '：' + u.digits.slice(0, 3).join(' | ') : ''}` : '没有出现说明');
    }
    // 关闭改写后重新载入页面，后面的检查读真实接口
    await send('Page.navigate', { url: APP + '/' });
    await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 20000);
  }
  await ev(`document.querySelector('[data-testid="nav-holdings"]').click(), true`);
  await waitFor(`document.querySelector('[data-testid="holdings-view"]')`, 10000);
  if (metaR.status === 404) {
    const ok = await waitFor(`document.querySelector('[data-testid="hv-unavailable"]')?.innerText.includes('没有 V2 个人持仓接口')`, 10000);
    check('H0. 后端没有挂载 V2 持仓接口：持仓页如实说明、不显示任何示意数据', ok && !(await ev(`!!document.querySelector('[data-testid="hv-positions"]')`)), '（这个后端没有 /api/v2/holdings，H 系列其余项无法执行）');
    check('H*. 持仓页的写入测试需要挂载了 V2 持仓接口、且用测试库的后端（例如 8790）', false, '在 V2 后端上重跑：QM_API_TARGET=http://127.0.0.1:8790 起 vite，并设 QM_E2E_HOLDINGS_WRITE=1');
    return;
  }
  const meta = await metaR.json();
  await waitFor(`document.querySelector('[data-testid="hv-meta"]')`, 20000);
  const privacy = await tx('hv-privacy');
  const metaTxt = (await tx('hv-meta')) ?? '';
  const h0ok = privacy === meta.privacy && metaTxt.includes(meta.rules_version) && meta.styles.every((s) => metaTxt.includes(s)) && metaTxt.includes(meta.db_exists ? '已建' : '尚未创建');
  check('H0. 持仓页：隐私说明、库状态、规则版本、可选风格 = /api/v2/holdings/meta', h0ok,
    h0ok ? `${meta.rules_version} · ${meta.styles.join('/')} · 库${meta.db_exists ? '已建' : '未建'}` : `页面：${String(privacy).slice(0, 30)} | ${metaTxt.slice(0, 80)} | ${(await tx('hv-unavailable')) ?? ''}`.slice(0, 220));
  if (process.env.QM_E2E_HOLDINGS_WRITE !== '1') {
    check('H*. 录入 → 诊断 → 删除需要 QM_E2E_HOLDINGS_WRITE=1（确认后端用的是测试库，不是个人持仓库）', false, '未设置，H 系列写入项没有执行');
    return;
  }

  const name = `E2E-F2-${Date.now()}`;
  const style = meta.styles.includes('均衡') ? '均衡' : meta.styles[0];
  let id = null;
  try {
    // H1 新建账户（页面表单）
    if (!(await ev(`!!document.querySelector('[data-testid="hv-account-form"]')`))) await click('hv-account-new');
    await waitFor(`document.querySelector('[data-testid="hv-acc-name"]')`, 5000);
    await setVal('hv-acc-name', name);
    await setVal('hv-acc-style', style);
    await setVal('hv-acc-capital', '200000');
    for (const b of ['MAIN', 'CHINEXT']) await ev(`(() => { const el = document.querySelector('[data-testid="hv-acc-board-${b}"]'); if (el && !el.checked) el.click(); return true; })()`);
    await click('hv-acc-submit');
    await waitFor(`document.querySelector('[data-testid="hv-account-msg-ok"]')?.innerText.includes(${JSON.stringify(name)})`, 15000);
    const accs = (await apiw('GET', '/v2/holdings/accounts')).body || [];
    const acc = accs.find((a) => a.name === name);
    id = acc?.id ?? null;
    await waitFor(`document.querySelector('[data-testid="hv-account-select"]')?.value === ${JSON.stringify(String(id))} && document.querySelector('[data-testid="hv-account-style"]')`, 10000);
    const info = { style: await tx('hv-account-style'), cap: await tx('hv-account-capital'), boards: await tx('hv-account-boards'), sel: await ev(`document.querySelector('[data-testid="hv-account-select"]')?.value`) };
    check('H1. 页面新建账户 → /api/v2/holdings/accounts 里有它，页面显示的风格 / 本金 / 板块 = 接口', !!acc && info.sel === String(id) && info.style === acc.style_preference && near(info.cap, acc.capital) && acc.boards.every((b) => info.boards.includes({ MAIN: '主板', CHINEXT: '创业板', STAR: '科创板', BSE: '北交所' }[b])),
      acc ? `#${id} ${acc.style_preference} · ${info.cap} · ${info.boards}` : '接口里没有这个账户');
    if (!id) return;

    // H2 校验错误一次全部显示 = 接口（同一请求体直接 POST 到接口对照；校验不通过，不写入）
    const sat = satBefore(d);
    const badBody = { ticker: '600000', buy_date: sat, shares: 150, price: -1, fees: -3 };
    await setVal('hv-lot-ticker', badBody.ticker);
    await setVal('hv-lot-date', badBody.buy_date);
    await setVal('hv-lot-shares', badBody.shares);
    await setVal('hv-lot-price', badBody.price);
    await setVal('hv-lot-fees', badBody.fees);
    await click('hv-lot-submit');
    await waitFor(`document.querySelectorAll('[data-testid="hv-lot-msg-error"]').length > 0`, 10000);
    const pageErr = await ev(`[...document.querySelectorAll('[data-testid="hv-lot-msg-error"]')].map(x => x.dataset.field + '|' + x.innerText)`);
    const apiErr = await apiw('POST', `/v2/holdings/lots?account=${id}`, badBody);
    const want = (apiErr.body?.detail?.errors || []).map((e) => `${e.field}|${e.msg}`);
    const pageSet = pageErr.map((s) => { const [f, t] = s.split('|'); return `${f}|${t.split('：').slice(1).join('：')}`; });
    check('H2. 录入校验：错误一次全部列出，字段与说明 = 接口的 422 返回（且没有写入）', apiErr.status === 422 && want.length >= 3 && want.length === pageSet.length && want.every((w) => pageSet.includes(w)),
      `${pageSet.length} 处：${pageSet.map((s) => s.split('|')[0]).join('、')}（接口 ${want.length} 处）`);

    // H3 录入两笔有效持仓：A 成本低于 as_of 收盘（浮盈），B 成本高于 as_of 收盘（浮亏）
    const buyDate = dates.runs[0];
    const pick = async (t) => (await api(`/stock/${t}/prices?start=${d}&end=${d}`)).slice(-1)[0]?.close;
    const A = '600000.SH';
    const B = '300750.SZ';
    const cA = await pick(A);
    const cB = await pick(B);
    const pA = Math.round(cA * 0.9 * 100) / 100;
    const pB = Math.round(cB * 1.1 * 100) / 100;
    for (const [t, p, n] of [[A, pA, 1000], [B, pB, 100]]) {
      await setVal('hv-lot-ticker', t);
      await setVal('hv-lot-date', buyDate);
      await setVal('hv-lot-shares', n);
      await setVal('hv-lot-price', p);
      await setVal('hv-lot-fees', 5);
      await setVal('hv-lot-rationale', 'E2E 测试批次');
      await click('hv-lot-submit');
      await waitFor(`document.querySelector('[data-testid="hv-lot-msg-ok"]')?.innerText.includes(${JSON.stringify(t)})`, 15000);
    }
    await waitFor(`document.querySelectorAll('[data-testid="hv-pos-row"]').length === 2`, 20000);
    const val = (await apiw('GET', `/v2/holdings/valuation?account=${id}&date=${d}`)).body;
    const rows = await ev(`[...document.querySelectorAll('[data-testid="hv-pos-row"]')].map(r => { const t = r.dataset.ticker; const q = (p) => document.querySelector('[data-testid="' + p + t + '"]');
      return { t, shares: q('hv-pos-shares-').innerText, sell: q('hv-pos-sellable-').innerText, cost: q('hv-pos-cost-').innerText, close: q('hv-pos-close-').innerText, mv: q('hv-pos-mv-').innerText,
        pnl: q('hv-pos-pnl-').innerText, pnlCls: q('hv-pos-pnl-').className, pct: q('hv-pos-pnlpct-').innerText, pctCls: q('hv-pos-pnlpct-').className }; })`);
    const badPos = (val?.positions || []).filter((p) => {
      const r = rows.find((x) => x.t === p.ticker);
      const [s1, s2] = String(r?.sell ?? '').split('/').map((x) => numOf(x));
      return !r || numOf(r.shares) !== p.shares || s1 !== p.sellable_today || s2 !== p.sellable_next_session || !near(r.cost, p.avg_cost) || !near(r.close.split('（')[0], p.close)
        || !near(r.mv, p.market_value) || !near(r.pnl, p.unrealized_pnl) || toneOf(r.pnlCls) !== sgn(p.unrealized_pnl) || !near(r.pct, p.unrealized_pct, 100) || toneOf(r.pctCls) !== sgn(p.unrealized_pct);
    });
    const signs = (val?.positions || []).map((p) => sgn(p.unrealized_pnl)).sort().join(',');
    check('H3. 录入两笔 → 持仓表的股数 / 可卖 / 平均成本 / 收盘价 / 市值 / 浮盈（元、%）= /valuation，浮盈红、浮亏绿（两种符号都出现）',
      val?.positions?.length === 2 && badPos.length === 0 && signs === '-1,1', badPos.length ? JSON.stringify(rows) : rows.map((r) => `${r.t} ${r.shares} 股 浮盈 ${r.pnl}`).join(' · '));
    const sum = { mv: await tx('hv-sum-mv'), pnl: await tx('hv-sum-pnl'), check: await tx('hv-check') };
    check('H3b. 持仓汇总：市值、浮动盈亏、会计核对 = /valuation summary / checks', near(sum.mv, val.summary.market_value) && near(sum.pnl, val.summary.unrealized_pnl) && sum.check.includes(val.checks.passed ? '通过' : '未通过'),
      `市值 ${sum.mv} · 浮盈 ${sum.pnl} · ${sum.check}`);

    // H4 诊断出现：每只持仓的动作（六选一）、触发规则、止损价、建议股数、预计到手 = /diagnosis
    await waitFor(`document.querySelectorAll('[data-testid="hv-diag-row"]').length === 2`, 60000);
    const dg = (await apiw('GET', `/v2/holdings/diagnosis?account=${id}&date=${d}`)).body;
    const drows = await ev(`[...document.querySelectorAll('[data-testid="hv-diag-row"]')].map(r => { const t = r.dataset.ticker; const q = (p) => document.querySelector('[data-testid="' + p + t + '"]');
      return { t, action: q('hv-diag-action-').innerText, rules: q('hv-diag-rules-').dataset.rules, stop: q('hv-diag-stop-')?.innerText ?? null, shares: q('hv-diag-shares-').innerText, net: q('hv-diag-net-').innerText }; })`);
    const ACTIONS = dg?.actions || [];
    const badDg = (dg?.holdings || []).filter((h) => {
      const r = drows.find((x) => x.t === h.ticker);
      return !r || r.action !== h.action || !ACTIONS.includes(r.action) || r.rules !== h.triggered_rules.join(',') || !near(r.stop, h.price_levels.stop)
        || (Number.isFinite(h.suggested_shares) ? numOf(r.shares.split('股')[0]) !== h.suggested_shares : !r.shares.startsWith('—')) || !near(r.net, h.estimated_sell?.net);
    });
    const interim = await tx('hv-diag-interim');
    const sumOk = ACTIONS.length === 6 && await ev(`${JSON.stringify(ACTIONS)}.every(a => Number(document.querySelector('[data-testid="hv-diag-summary-' + a + '"]')?.dataset.n) === ${JSON.stringify(dg?.summary || {})}[a])`);
    check('H4. 诊断出现：每只持仓的动作（六个动作之一）、触发规则、止损价、建议股数、预计到手金额 = /diagnosis；汇总与临时提供者说明照实显示',
      dg?.holdings?.length === 2 && badDg.length === 0 && sumOk && interim === dg.interim_notice, badDg.length ? JSON.stringify(drows) : drows.map((r) => `${r.t} ${r.action}（${r.rules || '无'}）止损 ${r.stop}`).join(' · '));
    // H4c 动作徽标配色（F2 Judge 变异 M2：“分批止盈 / 止损卖出”配色互换没被抓到）。期望按 A 股习惯独立写在这里，不引用前端代码：
    //     分批止盈（盈利方向）红、止损卖出（亏损方向）绿，坚定持有中性灰，其余三个动作各用一个非红非绿的颜色
    const ACTION_HUE = { 坚定持有: 'slate', 分批止盈: 'rose', 止损卖出: 'emerald', 逻辑证伪清仓: 'amber', 弱转强加仓: 'sky', 换股调仓: 'purple' };
    const hueOf = (c) => String(c).match(/\bbg-(slate|rose|emerald|amber|sky|purple|red|green|blue|gray)-/)?.[1] ?? null;
    const badgeCls = await ev(`Object.fromEntries(${JSON.stringify(ACTIONS)}.map(a => [a, document.querySelector('[data-testid="hv-diag-summary-' + a + '"]')?.className ?? '']))`);
    const rowCls = await ev(`[...document.querySelectorAll('[data-testid="hv-diag-row"]')].map(r => [document.querySelector('[data-testid="hv-diag-action-' + r.dataset.ticker + '"]')?.innerText, document.querySelector('[data-testid="hv-diag-action-' + r.dataset.ticker + '"]')?.className ?? ''])`);
    const badHue = [...Object.entries(badgeCls).filter(([a, c]) => hueOf(c) !== ACTION_HUE[a]).map(([a, c]) => `汇总 ${a}:${hueOf(c)}`),
      ...rowCls.filter(([a, c]) => hueOf(c) !== ACTION_HUE[a]).map(([a, c]) => `行 ${a}:${hueOf(c)}`)];
    const toneSpec = toneOf(badgeCls['分批止盈']) === 1 && toneOf(badgeCls['止损卖出']) === -1 && toneOf(badgeCls['坚定持有']) === 0;
    check('H4c. 动作徽标配色：分批止盈红、止损卖出绿、坚定持有中性，其余三个动作各自的颜色（汇总徽标与每行动作）',
      Object.keys(ACTION_HUE).every((a) => ACTIONS.includes(a)) && badHue.length === 0 && toneSpec && rowCls.length === 2,
      badHue.length ? badHue.join('、') : Object.entries(badgeCls).map(([a, c]) => `${a}:${hueOf(c)}`).join(' · '));

    // H4b 页面显示的是接口给的最终动作，不是自己从触发规则推出来的：把 /diagnosis 的响应改写成“最终动作 ≠ 第一条触发规则的建议”
    //     （真实情形：止损 / 止盈不够两条规则确认、被降级；今天的真实数据里两者恰好相同，所以要构造）
    const hx = dg.holdings[0];
    const alt = ACTIONS.find((a) => a !== hx.action && a !== hx.all_triggered?.[0]?.action);
    const why = 'E2E 构造：只有一条规则建议、要求至少两条，降级';
    setRewrite((url, j) => (/\/api\/v2\/holdings\/diagnosis\?/.test(url)
      ? { ...j, holdings: j.holdings.map((h) => (h.ticker === hx.ticker ? { ...h, action: alt, skipped: [...(h.skipped || []), { action: h.action, rules: h.triggered_rules, why }] } : h)) }
      : undefined));
    await send('Fetch.enable', { patterns: [{ urlPattern: '*/api/v2/holdings/diagnosis*', requestStage: 'Response' }] });
    let shown = null;
    let skippedShown = false;
    try {
      await ev(`document.querySelector('[data-testid="nav-premarket"]').click(), true`);
      await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 10000);
      await ev(`document.querySelector('[data-testid="nav-holdings"]').click(), true`);
      await waitFor(`document.querySelector('[data-testid="hv-account-select"]')`, 15000);
      await setVal('hv-account-select', id);
      await waitFor(`document.querySelector('[data-testid="hv-diag-action-${hx.ticker}"]')?.innerText === ${JSON.stringify(alt)}`, 60000);
      shown = await tx(`hv-diag-action-${hx.ticker}`);
      skippedShown = await ev(`document.querySelector('[data-testid="hv-diag-row"][data-ticker="${hx.ticker}"]')?.innerText.includes(${JSON.stringify(why)}) ?? false`);
    } finally {
      setRewrite(null);
      await send('Fetch.disable');
    }
    check('H4b. 构造“最终动作 ≠ 第一条触发规则的建议”：页面显示接口给的最终动作，并列出没采用的动作和原因', shown === alt && skippedShown, `${hx.ticker}：页面 ${shown}（构造的最终动作 ${alt}，第一条触发规则建议 ${hx.all_triggered?.[0]?.action ?? '无'}）`);
    // 恢复成真实数据（重新进入页面、选回测试账户）
    await ev(`document.querySelector('[data-testid="nav-premarket"]').click(), true`);
    await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 10000);
    await ev(`document.querySelector('[data-testid="nav-holdings"]').click(), true`);
    await waitFor(`document.querySelector('[data-testid="hv-account-select"]')`, 15000);
    await setVal('hv-account-select', id);
    await waitFor(`document.querySelector('[data-testid="hv-diag-action-${hx.ticker}"]')?.innerText === ${JSON.stringify(hx.action)}`, 60000);

    // H5 规则明细与换股配对 = /diagnosis/{ticker}
    await click(`hv-diag-detail-btn-${A}`);
    const det = (await apiw('GET', `/v2/holdings/diagnosis/${A}?account=${id}&date=${d}`)).body;
    const r7 = det?.holding?.rules?.find((r) => r.rule_id === 'R7_alpha_swap');
    await waitFor(`document.querySelectorAll('[data-testid="hv-rule-row"]').length === ${det?.holding?.rules?.length ?? -1}`, 60000);
    const sw = await ev(`({ status: document.querySelector('[data-testid="hv-swap"]')?.dataset.status, expl: document.querySelector('[data-testid="hv-swap-explanation"]')?.innerText ?? null,
      n: document.querySelectorAll('[data-testid="hv-swap-row"]').length, rules: [...document.querySelectorAll('[data-testid="hv-rule-row"]')].map(x => x.dataset.rule + ':' + x.dataset.status) })`);
    const nEval = Array.isArray(r7?.evidence?.numbers?.evaluated) ? r7.evidence.numbers.evaluated.length : 0;
    check('H5. 规则明细（每条规则的状态）与换股配对（R7 状态、说明、候选测算行数）= /diagnosis/{代码}',
      !!r7 && sw.status === r7.status && sw.expl === r7.explanation && sw.n === nEval && JSON.stringify(sw.rules) === JSON.stringify(det.holding.rules.map((r) => `${r.rule_id}:${r.status}`)),
      `R7 ${sw.status}（候选 ${sw.n} 行）：${String(sw.expl).slice(0, 60)}…`);

    // H5b 切日期（F2 Judge S1）：明细已打开时换到前一个运行日 → 只为新日期发一次 /diagnosis（不按旧持仓、旧日期多发），明细收起、不按旧股票请求新日期的明细
    const prevD = dates.runs[dates.runs.length - 2];
    if (prevD) {
      const setDate = (x) => ev(`(() => { const s = document.querySelector('select'); Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, ${JSON.stringify(x)}); s.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
      const n0 = apiResponses.length;
      await setDate(prevD);
      await waitFor(`document.querySelector('[data-testid="hv-date"]')?.innerText === ${JSON.stringify(prevD)} && document.querySelector('[data-testid="hv-diag"] [data-endpoint="/api/v2/holdings/diagnosis?account=${id}&date=${prevD}"]') && document.querySelectorAll('[data-testid="hv-diag-row"]').length === 2 && !document.querySelector('[data-testid="panel-refreshing"]')`, 60000);
      await sleep(1500);
      const reqs = apiResponses.slice(n0).map((r) => r.url.replace(/^https?:\/\/[^/]+/, '')).filter((u) => u.startsWith('/api/v2/holdings/diagnosis'));
      const ruleRows = await ev(`document.querySelectorAll('[data-testid="hv-rule-row"]').length`);
      const want = `/api/v2/holdings/diagnosis?account=${id}&date=${prevD}`;
      check('H5b. 切到前一个运行日：/diagnosis 只为新日期请求一次，没有按旧日期 / 旧持仓多发；打开的明细收起，不请求新日期的明细',
        reqs.length === 1 && reqs[0] === want && ruleRows === 0, `${prevD}：诊断请求 ${reqs.length} 次（${reqs.join('、') || '无'}）· 明细规则行 ${ruleRows}`);
      await setDate(d);
      await waitFor(`document.querySelector('[data-testid="hv-date"]')?.innerText === ${JSON.stringify(d)} && document.querySelector('[data-testid="hv-diag"] [data-endpoint="/api/v2/holdings/diagnosis?account=${id}&date=${d}"]') && document.querySelectorAll('[data-testid="hv-diag-row"]').length === 2`, 60000);
    }

    // H6 修改批次：A 的股数 1000 → 1100
    const lots = (await apiw('GET', `/v2/holdings/lots?account=${id}`)).body || [];
    const lotA = lots.find((l) => l.ticker === A);
    const lotB = lots.find((l) => l.ticker === B);
    await click(`hv-pos-lots-btn-${A}`);
    await waitFor(`document.querySelector('[data-testid="hv-lot-edit-${lotA.id}"]')`, 5000);
    await click(`hv-lot-edit-${lotA.id}`);
    await waitFor(`document.querySelector('[data-testid="hv-lot-form"]')?.dataset.mode === 'edit'`, 5000);
    await setVal('hv-lot-shares', 1100);
    // H6b（F2 Judge S3）：写入之后重新读取估值期间（构造：估值响应压住 4 秒），持仓面板标“更新中”，仍显示上一次的 1000 股；读完标记消失
    setRewrite((url) => (/\/api\/v2\/holdings\/valuation\?/.test(url) ? { __delay: 4000 } : undefined));
    await send('Fetch.enable', { patterns: [{ urlPattern: '*/api/v2/holdings/valuation*', requestStage: 'Response' }] });
    let during = null;
    try {
      await click('hv-lot-submit');
      await waitFor(`document.querySelector('[data-testid="hv-positions"] [data-testid="panel-refreshing"]')`, 8000);
      during = await ev(`({ badge: document.querySelector('[data-testid="hv-positions"] [data-testid="panel-refreshing"]')?.innerText ?? null,
        prov: document.querySelector('[data-testid="hv-positions"] [data-testid="provenance-refreshing"]')?.innerText ?? null,
        shares: document.querySelector('[data-testid="hv-pos-shares-${A}"]')?.innerText.replace(/,/g, '') ?? null })`);
      await waitFor(`document.querySelector('[data-testid="hv-pos-shares-${A}"]')?.innerText.replace(/,/g, '') === '1100'`, 20000);
    } finally {
      setRewrite(null);
      await send('Fetch.disable');
    }
    const after = await ev(`!!document.querySelector('[data-testid="hv-positions"] [data-testid="panel-refreshing"]')`);
    check('H6b. 写入后重新读取估值期间：持仓面板标“更新中”、出处脚注说明显示的是上一次的数据（1000 股），读完后标记消失',
      during?.badge === '更新中' && /上一次/.test(during?.prov ?? '') && during?.shares === '1000' && !after, `读取中：${JSON.stringify(during)} · 读完后标记 ${after ? '仍在' : '消失'}`);
    await waitFor(`document.querySelector('[data-testid="hv-pos-shares-${A}"]')?.innerText.replace(/,/g, '') === '1100'`, 20000);
    const lotA2 = (await apiw('GET', `/v2/holdings/lots/${lotA.id}`)).body;
    check('H6. 修改批次（股数 1000 → 1100）→ 接口里的批次与页面持仓股数都变成 1100', lotA2?.shares === 1100 && (await tx(`hv-pos-shares-${A}`)).replace(/,/g, '') === '1100', `批次 #${lotA.id} ${lotA2?.shares} 股`);

    // H7 记录一笔卖出：A 卖 100 股（as_of 当天，按收盘价）→ 持仓 1000 股、出现卖出流水、已实现盈亏 = 接口
    await setVal('hv-sell-ticker', A);
    await setVal('hv-sell-date', d);
    await setVal('hv-sell-shares', 100);
    await setVal('hv-sell-price', cA);
    await setVal('hv-sell-fees', 5);
    await click('hv-sell-submit');
    await waitFor(`document.querySelector('[data-testid="hv-sell-msg-ok"]') && document.querySelector('[data-testid="hv-pos-shares-${A}"]')?.innerText.replace(/,/g, '') === '1000'`, 20000);
    const val2 = (await apiw('GET', `/v2/holdings/valuation?account=${id}&date=${d}`)).body;
    const txns = (await apiw('GET', `/v2/holdings/transactions?account=${id}`)).body || [];
    const sellTx = txns.find((x) => x.type === 'sell' && x.ticker === A);
    const pageTx = await ev(`[...document.querySelectorAll('[data-testid="hv-txn-row"]')].map(x => x.dataset.txnId + ':' + x.dataset.type)`);
    const realized = await tx('hv-sum-realized');
    check('H7. 记录卖出 100 股 → 持仓 1000 股、流水表出现这笔卖出、已实现盈亏 = /valuation', !!sellTx && pageTx.includes(`${sellTx.id}:sell`) && val2.positions.find((p) => p.ticker === A)?.shares === 1000 && near(realized, val2.summary.realized_pnl),
      `卖出流水 #${sellTx?.id} · 已实现 ${realized}（接口 ${val2.summary.realized_pnl?.toFixed(2)}）`);

    // H8 CSV 导入预览（dry_run）：行数 / 通过 / 错误与行号 = 接口；不写入，“确认导入”不可点
    const csv = `ticker,buy_date,shares,price,fees\n000001.SZ,${buyDate},100,10,5\n000002.SZ,${sat},150,8,5\n`;
    await setVal('hv-csv-kind', 'lots');
    await setVal('hv-csv-text', csv);
    await click('hv-csv-dryrun');
    await waitFor(`document.querySelector('[data-testid="hv-csv-result"]')?.dataset.dry === 'true'`, 15000);
    const apiDry = (await apiw('POST', `/v2/holdings/import?account=${id}&kind=lots&dry_run=true`, { csv })).body;
    const csvPage = await ev(`({ rows: document.querySelector('[data-testid="hv-csv-rows"]')?.innerText, valid: document.querySelector('[data-testid="hv-csv-valid"]')?.innerText, nerr: document.querySelector('[data-testid="hv-csv-nerr"]')?.innerText,
      lines: [...document.querySelectorAll('[data-testid="hv-csv-msg-error"]')].map(x => x.dataset.line + ':' + x.dataset.field), commitDisabled: document.querySelector('[data-testid="hv-csv-commit"]')?.disabled })`);
    const lotsAfter = (await apiw('GET', `/v2/holdings/lots?account=${id}`)).body || [];
    check('H8. CSV 预览校验：行数、通过行数、错误（行号与字段）= 接口 dry_run；预览不写入、“确认导入”不可点',
      numOf(csvPage.rows) === apiDry.rows && numOf(csvPage.valid) === apiDry.valid_rows && numOf(csvPage.nerr) === apiDry.errors.length && apiDry.errors.length > 0
        && JSON.stringify(csvPage.lines) === JSON.stringify(apiDry.errors.map((e) => `${e.line}:${e.field}`)) && csvPage.commitDisabled === true && lotsAfter.length === 2,
      `${csvPage.rows} 行 / 通过 ${csvPage.valid} / 错误 ${csvPage.nerr}：${csvPage.lines.join(' ')} · 批次仍是 ${lotsAfter.length} 笔`);

    // H8b CSV 确认导入：只留合法的一行 → 预览无错误 → “确认导入”可点 → 写入 1 行，接口里多一笔批次，持仓表多一只
    const csvOk = `ticker,buy_date,shares,price,fees\n000001.SZ,${buyDate},100,10,5\n`;
    await setVal('hv-csv-text', csvOk);
    await click('hv-csv-dryrun');
    await waitFor(`document.querySelector('[data-testid="hv-csv-result"]')?.dataset.dry === 'true' && document.querySelector('[data-testid="hv-csv-nerr"]')?.innerText === '0' && document.querySelector('[data-testid="hv-csv-commit"]')?.disabled === false`, 15000);
    await click('hv-csv-commit');
    await waitFor(`document.querySelector('[data-testid="hv-csv-result"]')?.dataset.committed === 'true' && document.querySelector('[data-testid="hv-pos-row"][data-ticker="000001.SZ"]')`, 30000);
    const lotsImp = (await apiw('GET', `/v2/holdings/lots?account=${id}`)).body || [];
    const impTxt = await tx('hv-csv-imported');
    check('H8b. CSV 确认导入：预览无错后才可确认，写入行数 = 1，接口里多一笔 000001.SZ 批次、持仓表出现这只股票',
      numOf(impTxt) === 1 && lotsImp.length === 3 && lotsImp.some((l) => l.ticker === '000001.SZ' && l.shares === 100) && (await ev(`!!document.querySelector('[data-testid="hv-pos-row"][data-ticker="000001.SZ"]')`)),
      `写入 ${impTxt} 行 · 批次 ${lotsImp.length} 笔`);

    // H9 删除批次 B → 持仓里没有 B（= /valuation），诊断只剩一只
    await click(`hv-pos-lots-btn-${B}`);
    await waitFor(`document.querySelector('[data-testid="hv-lot-delete-${lotB.id}"]')`, 5000);
    await click(`hv-lot-delete-${lotB.id}`);
    await waitFor(`document.querySelector('[data-testid="hv-lot-delete-confirm-${lotB.id}"]')`, 5000);
    await click(`hv-lot-delete-confirm-${lotB.id}`);
    await waitFor(`!document.querySelector('[data-testid="hv-pos-row"][data-ticker="${B}"]') && document.querySelectorAll('[data-testid="hv-diag-row"]').length === 2`, 60000);
    const val3 = (await apiw('GET', `/v2/holdings/valuation?account=${id}&date=${d}`)).body;
    const nDiag = await ev(`document.querySelectorAll('[data-testid="hv-diag-row"]').length`);
    check('H9. 删除批次 → 接口与页面持仓里都没有这只股票，诊断只数 = 剩下的持仓只数', !val3.positions.some((p) => p.ticker === B) && (await ev(`document.querySelectorAll('[data-testid="hv-pos-row"]').length`)) === val3.positions.length && nDiag === val3.positions.length,
      `剩 ${val3.positions.map((p) => p.ticker).join('、')}（诊断 ${nDiag} 只）`);

    // H10 删除账户（两步确认）→ 接口里没有这个账户
    await click('hv-account-delete');
    await waitFor(`document.querySelector('[data-testid="hv-account-delete-confirm"]')`, 5000);
    await click('hv-account-delete-confirm');
    await waitFor(`document.querySelector('[data-testid="hv-account-msg-ok"]')?.innerText.includes('已删除账户')`, 15000);
    const accs2 = (await apiw('GET', '/v2/holdings/accounts')).body || [];
    check('H10. 页面删除账户（两步确认）→ 接口里没有这个账户', !accs2.some((a) => a.id === id), `账户 #${id} 已删除`);
    if (!accs2.some((a) => a.id === id)) id = null;
  } finally {
    if (id !== null) {
      const r = await apiw('DELETE', `/v2/holdings/accounts/${id}?confirm=true`);
      console.log(`  （清理：删除测试账户 #${id} → ${r.status}）`);
    }
  }
}

// ================================================================ S 系列：研究助手侧栏（S2）——后端必须是替身（frontend/scripts/assistant_mock_backend.py：
// 离线重放 S1 冒烟夹具，不调用任何外部模型）；不是替身就不发提问，S 系列记为失败并说明。
// 每一项都拿页面和浏览器实际收到的 /ask 响应（CDP Network.getResponseBody）逐字段比对；隐私硬约束拿浏览器实际发出的请求体（requestWillBeSent 的 postData）断言。
async function assistantChecks({ d, ev, waitFor, send, setRewrite, askLog, expect5xx, ccLog }) {
  const setVal = (tid, v) => ev(`(() => { const el = document.querySelector('[data-testid="${tid}"]'); if (!el) return false;
    const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, ${JSON.stringify(String(v))});
    el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
  const click = (tid) => ev(`(() => { const el = document.querySelector('[data-testid="${tid}"]'); if (!el) return false; el.click(); return true; })()`);
  const nTurns = () => ev(`document.querySelectorAll('[data-testid="as-turn"]').length`);
  const lastTurn = `[...document.querySelectorAll('[data-testid="as-turn"]')].slice(-1)[0]`;
  const mockR = await fetch(`${APP}/api/__mock__/assistant/info`).catch(() => null);
  const mock = mockR && mockR.ok ? await mockR.json().catch(() => null) : null;
  if (!mock?.mock) {
    check('S*. 研究助手的 E2E 需要替身后端（frontend/scripts/assistant_mock_backend.py），不在真实后端上提问', false, '这个后端没有 /api/__mock__/assistant/info，S 系列没有执行');
    return;
  }
  // 提问并等这一轮结束（成功或出错），返回浏览器实际发出的请求体和实际收到的响应
  const ask = async ({ question, tickers = [], asOf = '', include = false, account = '' }) => {
    for (let i = 0; i < 10 && (await ev(`document.querySelectorAll('[data-testid="as-ticker-remove"]').length`)) > 0; i++) await click('as-ticker-remove');
    for (const t of tickers) {
      await setVal('as-ticker-input', t);
      await click('as-ticker-add');
    }
    await waitFor(`document.querySelectorAll('[data-testid="as-ticker-chip"]').length === ${tickers.length}`, 5000);
    await setVal('as-asof-input', asOf);
    const inc = await ev(`document.querySelector('[data-testid="as-include-holdings"]').checked`);
    if (inc !== include) await click('as-include-holdings');
    if (include) {
      await waitFor(`[...(document.querySelector('[data-testid="as-account"]')?.options ?? [])].some(o => o.value === ${JSON.stringify(account)})`, 10000);
      await setVal('as-account', account);
    }
    await setVal('as-question-input', question);
    const before = await nTurns();
    const n0 = askLog.length;
    await waitFor(`!document.querySelector('[data-testid="as-submit"]').disabled`, 5000);
    await click('as-submit');
    await waitFor(`document.querySelectorAll('[data-testid="as-turn"]').length === ${before + 1} && !${lastTurn}.querySelector('[data-testid="as-pending"]')`, 60000);
    const t0 = Date.now();
    while (askLog.length === n0 && Date.now() - t0 < 5000) await sleep(100);
    const req = askLog[askLog.length - 1];
    while (req && !req.finished && Date.now() - t0 < 10000) await sleep(100);
    let resp = null;
    if (req?.requestId) {
      try {
        const b = await send('Network.getResponseBody', { requestId: req.requestId });
        resp = JSON.parse(b.base64Encoded ? Buffer.from(b.body, 'base64').toString('utf8') : b.body);
      } catch {}
    }
    let body = null;
    try { body = JSON.parse(req?.postData ?? 'null'); } catch {}
    return { req, body, rawBody: req?.postData ?? '', resp, status: req?.status ?? null };
  };
  const turnDom = () => ev(`(() => { const t = ${lastTurn}; if (!t) return null; const q = (s) => t.querySelector('[data-testid="' + s + '"]');
    const rows = (s) => [...t.querySelectorAll('[data-testid="' + s + '"]')].map(x => ({ id: x.dataset.localId || null, status: x.dataset.status, badge: x.dataset.badge, text: x.querySelector('[data-testid="as-claim-text"]')?.innerText ?? '',
      badgeText: x.querySelector('[data-testid="as-badge"]')?.innerText ?? '', notes: [...x.querySelectorAll('[data-testid="as-claim-notes"] li')].map(y => y.innerText), value: x.querySelector('[data-testid="as-claim-value"]')?.innerText ?? null,
      valueCls: x.querySelector('[data-testid="as-claim-value"]')?.className ?? '', bindingRows: x.querySelectorAll('[data-testid="as-binding-row"]').length, type: x.dataset.claimType }));
    return { status: q('as-status')?.dataset.status ?? null, statusErr: q('as-status-error')?.innerText ?? null, asof: q('as-asof')?.innerText ?? null, answer: q('as-answer')?.innerText ?? null,
      tools: [...t.querySelectorAll('[data-testid="as-tool"]')].map(x => ({ name: x.dataset.name, asof: x.dataset.asof, text: x.innerText })),
      claims: rows('as-claim'), removed: rows('as-removed-item'), n: [q('as-n-claims'), q('as-n-passed'), q('as-n-failed'), q('as-n-sent-removed')].map(x => x?.innerText ?? null),
      cost: q('as-cost-rmb')?.innerText ?? null, spent: q('as-cost-spent')?.innerText ?? null, sent: q('as-sent')?.innerText ?? null,
      err: q('as-error') ? { kind: q('as-error').dataset.kind, code: q('as-error').dataset.statusCode, title: q('as-error-title')?.innerText, msgs: [...t.querySelectorAll('[data-testid="as-error-msg"]')].map(x => x.innerText) } : null,
      local: [...t.querySelectorAll('[data-testid="as-local-section"]')].map(x => ({ status: x.dataset.status, text: x.querySelector('[data-testid="as-local-text"]')?.innerText ?? '' })),
      vstate: q('as-versions')?.dataset.state ?? null, versions: [...t.querySelectorAll('[data-testid="as-version-row"]')].map(x => ({ kind: x.dataset.kind, id: x.dataset.id, text: x.innerText })) }; })()`);
  // 版本摘要的页面行 = 响应的 evidence_versions（被取代的写明取代它的编号，两类都写公告日与原因）；每条只有允许的字段、没有数值
  const versionsMatch = (dom, ev) => {
    const want = [...(ev?.superseded ?? []).map((x) => ['superseded', x]), ...(ev?.withheld ?? []).map((x) => ['withheld', x])];
    const fieldsOk = want.every(([, x]) => Object.keys(x).every((k) => ['id', 'ann_date', 'superseded_by', 'reason'].includes(k)) && Object.values(x).every((y) => y === null || typeof y === 'string'));
    return fieldsOk && dom.versions.length === want.length && want.every(([k, x], i) => dom.versions[i].kind === k && dom.versions[i].id === x.id && dom.versions[i].text.includes(x.ann_date ?? '—')
      && dom.versions[i].text.includes(x.reason ?? '—') && (k !== 'superseded' || dom.versions[i].text.includes(x.superseded_by ?? '—')));
  };
  // 期望的徽章（按后端语义独立写，不引用前端代码）：verified / minor_mismatch → verified，binding_mismatch → binding_mismatch，其余 → removed
  const wantBadge = (s) => (['verified', 'minor_mismatch'].includes(s) ? 'verified' : s === 'binding_mismatch' ? 'binding_mismatch' : 'removed');
  const rowsMatch = (dom, want) => dom.length === want.length && want.every((c, i) => dom[i].status === c.status && dom[i].badge === wantBadge(c.status) && dom[i].text === c.text
    && (c.status === 'binding_mismatch' ? /binding_mismatch/.test(dom[i].badgeText) : wantBadge(c.status) === 'removed' ? dom[i].badgeText.includes('被删') && dom[i].badgeText.includes(c.status_cn) : /verified/.test(dom[i].badgeText))
    && JSON.stringify(dom[i].notes) === JSON.stringify(c.notes) && dom[i].bindingRows === (c.binding ?? []).length);
  const errMsgs = (j) => { const x = j?.detail; if (typeof x === 'string') return [x]; const e = x?.errors ?? x; return Array.isArray(e) ? e.map((y) => (typeof y === 'string' ? y : y.msg)) : []; };

  // S1 打开侧栏：隐私提示、预算 = /api/v2/assistant/budget
  await send('Page.navigate', { url: APP + '/' });
  await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 20000);
  await click('hdr-assistant');
  await waitFor(`document.querySelector('[data-testid="assistant-panel"]')?.dataset.open === 'true' && document.querySelector('[data-testid="as-budget"]')?.dataset.state === 'ok'`, 15000);
  const bud = await api('/v2/assistant/budget');
  const bd = await ev(`Object.fromEntries(['spent', 'daily', 'remaining', 'usable', 'per-request', 'per-request-max', 'calls', 'date'].map(k => [k, document.querySelector('[data-testid="as-budget-' + k + '"]')?.innerText ?? null]))`);
  const hint = (await ev(`document.querySelector('[data-testid="as-privacy-hint"]')?.innerText ?? ''`)) || '';
  const budOk = near(bd.spent, bud.spent_rmb) && near(bd.daily, bud.daily_rmb) && near(bd.remaining, bud.remaining_rmb) && near(bd.usable, bud.usable_rmb) && near(bd['per-request'], bud.per_request_rmb) && near(bd['per-request-max'], bud.per_request_max_rmb) && Number(bd.calls) === bud.n_llm_calls && bd.date === bud.date_bj;
  check('S1. 侧栏打开：预算（已用 / 日上限 / 剩余 / 可用 / 单次上限与上界 / 调用次数 / 北京日期）= /api/v2/assistant/budget；隐私提示说明不要写自己的股数、成本、持有哪只，持仓诊断走本机',
    budOk && /股数/.test(hint) && /持有哪只/.test(hint) && /本机/.test(hint), `${JSON.stringify(bd)} vs ${bud.spent_rmb}/${bud.daily_rmb}/${bud.remaining_rmb}`);
  // S2 侧栏上没有“带入 / 导入持仓”一类的按钮；输入框不是预先填好的
  const ui = await ev(`(() => { const p = document.querySelector('[data-testid="assistant-panel"]'); return { buttons: [...p.querySelectorAll('button, [role=button], a')].map(b => (b.innerText || b.title || '').trim()),
    leak: /带入|一键|导入.{0,4}持仓|填入/.test(p.innerText), q: document.querySelector('[data-testid="as-question-input"]').value, chips: p.querySelectorAll('[data-testid="as-ticker-chip"]').length }; })()`);
  check('S2. 侧栏没有“带入 / 导入我的持仓”之类的按钮，问题框和代码框都是空的（不预先填持仓）', !ui.leak && !ui.buttons.some((b) => /持仓|自选/.test(b)) && ui.q === '' && ui.chips === 0, ui.buttons.join(' | '));
  // S3 代码框：不合法的不加入，说明原因
  await setVal('as-ticker-input', '600519');
  await click('as-ticker-add');
  const terr = await waitFor(`document.querySelector('[data-testid="as-ticker-error"]')?.innerText.includes('600519')`, 5000);
  check('S3. 代码框输入缺后缀的 600519：不加入，提示格式', terr && (await ev(`document.querySelectorAll('[data-testid="as-ticker-chip"]').length`)) === 0);
  await setVal('as-ticker-input', '');

  let accA = null;
  let accB = null;
  try {
    // S4 夹具重放：请求体 = 用户输入；页面的工具轨迹、声明徽章、计数、回答、费用 = 浏览器收到的响应
    // 问题末尾加本次运行的字母标记：请求哈希每次不同，不命中 llm_cache（命中时费用为 0，费用显示错了也看不出来）
    const nonce = Date.now().toString(36).replace(/\d/g, (x) => 'abcdefghij'[Number(x)]);
    const q1 = `贵州茅台最近一期财报怎么样？（${nonce}）`;
    const r1 = await ask({ question: q1, tickers: ['600519.SH'], asOf: '2026-10-26' });
    const t1 = await turnDom();
    const R1 = r1.resp;
    check('S4a. 用户输入代码 600519.SH 与 as_of：浏览器发出的请求体只有问题、这只代码、as_of、include_holdings=false',
      JSON.stringify(r1.body) === JSON.stringify({ question: q1, tickers: ['600519.SH'], include_holdings: false, as_of: '2026-10-26' }), r1.rawBody);
    const toolsOk = !!R1 && t1.tools.length === R1.tools_used.length && R1.tools_used.length > 0 && R1.tools_used.every((n, i) => t1.tools[i].name === n && t1.tools[i].asof === R1.as_of && t1.tools[i].text.includes(n) && t1.tools[i].text.includes(R1.as_of));
    check('S4b. 工具调用轨迹：每一步的工具名与 as_of = 响应的 tools_used / as_of（按顺序）', toolsOk, R1 ? `${t1.tools.map((x) => `${x.name}@${x.asof}`).join(' ')} vs ${R1.tools_used.join(',')}@${R1.as_of}` : '没有拿到响应');
    check('S4c. 每条声明的核验徽章、正文、绑定行、原因 = 响应的 claims（10 条 verified）；回答正文、状态、as_of = 响应',
      !!R1 && rowsMatch(t1.claims, R1.claims) && t1.removed.length === 0 && R1.claims.length === 10 && t1.answer === R1.answer && t1.status === R1.status && t1.asof === R1.as_of,
      R1 ? `${t1.claims.map((c) => `${c.id}:${c.badge}`).join(' ')}` : '');
    const v = R1?.verification ?? {};
    check('S4d. 核对计数（声明 / 通过 / 没通过 / 删句）与本次估算费用（没命中缓存，> 0）、今日已用 = 响应',
      !!R1 && t1.n.map(Number).join() === [v.n_claims, v.n_passed, v.n_failed, v.n_answer_sentences_removed].join() && R1.cost_rmb > 0 && near(t1.cost, R1.cost_rmb) && near(t1.spent, R1.budget.spent_rmb),
      `${t1.n.join('/')} · ${t1.cost} vs ${R1?.cost_rmb} · ${t1.spent} vs ${R1?.budget?.spent_rmb}`);
    const byId = Object.fromEntries((t1.claims || []).map((c) => [c.id, c]));
    const toneWant = (c) => (c.claim_type === 'computed' || /%/.test(c.unit ?? '') ? sgn(c.value) : 0);
    const toneBad = (R1?.claims || []).filter((c) => toneOf(byId[c.local_id]?.valueCls) !== toneWant(c) || !near(byId[c.local_id]?.value, c.value));
    check('S4e. 声明数值 = 响应原值；差额 / 增速（computed 或单位 %）红涨绿跌，营收、利润这类水平值中性', !!R1 && toneBad.length === 0,
      toneBad.length ? JSON.stringify(toneBad.slice(0, 2).map((c) => [c.local_id, c.value, byId[c.local_id]])) : (R1?.claims || []).filter((c) => toneWant(c)).map((c) => `${c.local_id} ${byId[c.local_id].value}${toneOf(byId[c.local_id].valueCls) > 0 ? '红' : '绿'}`).join(' '));
    // S5 核验演示：binding_mismatch、被删的声明与句子
    const r2 = await ask({ question: `贵州茅台财报核验演示（${nonce}）`, tickers: ['600519.SH'], asOf: '2026-10-26' });
    const t2 = await turnDom();
    const R2 = r2.resp;
    const bm = (R2?.removed || []).filter((c) => c.status === 'binding_mismatch');
    check('S5. 核验演示：被删列表 = 响应 removed（binding_mismatch 徽章单独一类并显示绑定行与原因，mismatch 与没出处的句子标“被删”），保留的声明 = 响应 claims，工具轨迹 = financials、forecasts',
      !!R2 && bm.length > 0 && rowsMatch(t2.removed, R2.removed) && rowsMatch(t2.claims, R2.claims) && t2.removed.some((x) => x.badge === 'removed' && x.type === 'answer_sentence') && t2.tools.map((x) => x.name).join() === R2.tools_used.join() && R2.tools_used.join() === 'financials,forecasts',
      R2 ? t2.removed.map((x) => `${x.id || '句'}:${x.badge}`).join(' ') : '没有拿到响应');
    // S5c 证据版本摘要（U14）：核验演示里首发预告被修正预告取代 → 页面列出编号、公告日、取代它的编号与原因，不带数值
    check('S5c. 证据版本摘要 = 响应 evidence_versions：被取代的首发预告写明编号、公告日、取代它的编号与原因；每条只有这几项、没有数值；S4 那问（没有被取代的）写明“没有”',
      !!R2 && (R2.evidence_versions?.superseded ?? []).length > 0 && t2.vstate === 'ok' && versionsMatch(t2, R2.evidence_versions) && t1.vstate === 'empty',
      `${t2.versions.map((x) => `${x.kind}:${x.id}`).join(' ')} · S4 ${t1.vstate}`);
    // S5b 第二问：今日已用（两问之和）> 本次费用，页面的“本次估算费用”必须是本次的、不是今日累计
    check('S5b. 第二次提问：本次估算费用 = 响应 cost_rmb（> 0），今日已用 = 响应 budget.spent_rmb（大于本次费用，两者不能混）',
      !!R2 && R2.cost_rmb > 0 && R2.budget.spent_rmb > R2.cost_rmb && near(t2.cost, R2.cost_rmb) && near(t2.spent, R2.budget.spent_rmb),
      `${t2.cost} vs ${R2?.cost_rmb} · ${t2.spent} vs ${R2?.budget?.spent_rmb}`);
    // S6 422 隐私拦截：原因逐条照后端
    const r3 = await ask({ question: '我持有 1200 股宁德时代，成本 56.78 元，现在怎么办？' });
    const t3 = await turnDom();
    const want3 = errMsgs(r3.resp);
    check('S6. 问题里写了自己的股数与成本 → 422 隐私拦截：页面标明“隐私拦截（422）”，原因逐条 = 后端返回', r3.status === 422 && t3.err?.kind === 'privacy' && t3.err.code === '422' && /隐私拦截/.test(t3.err.title) && JSON.stringify(t3.err.msgs) === JSON.stringify(want3) && want3.length >= 2,
      t3.err ? `${t3.err.title}：${t3.err.msgs.join(' | ').slice(0, 120)}` : `状态 ${r3.status}，页面没有错误块`);

    // S7 隐私硬约束（Judge P5.1-S1）：录入持仓（两个测试账户各一笔），持仓页加载过这些持仓之后，勾选“附上本机持仓诊断”问“大盘怎么样”
    if (process.env.QM_E2E_HOLDINGS_WRITE !== '1') {
      check('S7*. 录入持仓后的隐私断言需要 QM_E2E_HOLDINGS_WRITE=1（确认后端用的是测试库）', false, '未设置');
    } else {
      const stamp = Date.now() % 100000;
      accA = (await apiw('POST', '/v2/holdings/accounts', { name: `E2E-S2A-${stamp}`, style_preference: '均衡', capital: 200000, boards: ['MAIN'] })).body;
      accB = (await apiw('POST', '/v2/holdings/accounts', { name: `E2E-S2B-${stamp}`, style_preference: '均衡', capital: 150000, boards: ['MAIN'] })).body;
      const lotA = await apiw('POST', `/v2/holdings/lots?account=${accA?.id}`, { ticker: '600036.SH', buy_date: d, shares: 1300, price: 41.37 });
      const lotB = await apiw('POST', `/v2/holdings/lots?account=${accB?.id}`, { ticker: '000858.SZ', buy_date: d, shares: 700, price: 118.26 });
      check('S7a. 测试库里录入两个账户的持仓（600036.SH、000858.SZ）', !!accA?.id && !!accB?.id && lotA.status === 201 && lotB.status === 201, `${accA?.id} ${lotA.status} / ${accB?.id} ${lotB.status}`);
      // 先让持仓页把账户 A 的持仓读进页面（前端内存里有持仓数据），再去侧栏提问。
      // 账户是经接口直接建的：重新载入页面，App 层共享的账户列表（U14：一次页面加载只读一次）才会有它们
      await send('Page.navigate', { url: APP + '/' });
      await waitFor(`document.querySelector('[data-testid="premarket-view"]')`, 20000);
      await ev(`document.querySelector('[data-testid="nav-holdings"]').click(), true`);
      await waitFor(`document.querySelector('[data-testid="hv-account-select"]')`, 15000);
      await setVal('hv-account-select', String(accA.id));
      const posShown = await waitFor(`[...document.querySelectorAll('[data-testid="hv-pos-row"]')].some(r => r.innerText.includes('600036.SH'))`, 30000);
      await click('hdr-assistant');
      await waitFor(`document.querySelector('[data-testid="assistant-panel"]')?.dataset.open === 'true'`, 5000);
      const r4 = await ask({ question: '大盘怎么样', include: true, account: accA.name });
      const t4 = await turnDom();
      const raw = r4.rawBody || '';
      // 账户名是勾选诊断时必须带的（只到本机后端）；除它之外的请求体里不能有任何持仓代码、股数、成本、本金
      const { account: sentAccount, ...rest } = r4.body || {};
      const rest4 = JSON.stringify(rest);
      const leaks = ['600036', '000858', '1300', '41.37', '700', '118.26', '200000', '150000'].filter((x) => rest4.includes(x));
      check('S7b. 录入持仓、持仓页已显示持仓之后，勾选“附上本机持仓诊断”问“大盘怎么样”：浏览器发出的 /ask 请求体 tickers 为空，请求体里没有任何持仓代码、股数、成本、本金（只多一个账户名）',
        posShown && Array.isArray(r4.body?.tickers) && r4.body.tickers.length === 0 && leaks.length === 0 && !/600036|000858/.test(raw) && sentAccount === accA.name
          && JSON.stringify(Object.keys(r4.body).sort()) === JSON.stringify(['account', 'include_holdings', 'question', 'tickers']) && r4.body.include_holdings === true && r4.body.question === '大盘怎么样',
        `持仓页显示 ${posShown ? '是' : '否'} · 请求体 ${raw}${leaks.length ? ' · 泄露 ' + leaks.join(',') : ''}`);
      const R4 = r4.resp;
      check('S7c. 本机持仓诊断只来自响应的 local_sections：页面原样显示后端的段落（含持仓代码，只在本机），状态与弃答原因 = 响应',
        !!R4 && Array.isArray(R4.local_sections) && t4.local.length === R4.local_sections.length && R4.local_sections.length === 1 && t4.local[0].text === R4.local_sections[0].text && t4.local[0].status === R4.local_sections[0].status && t4.local[0].text.includes('600036.SH') && t4.status === R4.status && t4.statusErr === R4.error,
        R4 ? `${t4.local[0]?.status} · ${String(t4.local[0]?.text).slice(0, 60)}…` : '没有拿到响应');
      // S7d 后端兜底（S2 保险）：用户自己在代码框里放了持仓代码、问题里却没写到 → 后端 422，页面照样说明
      const r5 = await ask({ question: '大盘怎么样', tickers: ['600036.SH'], include: true, account: accA.name });
      const t5 = await turnDom();
      check('S7d. 用户自己把持有的 600036.SH 放进代码框、问题里没写 → 后端 S2 保险 422，页面归为隐私拦截、原因 = 后端', r5.status === 422 && t5.err?.kind === 'privacy' && JSON.stringify(t5.err.msgs) === JSON.stringify(errMsgs(r5.resp)),
        t5.err ? t5.err.msgs.join(' | ').slice(0, 120) : `状态 ${r5.status}`);
      // S8 500 过滤未生效：替身的故障开关让持仓库的 list_lots 不按账户过滤 → 后端 U5 断言拒绝提问
      await apiw('POST', '/__mock__/assistant/fault', { filter_dropped: true });
      expect5xx(true);
      let r6 = null;
      let t6 = null;
      try {
        r6 = await ask({ question: '大盘怎么样' });
        t6 = await turnDom();
      } finally {
        expect5xx(false);
        await apiw('POST', '/__mock__/assistant/fault', { filter_dropped: false });
      }
      check('S8. 持仓过滤未生效（替身故障开关）→ 后端 500：页面标明“持仓过滤未生效（500）”，原因 = 后端返回', r6?.status === 500 && t6?.err?.kind === 'filter' && t6.err.code === '500' && /过滤未生效/.test(t6.err.title) && JSON.stringify(t6.err.msgs) === JSON.stringify(errMsgs(r6.resp)),
        t6?.err ? `${t6.err.title}：${t6.err.msgs.join(' | ').slice(0, 100)}` : `状态 ${r6?.status}`);
    }
    // S9 构造 429 / 503（改写浏览器收到的响应）：页面说明预算用完 / 没有密钥
    for (const [code, kind, word, detail] of [[429, 'budget', '预算', { errors: [{ field: 'budget', msg: '测试构造：今天的助手预算已用完' }] }], [503, 'no_key', '密钥', '测试构造：没有配置模型密钥（DEEPSEEK_API_KEY），助手不可用']]) {
      setRewrite((url) => (/\/api\/v2\/assistant\/ask/.test(url) ? { __status: code, body: { detail } } : undefined));
      await send('Fetch.enable', { patterns: [{ urlPattern: '*/api/v2/assistant/ask', requestStage: 'Response' }] });
      let t = null;
      try {
        await ask({ question: '贵州茅台最近一期财报怎么样？', tickers: ['600519.SH'], asOf: '2026-10-26' });
        t = await turnDom();
      } finally {
        setRewrite(null);
        await send('Fetch.disable');
      }
      const msgs = typeof detail === 'string' ? [detail] : detail.errors.map((x) => x.msg);
      check(`S9 ${code}. 构造 ${code}：页面归为 ${kind}，标题写明${word}与状态码，原因照原样`, t?.err?.kind === kind && t.err.code === String(code) && t.err.title.includes(word) && t.err.title.includes(String(code)) && JSON.stringify(t.err.msgs) === JSON.stringify(msgs),
        t?.err ? `${t.err.title}：${t.err.msgs.join(' | ')}` : '没有错误块');
    }
    // S9b 构造 200（U14，S2 Judge M2b）：minor_mismatch（应归 verified）、多种被删状态、binding_mismatch、删句、superseded 与 withheld 各一条
    const fake = (j) => ({ ...j, status: 'ok', error: null, answer: '构造的回答。',
      claims: [{ local_id: 'k1', claim_type: 'reported_fact', text: '构造：营业收入 1.00 亿元', value: 1e8, unit: '元', evidence_ids: ['tushare:income:X:1'], status: 'verified', status_cn: '已核实', notes: [],
                 binding: [{ text: '1.00 亿元', fields: ['revenue'], subject: ['600519.SH'], period: ['20260630'], unit: '元', item_text: '营业收入', period_text: '2026年半年报' }] },
               { local_id: 'k2', claim_type: 'computed', text: '构造：同比增长约 1.5%', value: 1.47, unit: '%', evidence_ids: [], status: 'minor_mismatch', status_cn: '已核实（舍入差异）', notes: ['构造：舍入差 0.03'], binding: [] }],
      removed: [{ local_id: 'k4', claim_type: 'reported_fact', text: '构造：五粮液营业收入 1.00 亿元', value: 1e8, unit: '元', evidence_ids: ['tushare:income:X:1'], status: 'binding_mismatch', status_cn: '主体 / 科目 / 期间 / 单位 / 口径与证据不符', notes: ['subject：构造的主体不符', 'period：构造的期间不符'],
                  binding: [{ text: '1.00 亿元', fields: ['revenue'], subject: ['600519.SH'], period: ['20260630'], unit: '元', item_text: '营业收入', period_text: '2026年半年报' }] },
                { local_id: 'k5', claim_type: 'reported_fact', text: '构造：市盈率 15 倍', value: 15, unit: '倍', evidence_ids: ['made:up:1'], status: 'missing_evidence', status_cn: '证据缺失', notes: ['构造：证据缺失'], binding: [] },
                { local_id: 'k6', claim_type: 'reported_fact', text: '构造：毛利率 91.5%', value: 91.5, unit: '%', evidence_ids: ['tushare:income:X:1'], status: 'unverifiable', status_cn: '无法核对', notes: ['构造：只引用编号'], binding: [] },
                { local_id: null, claim_type: 'answer_sentence', text: '构造：净利润 99 亿元。', status: 'unsourced_number', status_cn: '有找不到出处的数字', notes: ['构造：找不到出处'] }],
      verification: { n_claims: 5, n_passed: 2, n_failed: 3, n_answer_sentences_removed: 1, verifier: '构造' },
      evidence_versions: { superseded: [{ id: 'tushare:forecast:X:20260630:20260710', ann_date: '20260710', superseded_by: 'tushare:forecast:X:20260630:20260720', reason: '构造：同一报告期有更晚生效的版本' }],
                           withheld: [{ id: 'tushare:income:X:20250630:20250828', ann_date: '20250828', reason: '构造：as_of 时还没有已生效版本' }], note: '构造的说明' } });
    let F = null;
    setRewrite((url, j) => (/\/api\/v2\/assistant\/ask/.test(url) ? (F = fake(j)) : undefined));
    await send('Fetch.enable', { patterns: [{ urlPattern: '*/api/v2/assistant/ask', requestStage: 'Response' }] });
    let t9 = null;
    try {
      await ask({ question: '贵州茅台最近一期财报怎么样？', tickers: ['600519.SH'], asOf: '2026-10-26' });
      t9 = await turnDom();
    } finally {
      setRewrite(null);
      await send('Fetch.disable');
    }
    const k2 = t9?.claims.find((x) => x.id === 'k2');
    check('S9b. 构造 200：minor_mismatch 显示为 verified（带“舍入差异”与原因），binding_mismatch 徽章带后端 status_cn，证据缺失 / 无法核对 / 删句都标“被删”且原因逐条照写；superseded 与 withheld 各一条照写',
      !!F && !!t9 && rowsMatch(t9.claims, F.claims) && rowsMatch(t9.removed, F.removed) && k2?.badge === 'verified' && /舍入差异/.test(k2.badgeText)
        && t9.removed.find((x) => x.id === 'k4')?.badgeText.includes(F.removed[0].status_cn) && t9.removed.filter((x) => x.badge === 'removed').length === 3 && versionsMatch(t9, F.evidence_versions) && t9.versions.length === 2,
      t9 ? `${t9.claims.map((c) => `${c.id}:${c.badge}`).join(' ')} | ${t9.removed.map((c) => `${c.id || '句'}:${c.badge}`).join(' ')} | 版本 ${t9.versions.length} 行` : '没有出现');
    // S10 每次提问之后预算条重新读取 = 接口；整个 S 系列没有任何外发请求
    const bud2 = await api('/v2/assistant/budget');
    await waitFor(`document.querySelector('[data-testid="as-budget-calls"]')?.innerText === ${JSON.stringify(String(bud2.n_llm_calls))}`, 10000);
    const sp2 = await ev(`document.querySelector('[data-testid="as-budget-spent"]')?.innerText ?? null`);
    const info2 = await (await fetch(`${APP}/api/__mock__/assistant/info`)).json();
    check('S10. 提问之后预算条重新读取（已用、调用次数 = /api/v2/assistant/budget）；替身后端记录的外发请求 = 0', near(sp2, bud2.spent_rmb) && (await ev(`document.querySelector('[data-testid="as-budget-calls"]')?.innerText`)) === String(bud2.n_llm_calls) && info2.outbound_calls === 0,
      `${sp2} vs ${bud2.spent_rmb} · 调用 ${bud2.n_llm_calls} · 外发 ${info2.outbound_calls}`);
    // S12 响应头（U14，S2 Judge N4–N6）：浏览器收到的 /ask（200 / 422 / 500）、/budget、/holdings/accounts 一律 Cache-Control: no-store
    const want12 = { ask: /\/api\/v2\/assistant\/ask(\?|$)/, budget: /\/api\/v2\/assistant\/budget(\?|$)/, accounts: /\/api\/v2\/holdings\/accounts(\?|$)/ };
    const seen12 = Object.fromEntries(Object.entries(want12).map(([k, re]) => [k, ccLog.filter((x) => re.test(x.url))]));
    const bad12 = Object.values(seen12).flat().filter((x) => !/(^|,\s*)no-store\b/i.test(x.cc ?? ''));
    const codes12 = [...new Set(seen12.ask.map((x) => x.status))].sort();
    check('S12. 响应头：浏览器收到的 /api/v2/assistant/ask（含 200 / 422 / 500）、/budget、/api/v2/holdings/accounts 全部 Cache-Control: no-store',
      bad12.length === 0 && Object.values(seen12).every((xs) => xs.length > 0) && [200, 422, 500].every((c) => codes12.includes(c)),
      `${Object.entries(seen12).map(([k, xs]) => `${k} ${xs.length} 个`).join(' · ')} · /ask 状态 ${codes12.join('/')}${bad12.length ? ' · 缺 no-store：' + bad12.slice(0, 2).map((x) => `${x.status} ${x.url.replace(/^https?:\/\/[^/]+/, '')} [${x.cc}]`).join(' | ') : ''}`);
    // S11 关上再打开，对话还在
    const nBefore = await nTurns();
    await click('as-close');
    const closed = await ev(`document.querySelector('[data-testid="assistant-panel"]').dataset.open === 'false' && getComputedStyle(document.querySelector('[data-testid="assistant-panel"]')).display === 'none'`);
    await click('hdr-assistant');
    check('S11. 侧栏关上后不可见，再打开对话还在', closed && (await nTurns()) === nBefore && nBefore > 0, `${nBefore} 轮`);
  } finally {
    for (const a of [accA, accB]) {
      if (a?.id) {
        const r = await apiw('DELETE', `/v2/holdings/accounts/${a.id}?confirm=true`);
        console.log(`  （清理：删除测试账户 #${a.id} → ${r.status}）`);
      }
    }
  }
}

async function main() {
  if (!fs.existsSync(EDGE_PATH)) throw new Error(`Edge not found at ${EDGE_PATH}`);
  // 同一端口同一时间只有一个 E2E（端口本身就互斥），所以按端口用固定目录；先结束上一次留下的 Edge、清空残留
  killProfileEdges();
  rmProfile();
  // CDP 端口已经有人在用（别的 E2E / 别的 Edge）：报错退出，不能接到别人的浏览器上
  const busy = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/version`).then(() => true).catch(() => false);
  if (busy) {
    console.error(`E2E: CDP 端口 ${DEBUG_PORT} 已被占用（别的 Edge / E2E 在用），换 QM_E2E_CDP_PORT 或先结束那个进程`);
    process.exit(2);
  }
  fs.mkdirSync(PROFILE_DIR, { recursive: true });
  const profile = PROFILE_DIR;
  const edge = spawn(
    EDGE_PATH,
    ['--headless=new', `--remote-debugging-port=${DEBUG_PORT}`, '--window-size=1600,1000', '--disable-gpu', '--no-first-run', `--user-data-dir=${profile}`, 'about:blank'],
    { stdio: 'ignore' }
  );
  let cleaned = false;
  const cleanup = () => {
    if (cleaned) return;
    cleaned = true;
    // 先结束整棵 Edge 进程树（只 kill 主进程时子进程还占着配置目录里的文件，删不掉）
    try { if (edge.pid) spawnSync('taskkill', ['/PID', String(edge.pid), '/T', '/F'], { stdio: 'ignore' }); } catch {}
    try { edge.kill(); } catch {}
    killProfileEdges();
    try { rmProfile(); } catch (e) { console.error('E2E: 删除 Edge 配置目录失败', PROFILE_DIR, String(e).slice(0, 120)); }
  };
  process.on('exit', cleanup);
  for (const sig of ['SIGINT', 'SIGTERM', 'SIGBREAK']) process.on(sig, () => { cleanup(); process.exit(130); });

  let targets = null;
  for (let i = 0; i < 25 && !targets; i++) {
    await sleep(400);
    try {
      const r = await fetch(`http://127.0.0.1:${DEBUG_PORT}/json`);
      if (r.ok) targets = await r.json();
    } catch {}
  }
  if (!targets?.length) throw new Error('no CDP target');
  const ws = new WebSocket(targets.find((t) => t.type === 'page').webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let id = 1;
  const pending = new Map();
  const exceptions = [];
  const consoleErrors = [];
  const badResponses = [];
  const apiResponses = []; // 每个 /api 响应的状态码（V13b 用）
  // W 系列的接口改写：rewriteFn(url, json) 返回改写后的 JSON，返回 undefined 表示原样放行
  let rewriteFn = null;
  const constructedUrls = new Set(); // 改写构造的非 200 响应：不算进“无 5xx”检查（是测试自己造的）
  const setRewrite = (fn) => { rewriteFn = fn; };
  // S 系列：浏览器发出的每个 /api/v2/assistant/ask（请求体、状态码、是否收完）；替身故障开关构造的 500 不算进“无 5xx”
  const askLog = [];
  const ccLog = []; // 助手与持仓接口真实响应（不含测试构造的）的 Cache-Control（S12）
  let allowAsk5xx = false;
  const expect5xx = (on) => { allowAsk5xx = on; };
  const onPaused = async (p) => {
    const rid = p.requestId;
    try {
      if (!rewriteFn || p.responseErrorReason || p.responseStatusCode !== 200) { await send('Fetch.continueRequest', { requestId: rid }); return; }
      const b = await send('Fetch.getResponseBody', { requestId: rid });
      const txt = b.base64Encoded ? Buffer.from(b.body, 'base64').toString('utf8') : b.body;
      const out = rewriteFn(p.request.url, JSON.parse(txt));
      if (out === undefined) { await send('Fetch.continueRequest', { requestId: rid }); return; }
      // 返回 { __status, body } 时按指定状态码交回（构造 404 等）；否则按 200 交回改写后的 JSON
      // 返回 { __delay: 毫秒 } 时原样放行，但先压住这么久（构造“重新读取很慢”，看页面的“更新中”标记）
      if (out && typeof out === 'object' && '__delay' in out) { await sleep(out.__delay); await send('Fetch.continueRequest', { requestId: rid }); return; }
      const status = out && typeof out === 'object' && '__status' in out ? out.__status : 200;
      if (status !== 200) constructedUrls.add(p.request.url);
      const payload = status === 200 ? out : out.body;
      // no-store：构造的响应不能被浏览器缓存，否则关闭改写之后页面还可能读到它
      await send('Fetch.fulfillRequest', { requestId: rid, responseCode: status, responseHeaders: [{ name: 'Content-Type', value: 'application/json' }, { name: 'Cache-Control', value: 'no-store' }], body: Buffer.from(JSON.stringify(payload)).toString('base64') });
    } catch (err) {
      console.error('rewrite error', p.request?.url, String(err).slice(0, 160));
      try { await send('Fetch.continueRequest', { requestId: rid }); } catch {}
    }
  };
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.method === 'Fetch.requestPaused') { onPaused(m.params); return; }
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? rej(m.error) : res(m.result);
    } else if (m.method === 'Runtime.exceptionThrown') {
      exceptions.push(m.params.exceptionDetails?.exception?.description || m.params.exceptionDetails?.text);
    } else if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') {
      consoleErrors.push((m.params.args || []).map((a) => a.value || a.description || '').join(' '));
    } else if (m.method === 'Network.requestWillBeSent') {
      const q = m.params.request;
      if (q.method === 'POST' && /\/api\/v2\/assistant\/ask(\?|$)/.test(q.url)) askLog.push({ requestId: m.params.requestId, url: q.url, postData: q.postData ?? null, status: null, finished: false });
    } else if (m.method === 'Network.loadingFinished' || m.method === 'Network.loadingFailed') {
      const a = askLog.find((x) => x.requestId === m.params.requestId);
      if (a) a.finished = true;
    } else if (m.method === 'Network.responseReceived') {
      const r = m.params.response;
      const a = askLog.find((x) => x.requestId === m.params.requestId);
      if (a) a.status = r.status;
      if (/\/api\/v2\/(assistant|holdings)\//.test(r.url) && !rewriteFn) {
        const h = Object.fromEntries(Object.entries(r.headers || {}).map(([k, v]) => [k.toLowerCase(), v]));
        ccLog.push({ url: r.url, status: r.status, cc: h['cache-control'] ?? null });
      }
      const allowed = allowAsk5xx && /\/api\/v2\/assistant\/ask/.test(r.url);
      if (r.url.includes('/api/') && r.status >= 500 && !constructedUrls.has(r.url) && !allowed) badResponses.push(`${r.status} ${r.url}`);
      if (/^https?:\/\/[^/]+\/api\//.test(r.url)) apiResponses.push({ status: r.status, url: r.url }); // 只算接口请求，不算 /src/api/*.ts 模块
    }
  };
  // CDP 命令 60 s 没有回应就报错（F3 Judge S4：原来没有超时，10-26 A6 挂了 20 多分钟）
  const send = (method, params = {}) => new Promise((res, rej) => {
    const i = id++;
    const timer = setTimeout(() => { if (pending.has(i)) { pending.delete(i); rej(new Error(`CDP ${method} 60 s 没有回应`)); } }, 60000);
    pending.set(i, { res: (v) => { clearTimeout(timer); res(v); }, rej: (e) => { clearTimeout(timer); rej(e); } });
    ws.send(JSON.stringify({ id: i, method, params }));
  });
  const ev = async (expr) => (await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true })).result?.value;
  const waitFor = async (expr, ms = 20000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
      if (await ev(`Boolean(${expr})`)) return true;
      await sleep(300);
    }
    return false;
  };
  const clickText = (txt) => ev(`(() => { const b = [...document.querySelectorAll('button, [role=button], div, span')].find(x => x.children.length < 4 && x.innerText && x.innerText.trim().startsWith(${JSON.stringify(txt)})); if (b) { b.click(); return true; } return false; })()`);
  const text = (sel) => ev(`document.querySelector(${JSON.stringify(sel)})?.innerText ?? null`);

  await send('Page.enable');
  await send('Runtime.enable');
  await send('Network.enable');

  // ---------------------------------------------------------------- 后端真实值
  const health = await api('/health');
  const d = health.latest_run;
  const dates = await api('/dates');
  const formal = await api(`/formal/${d}`);
  const funnel = await api(`/funnel/${d}`);
  const ic = await api('/forward_ic?horizon=5');
  const rtV2Hist = await api(`/redteam/${dates.runs[0]}?source=f4&horizon=5&version=v2`);
  console.log(`latest_run = ${d}; runs = ${dates.runs.length}`);

  await send('Page.navigate', { url: APP + '/' });
  check('1. 页面挂载并选中最新运行日', await waitFor(`document.body.innerText.includes(${JSON.stringify(d)})`));

  // 分组：v = V2 导航 / 盘前作战室 / 占位页 / 工作台 V16–V18；w = 接口改写；h = 我的持仓（写测试库）；legacy = 原有 2–11。
  // QM_E2E_ONLY=v,h 之类只跑其中几组（变异测试用；premarket 是 v 的旧名）；不设就跑全套。1 号和 9 号总是跑。
  const ONLY = (process.env.QM_E2E_ONLY || '').split(',').map((s) => s.trim()).filter(Boolean).map((s) => (s === 'premarket' ? 'v' : s));
  const inGroup = (g) => ONLY.length === 0 || ONLY.includes(g);
  const finish = () => {
    const unexpected = consoleErrors.filter((x) => !/Failed to load resource|404/.test(x));
    check('9. 无未捕获异常、无 5xx、无非 404 的控制台错误', exceptions.length === 0 && badResponses.length === 0 && unexpected.length === 0,
      JSON.stringify({ exceptions: exceptions.slice(0, 2), badResponses: badResponses.slice(0, 3), unexpected: unexpected.slice(0, 2) }));
    ws.close();
    cleanup();
    const failed = results.filter((r) => !r.ok);
    console.log(`\n${ONLY.length ? `[只跑 ${ONLY.join(',')}] ` : ''}${results.length - failed.length}/${results.length} passed`);
    process.exit(failed.length ? 1 : 0);
  };

  // ---------------------------------------------------------------- V2：导航分区、盘前作战室 v0、占位页、缺数据日期、工作台里 F1 改过的组件
  if (inGroup('v')) {
    await premarketChecks({ d, dates, formal, ev, waitFor, text, apiResponses });
    await cockpitV2Checks({ d, dates, formal, ev, waitFor });
  }
  // ---------------------------------------------------------------- 接口改写：卖单、无参考价、正负收益、缺字段、上涨不到一半
  if (inGroup('w')) await rewriteChecks({ d, formal, ev, waitFor, send, setRewrite });
  // ---------------------------------------------------------------- 盘前作战（D1）：页面 = /api/v2/premarket；构造的缺数据 / 无接口 / 出错
  if (inGroup('d')) await premarketD1Checks({ d, dates, ev, waitFor, send, setRewrite, apiResponses });
  // ---------------------------------------------------------------- 策略实验室 · 多策略赛马（F3）：页面 = /api/v2/arena；措辞照登记；构造空矩阵 / 单档 / 缺字段
  if (inGroup('a')) await arenaChecks({ ev, waitFor, send, setRewrite, apiResponses });
  // ---------------------------------------------------------------- 盘后复盘中心（F4）：页面 = /api/v2/postmarket；构造无接口 / 出错 / 缺数据 / 恒等式不通过
  if (inGroup('p')) await postmarketChecks({ d, dates, ev, waitFor, send, setRewrite, apiResponses });
  // ---------------------------------------------------------------- 我的持仓：录入 → 诊断 → 删除
  if (inGroup('h')) await holdingsChecks({ d, dates, ev, waitFor, send, setRewrite, apiResponses });
  // ---------------------------------------------------------------- 研究助手侧栏（S2）：替身后端离线重放；隐私硬约束断言浏览器实际发出的请求体
  if (inGroup('s')) await assistantChecks({ d, ev, waitFor, send, setRewrite, askLog, expect5xx, ccLog });
  if (!inGroup('legacy')) finish();

  // 2. 委托表行数 = 正式日报 10 万档委托数（V2 默认进入盘前作战室，这里先切到工作台）
  await ev(`document.querySelector('[data-testid="nav-cockpit"]').click(), true`);
  await waitFor(`document.querySelector('[data-testid="orders-next-open"] tbody')?.children.length === ${formal.tiers.aum_1e5.orders_next_open.length}`);
  const nOrders = await ev(`document.querySelector('[data-testid="orders-next-open"] tbody').children.length`);
  const want = formal.tiers.aum_1e5.orders_next_open.length;
  check('2. 委托表行数 = 正式日报 10 万档委托数', nOrders === want, `${nOrders} vs ${want}`);

  // 3. 事后 IC 摘要 = /api/forward_ic
  await waitFor(`document.querySelector('[data-testid="ic-summary"]')`);
  const icText = await text('[data-testid="ic-summary"]');
  check('3. 事后 IC 摘要与接口一致', icText?.includes(ic.mean_ic.toFixed(3)) && icText.includes(`已到期 ${ic.n_dates} 个`), icText);

  // 4. 推演沙盒：科创板加一档，股数合法、现金按成交额 + 费用减少
  const rules = await api('/rules/execution');
  await clickText('100 万元档');
  await sleep(600);
  await clickText('开启反事实推演沙盒');
  await waitFor(`document.querySelector('[data-testid="sandbox-panel"]')`);
  const sb = await ev(`(async () => {
    const btn = [...document.querySelectorAll('[data-testid^="step-up-"]')].find(b => /step-up-68[89]/.test(b.dataset.testid)) || document.querySelector('[data-testid^="step-up-"]');
    const t = btn.dataset.testid.replace('step-up-', '');
    const num = (s) => Number(String(s).replace(/[^0-9.-]/g, ''));
    const sharesOf = () => num(document.querySelector('[data-testid="shares-' + t + '"]').childNodes[0].textContent);
    const cash = () => num(document.querySelector('[data-testid="sandbox-cash-after"]').innerText);
    const s0 = sharesOf(), c0 = cash();
    btn.click();
    await new Promise(r => setTimeout(r, 300));
    const row = document.querySelector('[data-testid="shares-' + t + '"]').closest('tr');
    const price = num(row.children[5].innerText);   // 0 推演 1 方向 2 代码 3 板块 4 股数 5 参考价
    return { t, s0, s1: sharesOf(), c0, c1: cash(), price };
  })()`);
  if (!sb?.t) {
    // 这一天没有可推演的委托（例如正式日报当天 0 笔开盘委托）：如实判 FAIL，不让脚本崩掉、后面的检查照常跑
    check('4. 推演沙盒：加一档后股数合法、现金按成交额 + 费用减少', false, '沙盒里没有可推演的委托（当天正式日报没有开盘委托）');
  } else {
  const lot = sb.t.startsWith('688') || sb.t.startsWith('689') ? rules.lot.STAR : rules.lot.MAIN;
  const legal = sb.s1 >= lot.min && (sb.s1 - lot.min) % lot.step === 0;
  const dShares = sb.s1 - sb.s0;
  const gross = dShares * sb.price;
  check('4a. 沙盒加一档后股数符合最小申报单位', legal && dShares > 0, JSON.stringify(sb));
  check('4b. 沙盒现金减少 ≈ 新增成交额（误差 < 成交额 0.2% + 1 元，含佣金与过户费）', sb.c0 - sb.c1 >= gross - 1 && sb.c0 - sb.c1 <= gross * 1.002 + 1, `${sb.c0 - sb.c1} vs ${gross}`);
  }

  // 5. 拓扑页：漏斗数量 = /api/funnel
  await clickText('全景沙盘与拓扑');
  await waitFor(`document.querySelector('[data-testid="funnel-F1"]')`);
  const f1 = await text('[data-testid="funnel-F1"]');
  const f7 = await text('[data-testid="funnel-F7"]');
  const by = Object.fromEntries(funnel.layers.map((l) => [l.layer, l.n]));
  check('5. 漏斗 F1 / F7 数量与接口一致', Number(f1?.replace(/,/g, '')) === by.F1 && (!by.F7 || Number(f7?.replace(/,/g, '')) === by.F7), `${f1} / ${f7}`);

  // 6. 个股页：声明核验溯源的证据编号和结论来自 /api/claim
  await clickText('个股深度透视');
  await waitFor(`[...document.querySelectorAll('span,div')].some(x => /^A1:c\\d+$/.test(x.innerText?.trim()))`);
  const ref = await ev(`(() => { const el = [...document.querySelectorAll('span,div')].find(x => /^A1:c\\d+$/.test(x.innerText?.trim())); el.click(); return el.innerText.trim(); })()`);
  await waitFor(`document.querySelector('[data-testid="claim-trace"]')?.innerText.includes('运行文件')`);
  const traceText = await text('[data-testid="claim-trace"]');
  const ticker = await ev(`(document.body.innerText.match(/\\d{6}\\.(SH|SZ|BJ)/) || [])[0]`);
  let traceApi = null;
  try { traceApi = await api(`/claim/${d}/${ticker}/${ref}`); } catch (e) { traceApi = null; }
  const eid = traceApi?.cited?.[0]?.ref?.evidence_id;
  check('6. 溯源面板显示的证据编号与校验结论来自接口', traceApi && traceText.includes(traceApi.check_now.status) && (!eid || traceText.includes(eid)), `${ticker} ${ref} ${eid ?? '(无直接证据)'}`);
  check('6b. 溯源面板不再出现前端拼的示意代码', !/def verify_|tushare_ast_v2|SELECT title/.test(traceText));

  // 7. 历史日期：红队基准跑输率与接口一致
  await clickText('核心投研工作台');
  await ev(`(() => { const s = document.querySelector('select'); const set = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set; set.call(s, ${JSON.stringify(dates.runs[0])}); s.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
  await waitFor(`document.querySelector('[data-testid="redteam-v2"]')?.innerText.includes('%') && !document.querySelector('[data-testid="redteam-v2"]').innerText.includes('…')`);
  const v2 = await text('[data-testid="redteam-v2"]');
  const base = rtV2Hist.by_group.excess_pool.base_rate;
  check('7. 历史日红队 v2 的基准跑输率与接口一致', base === null ? v2.includes('—') : v2.includes(`${Math.round(base * 100)}%`), v2);

  // 8. 命令执行台：任意命令被拒绝，白名单任务真实执行并返回退出码
  const lr = await ev(`(async () => {
    const bad = await fetch('/api/live_run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ command: 'echo pwned' }) });
    const inj = await fetch('/api/live_run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ task: 'research_ticker', date: '2026-10-23', ticker: "600519.SH'; rm -rf ~" }) });
    const ok = await fetch('/api/live_run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ task: 'catalog_scan' }) });
    return { bad: bad.status, inj: inj.status, ok: ok.status, body: await ok.text() };
  })()`);
  check('8a. 任意命令与注入参数被拒绝', lr.bad === 400 && lr.inj === 400, `${lr.bad} / ${lr.inj}`);
  check('8b. 白名单任务真实执行并返回退出码 0', lr.ok === 200 && /\[exit:0\]/.test(lr.body) && lr.body.includes('files:'), lr.body.slice(-120).replace(/\n/g, ' '));

  // 10. 模拟账户与交割单：数字与 /api/ledger 一致、会计恒等式在页面上成立、红涨绿跌、日历与曲线联动、切换账本、K 线买卖点
  const acc = 't052_W6_100000';
  const L = await api(`/ledger/${acc}`);
  const lastDay = L.daily[L.daily.length - 1];
  await ev(`document.querySelector('[data-testid="nav-brokerage"]').click(), true`);
  await waitFor(`document.querySelector('[data-testid="hdr-cash"]')?.innerText.includes('¥')`);
  const yuanOf = (s) => Number(String(s).replace(/[^0-9.]/g, '')) * (/[−-]/.test(String(s)) ? -1 : 1);
  const hdr = await ev(`({ eq: document.querySelector('[data-testid="hdr-equity"]').innerText, cash: document.querySelector('[data-testid="hdr-cash"]').innerText,
    mv: document.querySelector('[data-testid="hdr-mv"]').innerText, pnl: document.querySelector('[data-testid="hdr-total-pnl"]').innerText,
    pnlCls: document.querySelector('[data-testid="hdr-total-pnl"]').className, un: document.querySelector('[data-testid="hdr-unrealized"]').innerText,
    unCls: document.querySelector('[data-testid="hdr-unrealized"]').className, checks: document.querySelector('[data-testid="checks"]')?.innerText })`);
  check('10a. 账户总资产与接口一致（精确到分）', Math.abs(yuanOf(hdr.eq) - lastDay.equity) < 0.006, `${hdr.eq} vs ${lastDay.equity.toFixed(2)}`);
  check('10b. 页面上 总资产 = 可用现金 + 持仓市值（误差 ≤ 1 分）', Math.abs(yuanOf(hdr.cash) + yuanOf(hdr.mv) - yuanOf(hdr.eq)) <= 0.011, `${hdr.cash} + ${hdr.mv} = ${hdr.eq}`);
  check('10c. 红涨绿跌：盈利红色、亏损绿色',
    (lastDay.equity > L.meta.aum ? /rose/.test(hdr.pnlCls) : /emerald/.test(hdr.pnlCls)) && (lastDay.unrealized < 0 ? /emerald/.test(hdr.unCls) : /rose/.test(hdr.unCls)),
    `总盈亏 ${hdr.pnl}（${hdr.pnlCls.match(/text-\w+-\d+/)?.[0]}）· 浮盈 ${hdr.un}（${hdr.unCls.match(/text-\w+-\d+/)?.[0]}）`);
  check('10d. 会计核对结果显示为通过', L.meta.checks.passed && /会计核对通过/.test(hdr.checks || ''));

  // 日历点击 → 持仓回放
  const pick = L.daily.filter((r) => r.n_trades > 0).slice(-3)[0];
  const pd = pick.date.slice(0, 10);
  await ev(`(() => { const b = [...document.querySelectorAll('[data-testid="pnl-calendar"] button')].find(x => x.innerText.trim() === ${JSON.stringify(pd.slice(0, 7))}); b && b.click(); return true; })()`);
  await waitFor(`document.querySelector('[data-testid="cal-${pd}"]')`);
  const cellPnl = await ev(`Number(document.querySelector('[data-testid="cal-${pd}"]').dataset.pnl)`);
  await ev(`document.querySelector('[data-testid="cal-${pd}"]').click(), true`);
  await waitFor(`document.querySelector('[data-testid="positions-date"]')?.innerText.startsWith(${JSON.stringify(pd)})`);
  const posApi = await api(`/ledger/${acc}/positions?date=${pd}`);
  // 日期标签先于持仓行更新：等行数稳定再数（原来立刻数，偶尔数到 0 行；断言本身不变）
  await waitFor(`document.querySelectorAll('[data-testid^="hold-"]').length === ${posApi.positions.length}`, 8000);
  const nRows = await ev(`document.querySelectorAll('[data-testid^="hold-"]').length`);
  check('10e. 日历格子的当日盈亏 = 接口 daily_pnl', Math.abs(cellPnl - pick.daily_pnl) < 1e-6, `${pd}: ${cellPnl.toFixed(2)}`);
  check('10f. 点击日历后持仓表回放到那一天（行数与接口一致）', nRows === posApi.positions.length, `${nRows} 行`);
  const mvSum = posApi.positions.reduce((s, p) => s + p.shares * p.close, 0);
  check('10g. 回放日：现金 + Σ 股数 × 收盘价 = 总资产', Math.abs(posApi.day.cash + mvSum - posApi.day.equity) < 0.01, `${posApi.day.cash.toFixed(2)} + ${mvSum.toFixed(2)} = ${posApi.day.equity.toFixed(2)}`);

  // 资金曲线点击某一天 → 持仓日期跟着变（用真实鼠标事件点在画布上）
  const ci = Math.floor(L.daily.length * 0.4);
  const cd = L.daily[ci].date.slice(0, 10);
  const box = await ev(`(() => { const c = document.querySelector('[data-testid="equity-curve"] canvas'); c.scrollIntoView({ block: 'center' }); const r = c.getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; })()`);
  await sleep(300);
  const box2 = await ev(`(() => { const r = document.querySelector('[data-testid="equity-curve"] canvas').getBoundingClientRect(); return { x: r.left, y: r.top, w: r.width, h: r.height }; })()`);
  const px = box2.x + 70 + ((ci + 0.5) * (box2.w - 90)) / L.daily.length;
  const py = box2.y + 30 + box2.h * 0.25;
  for (const type of ['mouseMoved', 'mousePressed', 'mouseReleased']) {
    await send('Input.dispatchMouseEvent', { type, x: px, y: py, button: 'left', clickCount: 1 });
  }
  const curveOk = await waitFor(`document.querySelector('[data-testid="positions-date"]')?.innerText.startsWith(${JSON.stringify(cd)})`, 5000);
  check('10h. 点击资金曲线上的某一天，持仓表联动回放', curveOk, `${cd} → ${await text('[data-testid="positions-date"]')}`);

  // K 线买卖点
  const shownDate = (await text('[data-testid="positions-date"]')).slice(0, 10);
  const held = (await api(`/ledger/${acc}/positions?date=${shownDate}`)).positions[0]?.ticker;   // 当前显示的那一天的第一只持仓
  if (held) {
    await ev(`document.querySelector('[data-testid="hold-${held}"]')?.click(), true`);
    const sameDay = await waitFor(`document.querySelector('[data-testid="replay-trades"]')`, 8000);
    const tk = await api(`/ledger/${acc}/ticker/${held}`);
    await waitFor(`document.querySelector('[data-testid="replay-trades"]')?.innerText.includes('成交（${tk.trades.length} 笔）')`, 8000);   // 等成交列表渲染完（原来偶尔读到半成品）
    const rtText = await text('[data-testid="replay-trades"]');
    check('10i. K 线复盘列出这只股票的全部 B / S 成交', sameDay && rtText.includes(`成交（${tk.trades.length} 笔）`) && /B 买入/.test(rtText), `${held} ${tk.trades.length} 笔`);
    await ev(`document.querySelector('[data-testid="replay-modal"]').parentElement.click(), true`);
  }

  // 切换账本：影子账本只有权重；正式账户是建仓预览
  const setAcc = (v) => ev(`(() => { const s = document.querySelector('[data-testid="account-select"]'); Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, ${JSON.stringify(v)}); s.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
  await setAcc('shadow_ens_native_20d__all_boards');
  const shadowOk = await waitFor(`document.querySelector('[data-testid="positions-panel"]')?.innerText.includes('按目标权重记账')`);
  await setAcc('formal_aum_1e5');
  const formalOk = await waitFor(`document.querySelector('[data-testid="formal-preview"]')?.innerText.includes('建仓预览')`);
  check('10j. 切换账本：影子账本显示权重口径、正式账户显示建仓预览', shadowOk && formalOk);

  // 11. 每一页的图表都真正画出来（画布上有非背景像素）。echarts-for-react 3.0.6 在 React 19 下首次挂载是空白，已换成自己的封装
  const painted = `(() => [...document.querySelectorAll('main canvas')].map(c => { try { const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 0; i < d.length; i += 64) if (d[i + 3] > 0) n++; return n; } catch { return -1; } }))()`;
  const pages = [['nav-stock_terminal', '个股 K 线'], ['nav-research_reader', '研报页 · T-052 网格', 'T-052 模拟盘网格成果'], ['nav-research_reader', '研报页 · 影子账本', '前瞻影子账本'],
    ['nav-data_observatory', '数据资产树状图'], ['nav-cockpit', '工作台（事后 IC）']];
  for (const [nav, name, sub] of pages) {
    await ev(`document.querySelector('[data-testid="${nav}"]').click(), true`);
    if (sub) { await sleep(500); await clickText(sub); }
    await waitFor(`document.querySelectorAll('main canvas').length > 0`, 15000);
    await sleep(1500);
    const px = (await ev(painted)) || [];
    check(`11. ${name}：图表已绘制`, px.length > 0 && px.every((n) => n > 50), `${px.length} 张画布，像素 ${px.join('/')}`);
  }

  // 12. 研报页影子账本表 = /api/books（原来读不存在的顶层字段并兜底 “30 只”）。7 号把截面切到了最早的运行日，先切回最新运行日
  await ev(`(() => { const s = document.querySelector('select'); Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(s, ${JSON.stringify(d)}); s.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
  await waitFor(`document.querySelector('select')?.value === ${JSON.stringify(d)}`, 10000);
  await sleep(1500);
  const booksApi = await api(`/books/${d}`);
  const bk = Object.keys(booksApi.books || {});
  await ev(`document.querySelector('[data-testid="nav-research_reader"]').click(), true`);
  await sleep(500);
  await clickText('前瞻影子账本');
  await waitFor(`document.querySelector('[data-testid="book-nav-${bk[0]}"]') && document.querySelector('[data-testid="book-last-positions"]')?.innerText.match(/\\d/)`, 20000);
  const bt = await ev(`Object.fromEntries(${JSON.stringify(bk)}.map(k => { const q = (p) => document.querySelector('[data-testid="' + p + k + '"]')?.innerText ?? null; return [k, { nav: q('book-nav-'), bench: q('book-bench-'), cum: q('book-cum-'), ex: q('book-excess-'), topn: q('book-topn-') }]; }))`);
  const badBooks = bk.filter((k) => { const b = booksApi.books[k]; const r = bt[k]; return !r || !near(r.nav, b.nav?.final_net) || !near(r.bench, b.nav?.final_bench) || !near(r.cum, b.nav?.cum_return_net, 100) || !near(r.ex, b.nav?.ann_net_excess, 100) || !near(r.topn, b.config?.top_n); });
  const nav0 = await api(`/books/${d}/${encodeURIComponent(bk[0])}/nav`);
  const lastPos = await ev(`document.querySelector('[data-testid="book-last-positions"]')?.innerText ?? ''`);
  check('12. 研报页影子账本表：净值 / 基准 / 累计收益 / 年化超额 / 目标只数 = /api/books，选中账本的最新持仓 = nav 最后一行 n_positions', bk.length > 0 && badBooks.length === 0 && lastPos.includes(`最新持仓 ${nav0.slice(-1)[0]?.n_positions?.toLocaleString('zh-CN')} 只`),
    badBooks.length ? `不符：${badBooks.slice(0, 2).map((k) => `${k} ${JSON.stringify(bt[k])}`).join(' | ')}` : `${bk.length} 本 · ${bk[0]} 目标 ${bt[bk[0]].topn} · ${lastPos.split('（')[0]}`);

  // 13. 个股 K 线的窗口由所选截面决定：start = 截面 − 240 个自然日，end = 截面（原来写死从 2026-06-01 起、到最新一天）。
  //     这一轮里个股页在最新运行日（6 号）和最早运行日（7 号切换之后的 11 号）都打开过，两种截面都要对得上
  const shift = (x, n) => { const t = new Date(`${x}T00:00:00Z`); t.setUTCDate(t.getUTCDate() + n); return t.toISOString().slice(0, 10); };
  const kUrls = apiResponses.filter((r) => /\/api\/stock\/[^/]+\/prices/.test(r.url)).map((r) => decodeURIComponent(r.url.replace(/^https?:\/\/[^/]+/, '')));
  const kBad = kUrls.filter((u) => { const e = (u.match(/end=(\d{4}-\d{2}-\d{2})/) || [])[1]; const s = (u.match(/start=(\d{4}-\d{2}-\d{2})/) || [])[1]; return !e || !dates.runs.includes(e) || s !== shift(e, -240); });
  const ends = [...new Set(kUrls.map((u) => (u.match(/end=(\d{4}-\d{2}-\d{2})/) || [])[1]))];
  check('13. 个股 K 线请求的起止日期 = 所选截面往前 240 天 ～ 截面（不再写死起始日；换截面窗口跟着变）', kUrls.length > 0 && kBad.length === 0 && ends.includes(d),
    kBad.length ? `不符：${kBad.slice(0, 2).join(' | ')}` : `${kUrls.length} 次请求，截面 ${ends.join('、')}：例 ${kUrls[0]}`);

  // 14. 导出的执行单：各资金档的现金 / 目标只数来自接口，委托行 = 最小资金档里会下单的委托；不再出现写死的引擎版本、滑点、“一手（100股）”和档位说明
  await ev(`document.querySelector('[data-testid="hdr-export-briefing"]')?.click(), true`);
  await waitFor(`document.querySelector('[data-testid="br-markdown"]')?.textContent.includes('资金档位')`, 10000);
  const md = await ev(`document.querySelector('[data-testid="br-markdown"]')?.textContent ?? ''`);
  const brRows = await ev(`document.querySelectorAll('[data-testid="br-order-row"]').length`);
  const tiersSorted = Object.entries(formal.tiers).sort((x, y) => x[1].aum - y[1].aum);
  const t0 = tiersSorted[0][1];
  const nValid = t0.orders_next_open.filter((o) => ['可执行', '无参考价'].includes(expectExec(o))).length;
  const tierOk = tiersSorted.every(([, t]) => md.split('\n').some((l) => l.includes(`¥${Math.round(t.cash).toLocaleString('zh-CN')}`) && l.includes(`/ ${t.top_n.toLocaleString('zh-CN')} 只`)));
  check('14. 导出执行单：各档现金与目标只数 = /api/formal，委托行数 = 最小资金档会下单的委托数，没有写死的引擎版本 / 滑点 / 一手 100 股 / 档位说明',
    tierOk && brRows === nValid && !/v3\.5|滑点预估|一手（100股）|全市场配置|机构级分散|100000/.test(md),
    `委托行 ${brRows}（期望 ${nValid}）· 档位行 ${tierOk ? '一致' : '不符'}`);
  await ev(`document.querySelector('[data-testid="br-close"]')?.click(), true`);

  // 9. 运行时健康：没有未捕获异常、没有 5xx；控制台错误只允许“资源 404”（某些日期没有某类产物）
  const unexpected = consoleErrors.filter((x) => !/Failed to load resource|404/.test(x));
  check('9. 无未捕获异常、无 5xx、无非 404 的控制台错误', exceptions.length === 0 && badResponses.length === 0 && unexpected.length === 0,
    JSON.stringify({ exceptions: exceptions.slice(0, 2), badResponses: badResponses.slice(0, 3), unexpected: unexpected.slice(0, 2) }));

  ws.close();
  cleanup();
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} passed`);
  process.exit(failed.length ? 1 : 0);
}

main().catch((e) => {
  console.error('E2E fatal:', e);
  process.exit(1);
});
