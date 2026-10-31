// 多策略赛马接口 /api/v2/arena/ 下的接口（Gamma 的 G1–G3，后端 quantmind/v2/api/arena.py；研究方案见 docs/work/tasks/V2-G2.md）。
// - 只读（GET）；只在 V2 后端里有，8780 上的生产服务没有这些路由，页面如实说明。
// - 结果是历史回放的研究结果，不是交易指令；除 K 块确认性比较外都是描述性结果（未校正多重比较）。
// - 类型只写页面用到的字段；字段缺失时页面显示 “—”，不补任何数。

export interface TestStats {
  theta: number | null;
  p_one_sided: number | null;
  p_mc_se: number | null;
  block: number | null;
  n_boot: number | null;
  seed: number | null;
  n_days: number | null;
  se_boot: number | null;
  ci95?: (number | null)[] | null;
  'ci98.75'?: (number | null)[] | null;
}

export interface ConfTier {
  id: string;
  tier: string;
  aum: number;
  spec?: { n?: number; boards?: string; window?: string; style?: string; treatment?: string; control?: string; step?: number; statistic?: string };
  keys?: { X1?: string[]; X0?: string[] };
  valid?: boolean;
  main?: TestStats | null;
  estimands?: { cagr_diff?: number | null; terminal_wealth_diff?: number | null; max_drawdown_diff?: number | null; avg_cash_diff?: number | null; cagr_diff_by_phase?: (number | null)[] } | null;
  diagnostics?: { common_start?: string; common_end?: string; n_days?: number; excluded_initial_days?: number } | null;
  mde?: Record<string, number | null> | null;
  power?: { rejection_rate?: Record<string, Record<string, number | null>> } | null;
  holm?: { reject?: boolean; rank?: number; threshold?: number | null; p?: number | null } | null;
  status?: string | null;
  conclusion?: string | null;
}

export interface Confirmatory {
  batch: string | null;
  report: string | null;
  meta?: { batch?: string; built?: string; n_runs?: number; n_registered?: number; prereg_commit?: string; warning?: string; segmentations?: string };
  results: ConfTier[];
  joint?: { holm?: Record<string, { reject?: boolean }>; holm_by_block?: Record<string, Record<string, { reject?: boolean }>>; romano_wolf?: { rejected?: string[]; t?: Record<string, number> } };
  rules?: string | null;
  positioning?: string | null;
  note?: string;
  empty_reason?: string | null;
}

export interface LbRow {
  style: string;
  exit: string;
  ret_mean: number | null;
  ret_by_phase?: (number | null)[];
  n_phases?: number | null;
  from?: string | null;
  to?: string | null;
  rank: number | null;
}

export interface Leaderboard {
  batch: string | null;
  report: string | null;
  note?: string;
  days?: number;
  source?: string | null; // daily = 每日增量（scripts/v2/arena_daily.sh）；report = G3 报告存档
  as_of?: string | null;
  k_block?: string | null;
  tiers: Record<string, { label?: string; n?: number; rows: LbRow[]; n_expected?: number }>;
  empty_reason?: string | null;
}

export interface RunConfig {
  window: string;
  style: string;
  exit: string;
  aum: number;
  n: number;
  step: number;
  phase: number;
  boards: string;
  key: string;
}

export interface RunMetrics {
  start?: string;
  end?: string;
  total_return?: number | null;
  ann_return?: number | null;
  max_drawdown?: number | null;
  sharpe?: number | null;
  checks_passed?: boolean;
}

export interface RunRow {
  key: string;
  batch: string;
  config: RunConfig;
  metrics: RunMetrics;
}

export interface Runs {
  set: string;
  batch: string | null;
  batches: string[];
  n: number;
  runs: RunRow[];
  empty_reason: string | null;
  note?: string;
}

export interface NavPoint {
  date: string;
  equity: number | null;
  cash?: number | null;
  bench_pool_ew?: number | null;
  drawdown?: number | null;
}

export interface RunDetail {
  key: string;
  batch: string;
  summary: { config: RunConfig; metrics: RunMetrics; style?: { label?: string }; exit_policy?: { label?: string } };
  nav: NavPoint[];
  note?: string;
}

export interface ReportResp {
  batch: string | null;
  report: string | null;
  table: string;
  n?: number;
  rows: Record<string, unknown>[];
  warning?: string | null;
  empty_reason?: string | null;
  note?: string;
}

export interface ArenaConfigs {
  configs?: (RunConfig & { blocks?: string[] })[];
  tiers?: Record<string, { label: string; ns: number[]; primary_n: number; boards: string }>;
  styles?: { key: string; label: string }[];
  exits?: { key: string; label: string }[];
  note?: string;
}

const q = (o: Record<string, string | number | null | undefined>) => {
  const p = new URLSearchParams();
  Object.entries(o).forEach(([k, v]) => v !== undefined && v !== null && v !== '' && p.set(k, String(v)));
  const s = p.toString();
  return s ? `?${s}` : '';
};

/** 路径（相对 /api），给 useApi 用；只读 GET */
export const arenaPaths = {
  confirmatory: '/v2/arena/confirmatory',
  leaderboard: '/v2/arena/leaderboard',
  configs: (aum?: number | null) => `/v2/arena/configs${q({ aum })}`,
  runs: (aum?: number | null, style?: string | null, exit?: string | null) => `/v2/arena/runs${q({ set: 'matrix', aum, style, exit })}`,
  run: (key: string) => `/v2/arena/run/${encodeURIComponent(key)}`,
  report: (table: string, aum?: number | null) => `/v2/arena/report${q({ table, aum })}`,
};

/** 同屏净值最多同时比较几个组合 */
export const MAX_SERIES = 6;
