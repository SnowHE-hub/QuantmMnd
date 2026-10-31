// 盘前作战（D1）接口 /api/v2/premarket/*（Delta，后端 quantmind/v2/api/premarket.py，生成器 quantmind/v2/premarket/）。
// - 只读（GET）；只在 V2 后端里有，8780 上的生产服务没有这些路由，页面如实说明。
// - 带账户时后端会读本机持仓库做持仓诊断：账户在 URL 里用数字 id，本金只在本机前端与本机后端之间传，不发给任何外部服务。
// - 类型与后端 build_plan 的返回字段一一对应；页面上的每个数字都来自这里，前端不计算价位、仓位或股数。
import type { DiagnosisHolding } from './holdings';

export interface Driver {
  feature: string;
  value: number | null;
  subscore: number | null;
  direction: number;
  contribution: number | null;
  evidence_id: string;
  definition: string | null;
  unit: string | null;
}

export interface PillarBlock {
  name: string;
  score: number | null;
  coverage: number | null;
  n: number | null;
  drivers: Driver[];
}

export interface TextItem {
  kind?: string;
  pillar?: string;
  field?: string;
  value?: number | null;
  text: string;
  evidence_ids: string[];
}

export interface EnsInfo {
  pct: number | null;
  reason?: string;
  score_date?: string;
  source?: string;
  interim?: boolean;
  evidence_id?: string;
  bin?: number;
  pct_range?: [number, number];
  mu?: number;
  se?: number | null;
  mu_lower?: number | null;
  n_dates?: number;
  horizon?: string | number; // 例如 "20d"（接口原样）
  expected_evidence_id?: string;
}

export interface Fees {
  commission: number;
  transfer: number;
  stamp: number;
  total: number;
}

export interface Sizing {
  w_vol_target: number | null;
  w_kelly: number | null;
  w_max: number;
  weight: number | null;
  value: number | null;
  shares: number | null;
  gross: number | null;
  fees: Fees | null;
  cash_needed: number | null;
  budget_left_before: number | null;
  binding: string | null;
  reasons: string[];
  formula: string;
  inputs: { sigma: number | null; mu: number | null; mu_lower: number | null; capital: number | null; price: number | null };
  lot?: { board: string; min: number; step: number };
}

export interface EntryZone {
  low: number | null;
  high: number | null;
  formula: string;
  inputs: { close: number | null; atr14: number | null; support_20d: number | null; limit_up: number | null; limit_down: number | null };
  clipped: string[];
  reason: string | null;
}

export interface Limits {
  up: number | null;
  down: number | null;
  pct?: number;
  source: string;
  note?: string;
}

export interface RefStop {
  stop: number | null;
  atr_stop?: number;
  pct_stop?: number;
  entry_ref?: number;
  formula?: string;
  reason: string | null;
}

export interface Candidate {
  rank: number;
  ticker: string;
  name: string;
  board: string;
  board_cn: string | null;
  industry: string | null;
  composite: number | null;
  composite_label: string | null;
  pillars: Record<string, PillarBlock>;
  logic: TextItem[];
  risks: TextItem[];
  ens: EnsInfo;
  sizing: Sizing;
  entry: EntryZone;
  limits: Limits;
  stop: RefStop | null;
  price: { close: number | null; atr14: number | null; support_20d: number | null; resist_20d: number | null; pivot_s1: number | null; pivot_r1: number | null };
  evidence_ids: string[];
}

export interface RegimeCall {
  state: string | null;
  state_cn: string | null;
  raw_state?: string | null;
  raw_state_cn?: string | null;
  days_in_state?: number | null;
  warmup?: boolean;
  rule_hits?: Record<string, boolean>;
  metrics?: Record<string, number | null>;
  file?: string | null;
  rule_version?: string | null;
  evidence_id: string | null;
  label?: string;
  reason?: string;
}

export interface StyleCall {
  style: string | null;
  arena_style?: string;
  exposure_cap: number | null;
  why?: string;
  label: string;
  evidence_id?: string;
  reason?: string;
  account_style?: string;
  account_note?: string;
}

export interface HoldingRow {
  ticker: string;
  name: string | null;
  action: string;
  triggered_rules: string[];
  reason: string;
  suggested_shares: number | null;
  sell_fraction: number | null;
  estimated_sell: DiagnosisHolding['estimated_sell'];
  stop: number | null;
  take_profit: number | null;
  shares: number | null;
  close: number | null;
  market_value: number | null;
  unrealized_pct: number | null;
  execution: DiagnosisHolding['execution'];
  skipped: DiagnosisHolding['skipped'] | null;
  swap: DiagnosisHolding['swap'];
  add: DiagnosisHolding['add'];
  evidence_ids: string[];
  source: string;
}

export interface HoldingsSection {
  status: 'ok' | 'no_account' | 'unavailable';
  rows: HoldingRow[];
  market_value: number | null;
  exposure?: number | null;
  note?: string | null;
  reason?: string;
  summary?: Record<string, number>;
  interim_notice?: string;
  config_version?: string | null;
}

export interface Budget {
  exposure_cap: number | null;
  capital: number | null;
  cap_amount: number | null;
  holdings_mv: number | null;
  available_before: number | null;
  left_after: number | null;
  formula: string;
}

export interface CandidatesSection {
  rows: Candidate[];
  ranking?: string;
  excluded: Record<string, { n: number; examples: string[] }>;
  budget?: Budget;
  veto_count?: number;
  reason?: string;
}

export interface PremarketPlan {
  as_of: string;
  next_session: string | null;
  version: string;
  regime: RegimeCall;
  style: StyleCall;
  holdings: HoldingsSection;
  candidates: CandidatesSection;
  interim: { what: string; label: string }[];
  inputs: Record<string, unknown>;
  capital: number | null;
  capital_source: string | null;
  account?: { id: number; name: string; style_preference: string; capital: number | null; boards: string[] | null };
  notes: string[];
  disclaimer: string;
}

export interface PremarketMeta {
  version: string;
  style_by_regime: Record<string, { style: string; arena_style: string; exposure_cap: number; why: string }>;
  style_label: string;
  candidates: Record<string, unknown>;
  sizing: Record<string, unknown>;
  entry: Record<string, unknown>;
  latest_date: string | null;
  n_dates: number;
  source: string;
  privacy: string;
}

const q = (o: Record<string, string | number | null | undefined>) => {
  const p = new URLSearchParams();
  Object.entries(o).forEach(([k, v]) => v !== undefined && v !== null && v !== '' && p.set(k, String(v)));
  const s = p.toString();
  return s ? `?${s}` : '';
};

/** 路径（相对 /api），给 useApi 用 */
export const premarketPaths = {
  meta: '/v2/premarket/meta',
  plan: (date: string, account?: number | null) => `/v2/premarket/${encodeURIComponent(date)}${q({ account })}`,
};

/** 本金是个人数据：放在请求头 X-QM-Capital 里（不进 URL、浏览器历史、页面出处脚注和访问日志）；没有本金时不带 */
export const capitalHeaders = (capital: number | null | undefined): Record<string, string> | null =>
  typeof capital === 'number' && Number.isFinite(capital) && capital > 0 ? { 'X-QM-Capital': String(capital) } : null;
