// 接口契约与数值合理性测试（经 5173 的代理调用 8780）。每项都有断言，任何一项不通过就退出码 1。
// 原版本只打印状态码和字段，从不判定。
// 用法：node scripts/test_runtime_audit.mjs（其他端口：QM_E2E_APP=http://127.0.0.1:5181 node scripts/test_runtime_audit.mjs）
const API = (process.env.QM_E2E_APP || 'http://localhost:5173').replace(/\/$/, '') + '/api';
const results = [];
const check = (name, ok, detail = '') => {
  results.push(ok);
  console.log(`${ok ? '  PASS' : '  FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
};
const get = async (p) => {
  const r = await fetch(API + p);
  return { status: r.status, body: r.headers.get('content-type')?.includes('json') ? await r.json() : await r.text() };
};
const finite = (x) => typeof x === 'number' && Number.isFinite(x);

const h = await get('/health');
check('health ok', h.status === 200 && h.body.ok === true && /^\d{4}-\d{2}-\d{2}$/.test(h.body.latest_run), JSON.stringify(h.body));
const d = h.body.latest_run;
const dates = (await get('/dates')).body;
check('dates 有序且包含 latest_run', dates.runs.includes(d) && [...dates.runs].sort().join() === dates.runs.join());

const f = await get(`/formal/${d}`);
check('formal 三档齐全', f.status === 200 && ['aum_1e5', 'aum_1e6', 'aum_1e7'].every((k) => f.body.tiers?.[k]));
for (const [k, t] of Object.entries(f.body.tiers || {})) {
  const bad = t.orders_next_open.filter((o) => !(o.est_shares >= 0) || Math.abs(o.est_shares * o.ref_close - o.est_value) > 0.01);
  check(`formal ${k}: 股数 × 参考价 = 金额，股数 ≥ 0`, bad.length === 0, `${t.orders_next_open.length} 笔`);
  const spend = t.orders_next_open.filter((o) => o.side === 'buy').reduce((s, o) => s + o.est_value, 0);
  check(`formal ${k}: 买入金额不超过现金`, spend <= t.cash + 1e-6, `${spend.toFixed(0)} ≤ ${t.cash}`);
}

const sc = await get(`/scores/${d}?model=ens_20d&top=50`);
check('scores 按 ENS 降序、rank 从 1 开始', sc.body.every((x, i) => x.rank === i + 1 && (i === 0 || sc.body[i - 1].ENS >= x.ENS)));
const one = await get(`/scores/${d}?model=ens_20d&ticker=${sc.body[10].ticker}`);
check('scores?ticker= 返回同一只与正确排名', one.body.length === 1 && one.body[0].rank === 11);

const c = await get(`/consensus/${d}?ticker=${sc.body[0].ticker}`);
const pcts = ['xgb_pct', 'cat_pct', 'tabm_pct', 'seqfusion_pct', 'ENS_pct'].map((k) => c.body.row?.[k]);
check('consensus 百分位在 [0,100]', pcts.every((v) => finite(v) && v >= 0 && v <= 100), pcts.map((v) => v?.toFixed(1)).join(' '));

const runs = dates.runs;
const fw = await get(`/forward/${runs[0]}?source=f3top&top=20&horizons=1,5`);
const okRows = fw.body.rows.filter((r) => r.status === 'filled');
check('forward: T+1 入场日晚于信号日', fw.body.meta.entry_date > runs[0]);
check('forward: 单日收益在 ±35% 内', okRows.every((r) => finite(r.ret_1) && Math.abs(r.ret_1) < 0.35), `${okRows.length} 只成交`);
check('forward: 超额 = 收益 − 研究池等权', okRows.every((r) => Math.abs(r.excess_pool_1 - (r.ret_1 - fw.body.benchmarks['1'].pool_ew)) < 1e-12));
const fwLatest = await get(`/forward/${d}?source=f3top&top=5`);
check('forward: 最新日没有未来收益', fwLatest.body.rows.every((r) => r.ret_1 === null));

const rt = await get(`/redteam/${runs[0]}?source=f4&horizon=5&version=v2`);
const g = rt.body.by_group?.excess_pool;
check('redteam: 给出标记组和未标记组（基准跑输率）', rt.status === 200 && g && 'base_rate' in g && 'lift' in g);
check('redteam: 缺少的规则输入如实列出', Array.isArray(rt.body.missing_inputs));

const fn = await get(`/funnel/${d}`);
const L = Object.fromEntries(fn.body.layers.map((l) => [l.layer, l.n]));
check('funnel: F1 ≥ F2 > 0，F7 = 各状态之和', L.F1 >= L.F2 && L.F2 > 0 &&
  (!L.F7 || fn.body.layers.find((l) => l.layer === 'F7').n === Object.entries(fn.body.layers.find((l) => l.layer === 'F7').detail).filter(([k]) => !['每案例平均', '已核实比例'].includes(k)).reduce((s, [, v]) => s + v, 0)));

const ic = await get('/forward_ic?horizon=5');
check('forward_ic: IC 在 [-1,1]，未到期的为 null', ic.body.rows.every((r) => r.ic === null || (finite(r.ic) && Math.abs(r.ic) <= 1)), `mean ${ic.body.mean_ic?.toFixed(3)}`);

const cases = (await get(`/research/${d}`)).body.cases || [];
const rt0 = cases[0]?.ticker;
const claims = rt0 ? (await get(`/research/${d}/${rt0}`)).body.claims || [] : [];
if (claims.length) {
  const tr = await get(`/claim/${d}/${rt0}/${claims[0].ref}`);
  check('claim: 溯源返回同一条声明与同一结论', tr.status === 200 && tr.body.claim.text === claims[0].text && tr.body.check_at_run.status === claims[0].check);
} else {
  console.log('  SKIP  claim（这只股票当天没有研究）');
}

const bad = await get('/forward/2026-10-23?tickers=$(id)');
check('输入校验：非法股票代码 400', bad.status === 400);
const miss = runs.find((x) => x < '2026-10-14');
if (miss) check('早期运行日缺少的产物返回 404 而不是 500', [404, 200].includes((await get(`/bypass/${miss}`)).status));

// 模拟账户账本
const accs = (await get('/ledger/accounts')).body;
check('ledger: 三类账户都在（T-052 / 正式 / 影子）', ['t052', 'formal', 'shadow'].every((k) => accs.some((a) => a.kind === k)), `${accs.length} 个账户`);
check('ledger: T-052 与正式账户会计核对全部通过', accs.filter((a) => a.kind !== 'shadow').every((a) => a.checks_passed === true));
for (const a of accs.filter((x) => x.kind === 't052')) {
  const L = (await get(`/ledger/${a.account}`)).body;
  const last = L.daily[L.daily.length - 1];
  const ok = L.daily.every((r) => Math.abs(r.cash + r.market_value - r.equity) < 0.01 &&
    Math.abs(r.equity - L.meta.aum - r.realized_cum - r.unrealized - r.dividends_cum) < 0.01);
  check(`ledger ${a.account}: 每天 总资产 = 现金 + 市值 = 本金 + 已实现 + 未实现 + 分红`, ok, `末日 ${last.equity.toFixed(2)}`);
  check(`ledger ${a.account}: 与 T-052 存档净值逐日一致`, L.meta.checks.t052_nav_reproduced_max_abs < 0.01);
}
const tr = (await get('/ledger/t052_W6_100000/trades')).body.trades;
check('ledger: 佣金 ≥ 5 元、印花税只在卖出、过户费 0.001%',
  tr.every((t) => t.commission >= 5 - 1e-9 && Math.abs(t.transfer - t.gross * 1e-5) < 1e-6 && (t.side === 'buy' ? t.stamp === 0 : Math.abs(t.stamp - t.gross * 5e-4) < 1e-6)), `${tr.length} 笔`);
const badAcc = await get('/ledger/..%2Fetc');
check('ledger: 非法账户名被拒绝', [400, 404].includes(badAcc.status));

// ---------------------------------------------------------------- S2 研究助手：前端用到的字段与后端响应对得上；拒绝原因的分类
// 只有替身后端（frontend/scripts/assistant_mock_backend.py，GET /api/__mock__/assistant/info 返回 mock: true）上才 POST 能到达模型的提问；
// 真实后端上只发到达模型之前就会被拒绝的请求（缺请求头、字段类型错、隐私拦截），一次模型调用都不会发。
const AS = await import('../src/api/assistant.ts');
const post = async (p, body, headers = { 'X-QM-Local': '1', 'Content-Type': 'application/json' }) => {
  const r = await fetch(API + p, { method: 'POST', headers, body: JSON.stringify(body) });
  return { status: r.status, body: r.headers.get('content-type')?.includes('json') ? await r.json() : await r.text() };
};
const near6 = (a, b) => finite(a) && finite(b) && Math.abs(a - b) <= 2e-6;
const bud = await get('/v2/assistant/budget');
if (bud.status === 404) {
  console.log('  SKIP  助手（这个后端没有 /api/v2/assistant）');
} else {
  const B = bud.body;
  check('assistant budget: 前端用到的字段都在且是数', bud.status === 200 && AS.BUDGET_FIELDS.every((k) => k in B) && ['spent_rmb', 'daily_rmb', 'per_request_rmb', 'remaining_rmb', 'worst_call_rmb', 'usable_rmb', 'per_request_max_rmb', 'n_llm_calls'].every((k) => finite(B[k])),
    AS.BUDGET_FIELDS.filter((k) => !(k in B)).join(',') || `已用 ${B.spent_rmb} / ${B.daily_rmb}`);
  check('assistant budget: 剩余 = max(日上限 − 已用, 0)，可用 = max(剩余 − 一次最坏调用, 0)，单次上界 = 单次上限 + 一次最坏调用',
    near6(B.remaining_rmb, Math.max(B.daily_rmb - B.spent_rmb, 0)) && near6(B.usable_rmb, Math.max(B.remaining_rmb - B.worst_call_rmb, 0)) && near6(B.per_request_max_rmb, B.per_request_rmb + B.worst_call_rmb),
    `${B.remaining_rmb} · ${B.usable_rmb} · ${B.per_request_max_rmb}`);
  // U14：助手与持仓接口的响应（含错误）一律 Cache-Control: no-store（/ask 带持仓诊断时有股数与成本，/accounts 有本金）
  const cc = async (p, init) => (await fetch(API + p, init)).headers.get('cache-control') ?? '';
  const ccs = {
    budget: await cc('/v2/assistant/budget'),
    accounts: await cc('/v2/holdings/accounts'),
    ask403: await cc('/v2/assistant/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"question":"x"}' }),
    ask422: await cc('/v2/assistant/ask', { method: 'POST', headers: { 'X-QM-Local': '1', 'Content-Type': 'application/json' }, body: '{"question":1}' }),
    ask422v: await cc('/v2/assistant/ask', { method: 'POST', headers: { 'X-QM-Local': '1', 'Content-Type': 'application/json' }, body: '["x"]' }),
  };
  check('assistant / holdings 响应头：/budget、/holdings/accounts、/ask 的 403 / 422（字段与请求体校验）都是 Cache-Control: no-store',
    Object.values(ccs).every((v) => /\bno-store\b/.test(v)), JSON.stringify(ccs));
  const noHdr = await post('/v2/assistant/ask', { question: '大盘怎么样' }, { 'Content-Type': 'application/json' });
  check('assistant ask: 不带 X-QM-Local 的写请求 403，前端归为“本机写请求校验没有通过”', noHdr.status === 403 && AS.classifyAskError(noHdr.status, noHdr.body).kind === 'forbidden', `${noHdr.status}`);
  const badT = await post('/v2/assistant/ask', { question: '大盘怎么样', tickers: '600519.SH' });
  const eT = AS.classifyAskError(badT.status, badT.body);
  check('assistant ask: tickers 不是列表 → 422 输入不合格，原因照原样', badT.status === 422 && eT.kind === 'input' && eT.messages.some((m) => m.includes('股票代码字符串列表')), eT.messages.join('；'));
  const priv = await post('/v2/assistant/ask', AS.buildAskBody({ question: '我持有 1200 股宁德时代，成本 56.78 元，现在怎么办', tickers: [] }));
  const eP = AS.classifyAskError(priv.status, priv.body);
  check('assistant ask: 问题里写了自己的股数和成本 → 422 隐私拦截（没有发给模型），前端归为 privacy、原因逐条列出', priv.status === 422 && eP.kind === 'privacy' && eP.messages.length >= 2, eP.messages.join('；').slice(0, 160));
  const mock = await get('/__mock__/assistant/info');
  if (!(mock.status === 200 && mock.body?.mock === true)) {
    console.log('  SKIP  助手提问的响应结构（不是替身后端：不在真实后端上发会调用模型的提问）');
  } else {
    const fx = await post('/v2/assistant/ask', AS.buildAskBody({ question: '贵州茅台最近一期财报怎么样', tickers: ['600519.SH'], asOf: '2026-10-26' }));
    const R = fx.body;
    const missing = AS.ASK_RESPONSE_FIELDS.filter((k) => !(k in (R || {})));
    check('assistant ask（替身，夹具重放）: 200，前端用到的响应字段都在', fx.status === 200 && missing.length === 0, missing.join(',') || `status ${R.status}`);
    const allRows = [...(R.claims || []), ...(R.removed || [])];
    const rowMissing = allRows.filter((c) => AS.CLAIM_FIELDS.some((k) => !(k in c)));
    const vf = R.verification || {};
    const nSent = (R.removed || []).filter((c) => c.claim_type === 'answer_sentence').length;
    check('assistant ask（替身）: 每条声明都有前端用到的字段；verification 计数 = claims / removed 的条数',
      rowMissing.length === 0 && vf.n_passed === R.claims.length && vf.n_claims === allRows.length - nSent && vf.n_answer_sentences_removed === nSent && vf.n_failed === vf.n_claims - vf.n_passed,
      `${vf.n_claims} 条，通过 ${vf.n_passed}，删句 ${vf.n_answer_sentences_removed}`);
    check('assistant ask（替身）: tools_used 是工具名列表、as_of 是日期、cost_rmb 是非负数、budget 带完整字段',
      Array.isArray(R.tools_used) && R.tools_used.length > 0 && R.tools_used.every((x) => typeof x === 'string') && /^\d{4}-\d{2}-\d{2}$/.test(R.as_of) && finite(R.cost_rmb) && R.cost_rmb >= 0 && AS.BUDGET_FIELDS.every((k) => k in (R.budget || {})),
      `${R.tools_used.join(',')} @ ${R.as_of} · ¥${R.cost_rmb}`);
    const demo = (await post('/v2/assistant/ask', AS.buildAskBody({ question: '贵州茅台财报核验演示', tickers: ['600519.SH'], asOf: '2026-10-26' }))).body;
    const kinds = (demo.removed || []).map((c) => AS.claimBadge(c).kind);
    const bm = (demo.removed || []).find((c) => c.status === 'binding_mismatch');
    check('assistant ask（替身，核验演示）: removed 里有 binding_mismatch（带 binding 行与原因）和被删的声明 / 句子，徽章分类对得上',
      !!bm && Array.isArray(bm.binding) && bm.binding.length > 0 && bm.notes.length > 0 && kinds.includes('binding_mismatch') && kinds.includes('removed') && (demo.claims || []).every((c) => AS.claimBadge(c).kind === 'verified'),
      `removed：${(demo.removed || []).map((c) => `${c.local_id ?? '句'}:${c.status}`).join(' ')}`);
    const evs = demo.evidence_versions || {};
    const vItems = [...(evs.superseded || []), ...(evs.withheld || [])];
    check('assistant ask（替身，核验演示）: evidence_versions 里有被取代的首发预告；每条只有编号 / 公告日 / superseded_by / 原因、值都是字符串（不带数值）',
      (evs.superseded || []).length > 0 && Array.isArray(evs.withheld) && vItems.every((x) => Object.keys(x).every((k) => AS.VERSION_ITEM_FIELDS.includes(k)) && Object.values(x).every((y) => y === null || typeof y === 'string'))
        && (evs.superseded || []).every((x) => x.superseded_by && x.ann_date && x.reason),
      JSON.stringify(vItems).slice(0, 200));
    const after = await get('/__mock__/assistant/info');
    check('assistant（替身）: 整个契约测试期间没有任何外发请求', after.body?.outbound_calls === 0, JSON.stringify(after.body));
  }
}

const passed = results.filter(Boolean).length;
console.log(`\n${passed}/${results.length} passed`);
process.exit(passed === results.length ? 0 : 1);
