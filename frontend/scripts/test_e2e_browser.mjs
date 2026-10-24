// 端到端巡检（Edge 无头浏览器 + CDP）：每一项都和后端接口的真实数值逐一核对，任何一项不符就失败（退出码 1）。
// 原版本只记录“按钮点到了没有、页面有没有报错”，功能结果从不断言。
// 用法：先启动后端（8780）和前端（5173），再 node scripts/test_e2e_browser.mjs
// 其他端口：QM_E2E_APP=http://127.0.0.1:5181 QM_E2E_CDP_PORT=9225 node scripts/test_e2e_browser.mjs（默认仍是 5173 / 9223）
// QM_E2E_ONLY=premarket 只跑 V 系列（V2 导航、盘前作战室 v0、占位页、工作台里 F1 改过的组件 V16–V18），供变异测试用；验收跑全套。
import { spawn } from 'child_process';
import fs from 'fs';
import path from 'path';
import os from 'os';

const EDGE_PATH = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const DEBUG_PORT = Number(process.env.QM_E2E_CDP_PORT || 9223);
const APP = (process.env.QM_E2E_APP || 'http://localhost:5173').replace(/\/$/, '');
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
  check('V2. 默认页 = 盘前作战室，标注 v0，截面 = 最新运行日', (await text('[data-testid="pm-v0-badge"]'))?.trim() === 'v0' && (await text('[data-testid="pm-date"]')) === d);

  // V3–V5 市场态势横幅 = /api/market 的字段
  const names = Object.keys(market.trend || {});
  await waitFor(`document.querySelector('[data-testid="regime-close-${names[0]}"]')`);
  const reg = await ev(`(() => { const q = (id) => document.querySelector('[data-testid="' + id + '"]')?.innerText ?? null; const o = { idx: {} };
    const k = (id) => document.querySelector('[data-testid="' + id + '"]')?.className ?? '';
    for (const n of ${JSON.stringify(names)}) o.idx[n] = { close: q('regime-close-' + n), ma20: q('regime-ma20-' + n), ma60: q('regime-ma60-' + n), ma20Cls: k('regime-ma20-' + n), ma60Cls: k('regime-ma60-' + n) };
    o.cls = { rs20: k('regime-rs20'), rs60: k('regime-rs60'), margin5d: k('regime-margin-5d') };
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
  const toneBad2 = [['rs20', st0.csi2000_vs_hs300_rs20], ['rs60', st0.csi2000_vs_hs300_rs60], ['margin5d', mg0.chg_5d]].filter(([key, val]) => toneOf(reg.cls[key]) !== sgn(val)).map(([key]) => key);
  check('V3b. 态势横幅配色：相对 MA20 / MA60、风格强弱、两融 5 日变化按正负红涨绿跌', names.length > 0 && toneBad.length === 0 && toneBad2.length === 0,
    toneBad.length || toneBad2.length ? `不符：${[...toneBad, ...toneBad2].join('、')}` : `${names[0]} 相对 MA20 ${reg.idx[names[0]].ma20}（${toneOf(reg.idx[names[0]].ma20Cls) < 0 ? '绿' : toneOf(reg.idx[names[0]].ma20Cls) > 0 ? '红' : '中性'}）`);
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
      // 可执行性：参考价缺失 → “无参考价”；有参考价但 est_shares = 0 → “买不起”；否则 “可执行”
      const label = !Number.isFinite(o?.ref_close) ? '无参考价' : o?.est_shares === 0 ? '买不起' : '可执行';
      return !o || Number(r.shares.replace(/,/g, '')) !== o.est_shares || !near(r.ref, o.ref_close) || !near(r.value, o.est_value) || !r.skip.includes(label);
    });
    const nz = want.filter((o) => o.est_shares === 0 && Number.isFinite(o.ref_close)).length;
    const buySum = want.filter((o) => o.side === 'buy').reduce((s, o) => s + o.est_value, 0);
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
  const miss = apiResponses.filter((r) => r.status === 404).map((r) => r.url.replace(/^https?:\/\/[^/]+/, ''));
  const premarketEps = [...new Set(apiResponses.map((r) => r.url.replace(/^https?:\/\/[^/]+\/api\//, '').split(/[/?]/)[0]))].sort();
  check('V13b. 最新运行日：页面只请求现有接口，没有 404', miss.length === 0 && apiResponses.length > 0,
    miss.length ? `404：${miss.slice(0, 4).join('、')}` : `${apiResponses.length} 个请求，接口：${premarketEps.join(' ')}`);

  // V14 占位页：如实写明在等什么；除日期、任务编号（如 D2）和路径里的 “v2” 外不出现任何数字；没有表格或图
  for (const [k, must] of [['postmarket', '待后端 D2 完成'], ['holdings', '待后端持仓接口完成'], ['arena', '待赛马竞技场接口完成']]) {
    await ev(`document.querySelector('[data-testid="nav-${k}"]').click(), true`);
    await waitFor(`document.querySelector('[data-testid="placeholder-${k}"]')`, 8000);
    const ph = await ev(`(() => { const el = document.querySelector('[data-testid="placeholder-${k}"]'); return { t: el.innerText, tables: el.querySelectorAll('table, canvas').length }; })()`);
    const stripped = ph.t.replace(/\d{4}-\d{2}-\d{2}/g, '').replace(/\b[A-Z]\d{1,2}\b/g, '').replace(/\b[vV]2\b/g, '');
    const digits = stripped.match(/.{0,8}\d.{0,8}/g);
    check(`V14 ${k}. 占位页写明“${must}”，没有任何示意数字、表格或图`, ph.t.includes(must) && !digits && ph.tables === 0, digits ? `出现数字：${digits.slice(0, 3).join(' | ')}` : '除任务编号与 v2 外没有数字');
  }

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
  const mb = await ev(`(() => { const q = (id) => document.querySelector('[data-testid="' + id + '"]'); return { up: q('mb-up-share')?.innerText, upCls: q('mb-up-share')?.className, m5: q('mb-margin-5d')?.innerText, m5Cls: q('mb-margin-5d')?.className }; })()`);
  const upOk = near(mb.up, br.up_share, 100) && toneOf(mb.upCls) === (Number.isFinite(br.up_share) ? sgn(br.up_share - 0.5) : 0);
  const m5Ok = near(mb.m5, mg.chg_5d, 100) && toneOf(mb.m5Cls) === sgn(mg.chg_5d);
  check('V18. 工作台晴雨表：今日上涨占比与两融 5 日变动的数值 = /api/market，配色按正负（不再固定绿 / 固定红）', upOk && m5Ok,
    `上涨 ${mb.up}（${toneOf(mb.upCls) > 0 ? '红' : toneOf(mb.upCls) < 0 ? '绿' : '中性'}，接口 ${br.up_share}）· 两融 5 日 ${mb.m5}（${toneOf(mb.m5Cls) > 0 ? '红' : toneOf(mb.m5Cls) < 0 ? '绿' : '中性'}，接口 ${mg.chg_5d}）`);
}

async function main() {
  if (!fs.existsSync(EDGE_PATH)) throw new Error(`Edge not found at ${EDGE_PATH}`);
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'edge-e2e-'));
  const edge = spawn(
    EDGE_PATH,
    ['--headless=new', `--remote-debugging-port=${DEBUG_PORT}`, '--window-size=1600,1000', '--disable-gpu', '--no-first-run', `--user-data-dir=${profile}`, 'about:blank'],
    { stdio: 'ignore' }
  );
  const cleanup = () => {
    try { edge.kill(); } catch {}
    try { fs.rmSync(profile, { recursive: true, force: true }); } catch {}
  };
  process.on('exit', cleanup);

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
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? rej(m.error) : res(m.result);
    } else if (m.method === 'Runtime.exceptionThrown') {
      exceptions.push(m.params.exceptionDetails?.exception?.description || m.params.exceptionDetails?.text);
    } else if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') {
      consoleErrors.push((m.params.args || []).map((a) => a.value || a.description || '').join(' '));
    } else if (m.method === 'Network.responseReceived') {
      const r = m.params.response;
      if (r.url.includes('/api/') && r.status >= 500) badResponses.push(`${r.status} ${r.url}`);
      if (/^https?:\/\/[^/]+\/api\//.test(r.url)) apiResponses.push({ status: r.status, url: r.url }); // 只算接口请求，不算 /src/api/*.ts 模块
    }
  };
  const send = (method, params = {}) => new Promise((res, rej) => { const i = id++; pending.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params })); });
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

  // ---------------------------------------------------------------- V2：导航分区、盘前作战室 v0、占位页、缺数据日期
  await premarketChecks({ d, dates, formal, ev, waitFor, text, apiResponses });
  await cockpitV2Checks({ d, dates, formal, ev, waitFor });
  if (process.env.QM_E2E_ONLY === 'premarket') {
    // 只跑 V 系列（用于变异测试：改坏页面后确认这些断言会失败）；正式验收必须跑全套
    const unexpected = consoleErrors.filter((x) => !/Failed to load resource|404/.test(x));
    check('9. 无未捕获异常、无 5xx、无非 404 的控制台错误', exceptions.length === 0 && badResponses.length === 0 && unexpected.length === 0,
      JSON.stringify({ exceptions: exceptions.slice(0, 2), badResponses: badResponses.slice(0, 3), unexpected: unexpected.slice(0, 2) }));
    ws.close();
    cleanup();
    const failedOnly = results.filter((r) => !r.ok);
    console.log(`\n[只跑 V 系列] ${results.length - failedOnly.length}/${results.length} passed`);
    process.exit(failedOnly.length ? 1 : 0);
  }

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
  const lot = sb.t.startsWith('688') || sb.t.startsWith('689') ? rules.lot.STAR : rules.lot.MAIN;
  const legal = sb.s1 >= lot.min && (sb.s1 - lot.min) % lot.step === 0;
  const dShares = sb.s1 - sb.s0;
  const gross = dShares * sb.price;
  check('4a. 沙盒加一档后股数符合最小申报单位', legal && dShares > 0, JSON.stringify(sb));
  check('4b. 沙盒现金减少 ≈ 新增成交额（误差 < 成交额 0.2% + 1 元，含佣金与过户费）', sb.c0 - sb.c1 >= gross - 1 && sb.c0 - sb.c1 <= gross * 1.002 + 1, `${sb.c0 - sb.c1} vs ${gross}`);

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
