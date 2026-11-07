// 个人持仓账本与诊断接口 /api/v2/holdings/*（Beta 的 B1–B4，后端 quantmind/v2/api/holdings.py）。
// - 这些路由只在 V2 后端里；正在服务的生产后端（8780，qm-t035）没有它们，页面会如实说明。
// - 写请求必须带 X-QM-Local: 1、Content-Type: application/json（后端集中写防护 + 本模块的 JSON 校验）；
//   浏览器经 Vite 代理同源发出，Origin 是本机前端端口。
// - 账户在 URL 里用数字 id（后端接受 id 或名称），不把账户名放进地址栏 / 访问日志。
// - 持仓、成本、股数只在本机前端与本机后端之间传，不发给任何外部服务。
const BASE = '/api/v2/holdings';

export const BOARDS = ['MAIN', 'CHINEXT', 'STAR', 'BSE'] as const; // 后端 store.BOARDS（交易所板块代码）
export type Board = (typeof BOARDS)[number];

export interface FieldError {
  field?: string;
  msg: string;
  line?: number;
}

export class HoldingsError extends Error {
  status: number;
  errors: FieldError[];
  constructor(status: number, message: string, errors: FieldError[] = []) {
    super(message);
    this.status = status;
    this.errors = errors;
  }
}

/** 解析后端的错误体：422 → {detail: {errors: [...]}}；404 / 403 / 415 → {detail: "说明"}。 */
const parseError = async (r: Response): Promise<HoldingsError> => {
  let j: any = null;
  try {
    j = await r.json();
  } catch {
    /* 不是 JSON */
  }
  const d = j?.detail;
  const errors: FieldError[] = Array.isArray(d?.errors) ? d.errors : Array.isArray(j?.errors) ? j.errors : [];
  const msg = typeof d === 'string' ? d : errors.length ? errors.map((e) => `${e.field ?? ''}：${e.msg}`).join('；') : `${r.status} ${r.statusText}`;
  return new HoldingsError(r.status, msg, errors);
};

async function call<T>(method: 'GET' | 'POST' | 'PUT' | 'DELETE', path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method };
  if (method !== 'GET') {
    init.headers = { 'X-QM-Local': '1', 'Content-Type': 'application/json' };
    if (body !== undefined) init.body = JSON.stringify(body);
  }
  const r = await fetch(`${BASE}${path}`, init);
  if (!r.ok) throw await parseError(r);
  return (await r.json()) as T;
}

// ---------------------------------------------------------------------------- 类型（与后端返回字段一一对应）
export interface HoldingsMeta {
  schema_version: number;
  db_exists: boolean;
  db_version: number | null;
  note: string | null;
  styles: string[];
  csv_kinds: string[];
  rules_version: string | null;
  privacy: string;
}

export interface Account {
  id: number;
  name: string;
  style_preference: string;
  capital: number | null;
  boards: string[];
  note: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface Lot {
  id: number;
  account_id: number;
  ticker: string;
  buy_date: string;
  shares: number;
  price: number;
  fees: number;
  origin: string;
  rationale: string | null;
  tags: string[];
  note: string | null;
  warnings?: string[];
}

export interface Txn {
  id: number;
  account_id: number;
  ticker: string;
  type: 'buy' | 'sell' | 'dividend' | 'adjust' | string;
  trade_date: string;
  price: number | null;
  shares: number;
  fees: number;
  lot_id: number | null;
  note: string | null;
  warnings?: string[];
}

export interface Position {
  ticker: string;
  name: string;
  board: string;
  board_code: string;
  shares: number;
  sellable_today: number;
  sellable_next_session: number;
  bought_today: number;
  avg_cost: number | null;
  diluted_cost: number | null;
  cost_basis: number;
  close: number | null;
  close_date: string | null;
  stale_price: boolean;
  market_value: number | null;
  unrealized_pnl: number | null;
  unrealized_pct: number | null;
  dividends_since_open: number;
  total_return_incl_div: number | null;
  realized_pnl: number;
  open_date: string | null;
  holding_days: number | null;
  holding_trading_days: number | null;
  weight: number | null;
  weight_of_capital: number | null;
  corporate_actions: Record<string, unknown>[];
  notes: string[];
  rationales: { lot_id: number; buy_date: string; rationale: string | null; tags: string[] }[];
}

export interface Valuation {
  as_of: string;
  positions: Position[];
  closed: { ticker: string; realized_pnl: number; dividends_total: number }[];
  summary: {
    n_positions: number;
    market_value: number;
    cost_basis: number;
    unrealized_pnl: number;
    realized_pnl: number;
    dividends_since_open: number;
    dividends_total: number;
    capital: number | null;
    exposure_of_capital: number | null;
    missing_price: string[];
  };
  checks: { cashflow_identity_max_abs: number; identity: string; passed: boolean };
  account: Pick<Account, 'id' | 'name' | 'style_preference' | 'capital' | 'boards'>;
}

export interface PriceLevels {
  stop: number | null;
  take_profit: number | null;
  sell_zone_low: number | null;
  sell_zone_high: number | null;
  trailing_take_profit?: number | null;
  ma20?: number | null;
  ma60?: number | null;
  sources: Record<string, string>;
}

export interface SellEstimate {
  shares: number;
  price: number;
  gross: number;
  commission: number;
  transfer: number;
  slippage: number;
  stamp: number;
  dividend_tax: number;
  cost: number;
  net: number;
  slip_bp: number;
  note?: string;
}

export interface BuyEstimate {
  shares: number;
  price: number;
  gross: number;
  commission: number;
  transfer: number;
  slippage: number;
  stamp: number;
  cost: number;
  leftover_cash: number;
  slip_bp: number;
  lot: { min: number; step: number };
}

export interface Execution {
  sellable_today: number;
  sellable_next_session: number;
  next_session: string | null;
  last_bar: string | null;
  no_bar_today: boolean;
  limit_down_close: boolean;
  one_line_limit_down: boolean;
  down_limit: number | null;
  limit_source: string;
  fillable_today: boolean;
  notes: string[];
}

export interface SwapExpected {
  horizon: string;
  e_hold: number;
  e_cand: number;
  diff: number;
  diff_se: number;
  diff_lower: number;
  z: number;
  n_dates: number;
  first: string;
  last: string;
  evidence_id: string;
  label: string;
  caveats: string[];
}

export interface Swap {
  candidate: string;
  candidate_name: string;
  candidate_pct: number;
  hold_pct: number;
  vol_bucket: number | null;
  beta_bucket: number | null;
  expected: SwapExpected;
  market_value: number;
  sell: SellEstimate;
  buy: BuyEstimate;
  round_trip_cost: number;
  leftover_cash: number;
  net_gain_lower: number;
  net_gain_point: number;
  hurdle: number;
  passes: boolean;
  evidence_ids: string[];
}

export interface RuleSummary {
  rule_id: string;
  name: string;
  status: 'triggered' | 'not_triggered' | 'insufficient_data' | 'disabled' | string;
  severity: string;
  suggested_action: string | null;
  explanation: string;
}

export interface RuleFull extends RuleSummary {
  sell_fraction: number | null;
  price_levels: Record<string, number | null>;
  evidence: { numbers: Record<string, any>; evidence_ids: string[] };
  execution: Execution | null;
  params: Record<string, unknown>;
  bypass_confirmation: boolean;
  extra: { swap?: Swap; [k: string]: unknown };
  triggered: boolean;
}

export interface DiagnosisHolding<R = RuleSummary> {
  decision_item_id?: string;      // 决策账本的记录编号，部署旁路事件后才有
  ticker: string;
  name: string;
  board: string;
  action: string;
  precedence_rank: number;
  triggered_rules: string[];
  all_triggered: { rule_id: string; action: string; severity: string }[];
  skipped: { action: string; rules: string[]; why: string }[];
  price_levels: PriceLevels;
  sell_fraction: number | null;
  suggested_shares: number | null;
  suggested_shares_note: string | null;
  estimated_sell: SellEstimate | null;
  execution: Execution | null;
  swap: Swap | null;
  add: (BuyEstimate & { budget: number; note?: string; cap_note?: string }) | null;
  reason: string;
  evidence_ids: string[];
  score: { pct: number | null; score_date: string | null; source: string; interim: boolean; vol_bucket: number | null; beta_bucket: number | null } | null;
  position: Partial<Position>;
  rules: R[];
  data_notes: string[];
}

export interface DiagnosisMeta {
  as_of: string;
  requested_as_of?: string;
  next_session?: string;
  prices?: string;
  scores?: { score_date?: string; source?: string; interim?: boolean; evidence_id?: string; n?: number };
  candidate_universe?: { source?: string; n?: number };
  regime?: { label?: string; source?: string; interim?: boolean };
  event_sources?: Record<string, string>;
  expected_map?: { evidence_id?: string; n_dates?: number } | null;
  notes?: string[];
  [k: string]: unknown;
}

export interface Diagnosis {
  as_of: string;
  account: Pick<Account, 'id' | 'name' | 'style_preference' | 'boards'>;
  config_version: string | null;
  style: string | null;
  precedence: string;
  actions: string[];
  summary: Record<string, number>;
  holdings: DiagnosisHolding[];
  meta: DiagnosisMeta;
  interim_notice: string;
  valuation_checks: Valuation['checks'] | null;
}

export interface DiagnosisDetail extends Omit<Diagnosis, 'holdings'> {
  holding: DiagnosisHolding<RuleFull>;
}

export interface ImportResult {
  kind: string;
  rows: number;
  imported: number;
  valid_rows: number;
  dry_run: boolean;
  errors: FieldError[];
  committed: boolean;
}

export interface AccountInput {
  name?: string;
  style_preference?: string;
  capital?: number | null;
  boards?: string[];
  note?: string | null;
}

export interface LotInput {
  ticker?: string;
  buy_date?: string;
  shares?: number | string;
  price?: number | string;
  fees?: number | string | null;
  rationale?: string | null;
  note?: string | null;
}

export interface SellInput {
  ticker: string;
  trade_date: string;
  shares: number | string;
  price: number | string;
  fees?: number | string | null;
  note?: string | null;
}

// ---------------------------------------------------------------------------- 调用
const q = (o: Record<string, string | number | boolean | null | undefined>) => {
  const p = new URLSearchParams();
  Object.entries(o).forEach(([k, v]) => v !== undefined && v !== null && v !== '' && p.set(k, String(v)));
  const s = p.toString();
  return s ? `?${s}` : '';
};

export const holdingsApi = {
  base: BASE,
  meta: () => call<HoldingsMeta>('GET', '/meta'),
  accounts: () => call<Account[]>('GET', '/accounts'),
  createAccount: (b: AccountInput) => call<Account>('POST', '/accounts', b),
  updateAccount: (id: number, b: AccountInput) => call<Account>('PUT', `/accounts/${id}`, b),
  deleteAccount: (id: number) => call<{ deleted_account: number; cascade: Record<string, number> }>('DELETE', `/accounts/${id}${q({ confirm: true })}`),
  lots: (account: number) => call<Lot[]>('GET', `/lots${q({ account })}`),
  addLot: (account: number, b: LotInput) => call<Lot>('POST', `/lots${q({ account })}`, b),
  updateLot: (id: number, b: LotInput) => call<Lot>('PUT', `/lots/${id}`, b),
  deleteLot: (id: number) => call<{ deleted_lot: number }>('DELETE', `/lots/${id}`),
  transactions: (account: number) => call<Txn[]>('GET', `/transactions${q({ account })}`),
  addSell: (account: number, b: SellInput) => call<Txn>('POST', `/transactions${q({ account })}`, { type: 'sell', ...b }),
  deleteTransaction: (id: number) => call<{ deleted_transaction: number; deleted_lot: number | null }>('DELETE', `/transactions/${id}`),
  exportCsv: async (account: number, kind: string): Promise<string> => {
    const r = await fetch(`${BASE}/export${q({ account, kind })}`);
    if (!r.ok) throw await parseError(r);
    return r.text();
  },
  /** 导入：校验失败时后端返回 422 但带完整结果（每行错误），这里照样返回结果，不抛错。 */
  importCsv: async (account: number, kind: string, csv: string, dryRun: boolean): Promise<{ status: number; result: ImportResult | null; error: HoldingsError | null }> => {
    const r = await fetch(`${BASE}/import${q({ account, kind, dry_run: dryRun })}`, {
      method: 'POST',
      headers: { 'X-QM-Local': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify({ csv }),
    });
    const txt = await r.text();
    let j: any = null;
    try {
      j = JSON.parse(txt);
    } catch {
      /* 非 JSON */
    }
    if (j && typeof j.rows === 'number') return { status: r.status, result: j as ImportResult, error: null };
    const d = j?.detail;
    const errors: FieldError[] = Array.isArray(d?.errors) ? d.errors : [];
    return { status: r.status, result: null, error: new HoldingsError(r.status, typeof d === 'string' ? d : errors.map((e) => e.msg).join('；') || `${r.status}`, errors) };
  },
  /** 路径（相对 /api），给 useApi 用 */
  paths: {
    meta: '/v2/holdings/meta',
    accounts: '/v2/holdings/accounts',
    lots: (account: number) => `/v2/holdings/lots${q({ account })}`,
    transactions: (account: number) => `/v2/holdings/transactions${q({ account })}`,
    valuation: (account: number, date?: string) => `/v2/holdings/valuation${q({ account, date })}`,
    diagnosis: (account: number, date?: string) => `/v2/holdings/diagnosis${q({ account, date })}`,
    diagnosisTicker: (account: number, ticker: string, date?: string) => `/v2/holdings/diagnosis/${encodeURIComponent(ticker)}${q({ account, date })}`,
  },
};

// 六个动作（后端 exits/schema.ACTIONS）：只用于配色与排序说明；页面上的动作文字一律来自接口
export const ACTION_TONE: Record<string, string> = {
  坚定持有: 'bg-slate-800 text-slate-200 border-slate-600',
  分批止盈: 'bg-rose-950/70 text-rose-300 border-rose-800', // 盈利方向：红
  止损卖出: 'bg-emerald-950/70 text-emerald-300 border-emerald-800', // 亏损方向：绿
  逻辑证伪清仓: 'bg-amber-950/70 text-amber-300 border-amber-700',
  弱转强加仓: 'bg-sky-950/70 text-sky-300 border-sky-800',
  换股调仓: 'bg-purple-950/70 text-purple-300 border-purple-800',
};

export const RULE_STATUS_CN: Record<string, string> = {
  triggered: '触发',
  not_triggered: '未触发',
  insufficient_data: '数据不足',
  disabled: '已关闭',
};

export const REGIME_CN: Record<string, string> = {
  offensive: '进攻',
  neutral: '中性',
  defensive: '防御',
  crisis: '危机',
  unknown: '未知',
};
