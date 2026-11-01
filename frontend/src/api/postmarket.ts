// 盘后复盘接口 /api/v2/postmarket/ 下的接口（D2，后端 quantmind/v2/api/postmarket.py，口径见 docs/v2/postmarket.md）。
// - 只读（GET）；只在 V2 后端里有，8780 上的生产服务没有这些路由，页面如实说明。
// - 带账户的请求只用账户的数字 id（后端也接受名称，但账户名不进地址栏 / 访问日志）；持仓只在本机前端与本机后端之间传。
// - 全部是描述性统计：样本小，不作策略判定；字段缺失时页面显示 “—”，不补任何数。

export interface Missing {
  status: 'missing';
  reason: string;
  [k: string]: unknown;
}
export const isMissing = (x: unknown): x is Missing => !!x && typeof x === 'object' && (x as { status?: string }).status === 'missing';

export interface RegimeInfo {
  evidence_id?: string;
  date?: string | null;
  state?: string | null;
  state_cn?: string | null;
  days_in_state?: number | null;
  warmup?: boolean;
  rule_hits?: Record<string, boolean>;
  _note?: string;
  status?: string;
  reason?: string;
}

export interface MarketSection {
  date: string;
  indices: { code: string; name: string; close: number | null; ret_1d: number | null; ret_20d: number | null; unit?: string; evidence_id?: string }[] | Missing;
  breadth: (Record<string, number | string | null> & { status?: string; evidence_id?: string }) | Missing;
  limits: (Record<string, number | string | null> & { status?: string; evidence_id?: string }) | Missing;
  regime: RegimeInfo | Missing | null;
}

export interface AttrRow {
  ticker: string;
  name?: string | null;
  board?: string | null;
  shares?: number | null;
  market_value?: number | null;
  day_pnl: number | null;
  d_unrealized?: number | null;
  d_realized?: number | null;
  d_dividends?: number | null;
  evidence_ids?: string[];
  by_pillar?: string;
  by_style?: string;
  by_board?: string;
}

export interface Attribution {
  date: string;
  prev?: string | null;
  total_day_pnl: number | null;
  rows: AttrRow[];
  groups: Record<string, { group: string; day_pnl: number | null }[]>;
  missing?: unknown[];
  checks?: Record<string, number | boolean | null>;
  note?: string | null;
  definition?: string;
  pillar_score_date?: string | null;
  style_definition?: string | null;
  local_only?: boolean;
  status?: string;
  reason?: string;
}

/** 归因分组的标题：口径来自接口（四维评分实际用的日期 pillar_score_date、风格定义 style_definition），
 *  不写死“前一交易日”“60 日”——评分滞后时（例如前一交易日没有评分文件、用了更早的一份）标题照实写那一天（U14，F4 Judge §8.3）。 */
export const groupTitle = (g: string, a: Pick<Attribution, 'pillar_score_date' | 'style_definition'> | null | undefined): string => {
  if (g === 'by_pillar') return a?.pillar_score_date ? `按四维综合分（${a.pillar_score_date} 的评分，研究池分位）` : '按四维综合分（接口没有给出评分日期）';
  if (g === 'by_style') return a?.style_definition ? `按风格（${a.style_definition}）` : '按风格（接口没有给出风格定义）';
  if (g === 'by_board') return '按板块';
  return g;
};

export interface RateSummary {
  n: number | null;
  hits: number | null;
  rate: number | null;
  note: string | null;
}

export interface EvalRow {
  ticker: string;
  action: string;
  candidate?: string | null;
  excess_pool: number | null;
  candidate_excess_pool?: number | null;
  status?: string | null;
  correct: boolean | null;
}

export interface EvalBlock {
  source?: string;
  horizon_td?: number;
  decided?: string | null;
  entry_date?: string | null;
  exit_date?: string | null;
  rows?: EvalRow[];
  summary?: RateSummary;
  rule?: string;
  recomputed?: boolean;
  recomputed_note?: string;
  status?: string;
  reason?: string;
}

export interface Suggestions {
  date: string;
  convention?: string;
  rules?: Record<string, string>;
  disclaimer?: string;
  by_horizon: ({ horizon_td: number; decided: string | null; holdings?: EvalBlock; premarket?: EvalBlock; formal?: EvalBlock } & Partial<Missing>)[];
}

export interface Hitrates {
  date: string;
  decided?: string | null;
  horizon_td?: number;
  disclaimer?: string;
  pillars?: { score_date?: string; rows?: (RateSummary & { pillar: string; column?: string; base_rate?: number | null; base_n?: number | null; lift?: number | null })[]; definition?: string } | Missing;
  agents?: { source?: string; rules?: Record<string, RateSummary & { mean_excess?: number | null }>; definition?: string; missing_inputs?: unknown[] } | Missing;
  f7_by_role?: (RateSummary & { role: string; by_check?: Record<string, number> })[] | Missing;
}

export interface Watch {
  date: string;
  next_session?: string | null;
  window_end?: string | null;
  regime?: RegimeInfo | Missing | null;
  holdings?: { local_only?: boolean; items: { ticker: string; kind: string; text: string; evidence_ids?: string[] }[]; n_holdings?: number } | Missing;
}

export interface PmArena {
  leaderboard?: { batch?: string | null; report?: string | null; note?: string; days?: number; tiers?: Record<string, { label?: string; n?: number; rows: { style: string; exit: string; ret_mean: number | null; rank: number | null }[] }>; empty_reason?: string | null } | Missing | null;
  note?: string;
}

/** 整页（/api/v2/postmarket/{date}?account=）：一次请求拿到全部部分；没有账户时持仓部分是 missing */
export interface FullReview {
  date: string;
  config_version?: string | null;
  market?: MarketSection;
  attribution?: Attribution | Missing;
  suggestions?: Suggestions;
  hitrates?: Hitrates;
  watch?: Watch;
  arena?: PmArena;
  privacy?: string;
  disclaimer?: string;
}

const q = (o: Record<string, string | number | null | undefined>) => {
  const p = new URLSearchParams();
  Object.entries(o).forEach(([k, v]) => v !== undefined && v !== null && v !== '' && p.set(k, String(v)));
  const s = p.toString();
  return s ? `?${s}` : '';
};

/** 路径（相对 /api），给 useApi 用；account 只接受数字 id（账户名不进 URL）。
 *  页面只用 full（一次请求）：后端每次请求都要重建参考数据，分部分调会重复做 B4 诊断与 D1 重算（D2 Judge 建议）；
 *  其余分部分的路径留给需要单独取某一部分的调用方。 */
export const postmarketPaths = {
  full: (date: string, account: number | null) => `/v2/postmarket/${encodeURIComponent(date)}${q({ account })}`,
  market: (date: string) => `/v2/postmarket/${encodeURIComponent(date)}/market`,
  attribution: (date: string, account: number) => `/v2/postmarket/${encodeURIComponent(date)}/attribution${q({ account })}`,
  suggestions: (date: string, account: number | null) => `/v2/postmarket/${encodeURIComponent(date)}/suggestions${q({ account })}`,
  hitrates: (date: string) => `/v2/postmarket/${encodeURIComponent(date)}/hitrates`,
  watch: (date: string, account: number | null) => `/v2/postmarket/${encodeURIComponent(date)}/watch${q({ account })}`,
  arena: '/v2/postmarket/arena',
};
