// 个人 Agent 助手接口 /api/v2/assistant/*（S1 后端 quantmind/v2/api/assistant.py、quantmind/v2/assistant/engine.py）。
//
// 隐私硬约束（S2 验收）：
// - 发给 /ask 的请求体只由 buildAskBody 生成。它的输入只有：用户本次输入的问题、用户自己输入的股票代码、as_of、
//   是否附上本机持仓诊断、账户。没有任何参数能接收持仓 / 自选 / 诊断列表，tickers 只来自用户输入的代码。
// - include_holdings = true 时也不把持仓代码加进 tickers：持仓诊断由后端在模型调用全部结束之后在本机生成，
//   只出现在响应的 local_sections 里，前端原样显示，不另外拼装私密数据。
// - account 放在 POST 请求体里（只到本机后端，后端不转发给模型、不写进日志）；用账户名而不是数字 id：
//   后端的问题文本检查会拿 account 去比对问题文字，id 只有一两位数，会把“近 12 个月”这类问题误判为写了账户名。
// - 请求只发往本机后端（相对路径 /api，经 Vite 代理）；写请求带 X-QM-Local: 1（后端的集中写防护）。
const BASE = '/api/v2/assistant';

export const TICKER_RE = /^\d{6}\.(SH|SZ|BJ)$/;
export const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

// ---------------------------------------------------------------------------- 请求
export interface AskInput {
  question: string;
  tickers: string[]; // 只放用户这次自己输入的代码
  asOf?: string | null;
  includeHoldings?: boolean;
  account?: string | null;
}

export interface AskBody {
  question: string;
  tickers: string[];
  as_of?: string;
  include_holdings: boolean;
  account?: string;
}

/** 用户输入的代码 → 去空白、转大写、去重，只保留合法格式（后端也会再校验一次）。 */
export const normalizeTickers = (xs: readonly string[]): string[] =>
  [...new Set(xs.map((x) => String(x).trim().toUpperCase()).filter((x) => TICKER_RE.test(x)))];

/** 代码输入框的文字 → 合法代码与不合法的片段（逗号、顿号、空格分隔）。 */
export const parseTickerInput = (text: string): { tickers: string[]; invalid: string[] } => {
  const parts = String(text ?? '').split(/[\s,，、;；]+/).map((x) => x.trim()).filter(Boolean);
  const invalid = parts.filter((x) => !TICKER_RE.test(x.toUpperCase()));
  return { tickers: normalizeTickers(parts), invalid };
};

/** /ask 的请求体。只取 AskInput 里列出的字段，传进来的其他任何东西都不会进请求体。 */
export function buildAskBody(inp: AskInput): AskBody {
  const body: AskBody = {
    question: String(inp.question ?? '').trim(),
    tickers: normalizeTickers(inp.tickers ?? []),
    include_holdings: inp.includeHoldings === true,
  };
  if (inp.asOf && DATE_RE.test(inp.asOf)) body.as_of = inp.asOf;
  if (body.include_holdings && inp.account) body.account = inp.account;
  return body;
}

// ---------------------------------------------------------------------------- 响应（与 engine.ask 的返回逐字段对应）
export interface BindingRow {
  text: string; // 正文里的那个数
  fields: string[];
  subject: string[];
  period: string[];
  unit: string | null;
  item_text?: string; // 正文里对应的科目词
  period_text?: string; // 正文里对应的期间写法
}

export interface ClaimRow {
  local_id: string | null;
  claim_type: string; // reported_fact / computed / inference / answer_sentence
  text: string;
  value?: number | null;
  unit?: string | null;
  evidence_ids?: string[];
  status: string;
  status_cn: string;
  notes: string[];
  binding?: BindingRow[];
}

export interface Verification {
  n_claims: number;
  n_passed: number;
  n_failed: number;
  n_answer_sentences_removed: number;
  verifier: string;
}

export interface Budget {
  date_bj: string;
  spent_rmb: number;
  n_llm_calls: number;
  daily_rmb: number;
  per_request_rmb: number;
  remaining_rmb: number;
  worst_call_rmb: number;
  usable_rmb: number;
  per_request_max_rmb: number;
  note: string;
}

export interface LocalSection {
  kind: string;
  local_only: boolean;
  status: string; // ok / unavailable / error
  as_of?: string;
  summary?: Record<string, number>;
  text: string;
  holdings?: unknown[];
}

export interface AskResponse {
  request_id: string;
  status: string; // ok / abstain / budget / privacy_refused / …（harness 的其他状态照原样）
  error: string | null;
  as_of: string;
  tickers: string[];
  answer: string;
  claims: ClaimRow[];
  removed: ClaimRow[];
  verification: Verification | null;
  local_sections: LocalSection[];
  tools_used: string[];
  cost_rmb: number;
  budget: Budget | null;
  model: string;
  config_version: string | null;
  latency_s: number;
  evidence_versions: EvidenceVersions | null;
  disclaimer: string;
}

/** 被更正 / 取代（superseded）或 as_of 当时还没有已生效版本（withheld）的证据：后端只给编号、公告日、取代它的编号与原因，不带数值（U14）。 */
export interface VersionItem {
  id: string;
  ann_date?: string | null;
  superseded_by?: string | null;
  reason?: string | null;
}

export interface EvidenceVersions {
  superseded: VersionItem[];
  withheld: VersionItem[];
  note?: string;
}

/** 前端用到的响应字段（契约测试拿它和真实后端的响应比对）。 */
export const ASK_RESPONSE_FIELDS: (keyof AskResponse)[] = [
  'request_id', 'status', 'error', 'as_of', 'tickers', 'answer', 'claims', 'removed', 'verification',
  'local_sections', 'tools_used', 'cost_rmb', 'budget', 'model', 'config_version', 'latency_s', 'evidence_versions', 'disclaimer',
];
/** 版本摘要每一条只允许这几项（不带数值）；契约测试与 E2E 拿它核对后端 */
export const VERSION_ITEM_FIELDS: (keyof VersionItem)[] = ['id', 'ann_date', 'superseded_by', 'reason'];
export const CLAIM_FIELDS: (keyof ClaimRow)[] = ['local_id', 'claim_type', 'text', 'status', 'status_cn', 'notes'];
export const BUDGET_FIELDS: (keyof Budget)[] = [
  'date_bj', 'spent_rmb', 'n_llm_calls', 'daily_rmb', 'per_request_rmb', 'remaining_rmb', 'worst_call_rmb', 'usable_rmb', 'per_request_max_rmb', 'note',
];

// ---------------------------------------------------------------------------- 展示用的分类（只做映射，文字说明一律来自接口）
export const PASS_STATUSES = ['verified', 'minor_mismatch']; // 与 answer.PASS 一致

export type BadgeKind = 'verified' | 'binding_mismatch' | 'removed';

/** 每条声明的核验徽章：通过 = verified；五字段绑定不符 = binding_mismatch；其余没通过的 = 被删。 */
export const claimBadge = (c: Pick<ClaimRow, 'status' | 'status_cn'>): { kind: BadgeKind; label: string } => {
  if (PASS_STATUSES.includes(c.status)) return { kind: 'verified', label: `verified · ${c.status_cn}` };
  if (c.status === 'binding_mismatch') return { kind: 'binding_mismatch', label: `binding_mismatch · ${c.status_cn}` };
  return { kind: 'removed', label: `被删 · ${c.status_cn}` };
};

export interface ToolStep {
  seq: number;
  name: string;
  as_of: string;
}

/** 工具调用轨迹：按调用顺序。接口只返回工具名（tools_used）；后端每个公开工具都绑定本次提问的 as_of
 *  （tools.build_tools 用同一个 Sources(as_of)，模型不能改），所以每一步的 as_of 就是响应里的 as_of。 */
export const toolTrace = (r: Pick<AskResponse, 'tools_used' | 'as_of'>): ToolStep[] =>
  (r.tools_used ?? []).map((name, i) => ({ seq: i + 1, name, as_of: r.as_of }));

export const RESPONSE_STATUS_CN: Record<string, string> = {
  ok: '已回答',
  abstain: '模型弃答',
  budget: '本次提问的预算上限已到',
  privacy_refused: '发送前的私密内容检查拦下了这次提问',
};

export type AskErrorKind = 'privacy' | 'input' | 'budget' | 'filter' | 'server' | 'model' | 'no_key' | 'forbidden' | 'unavailable' | 'network' | 'other';

export interface AskError {
  status: number; // HTTP 状态码；0 = 请求没有到达后端
  kind: AskErrorKind;
  title: string;
  messages: string[]; // 后端返回的原因，逐条照原样
}

const PRIVACY_WORDS = /隐私|私密|账户名|股数|成本|持有|持仓/;

/** 把后端的错误体整理成逐条原因：{detail: "…"} / {detail: {errors: [{msg}]}} / FastAPI 校验错误 {detail: [{msg}]}。 */
export const errorMessages = (j: unknown): string[] => {
  const d = (j as { detail?: unknown } | null)?.detail;
  if (typeof d === 'string') return [d];
  const errs = (d as { errors?: unknown } | null)?.errors ?? d;
  if (Array.isArray(errs)) return errs.map((e) => (typeof e === 'string' ? e : String((e as { msg?: unknown })?.msg ?? JSON.stringify(e))));
  return [];
};

/** 被拒绝的原因分类（状态码含义见 quantmind/v2/api/assistant.py 的说明）。 */
export function classifyAskError(status: number, j: unknown, statusText = ''): AskError {
  const messages = errorMessages(j);
  if (!messages.length) messages.push(statusText ? `${status} ${statusText}` : `${status}`);
  const all = messages.join('；');
  const mk = (kind: AskErrorKind, title: string): AskError => ({ status, kind, title, messages });
  if (status === 0) return mk('network', '请求没有到达本机后端');
  if (status === 422) return PRIVACY_WORDS.test(all) ? mk('privacy', '隐私拦截（422）：问题没有发给模型') : mk('input', '输入不合格（422）：问题没有发给模型');
  if (status === 429) return mk('budget', '今日预算已用完（429）：没有调用模型');
  if (status === 500) return /过滤/.test(all) ? mk('filter', '持仓过滤未生效（500）：后端拒绝提问，没有调用模型') : mk('server', '后端内部错误（500）');
  if (status === 502) return mk('model', '模型服务或网络出错（502）');
  if (status === 503) return mk('no_key', '没有配置模型密钥（503）：助手不可用');
  if (status === 403) return mk('forbidden', '本机写请求校验没有通过（403）');
  if (status === 404) return mk('unavailable', '后端没有助手接口（404）');
  return mk('other', `请求失败（${status}）`);
}

export type AskResult = { ok: true; data: AskResponse } | { ok: false; error: AskError };

export const assistantApi = {
  base: BASE,
  async ask(body: AskBody): Promise<AskResult> {
    let r: Response;
    try {
      r = await fetch(`${BASE}/ask`, {
        method: 'POST',
        headers: { 'X-QM-Local': '1', 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        cache: 'no-store',
      });
    } catch (e) {
      return { ok: false, error: { status: 0, kind: 'network', title: '请求没有到达本机后端', messages: [String((e as Error)?.message ?? e)] } };
    }
    let j: unknown = null;
    try {
      j = await r.json();
    } catch {
      /* 不是 JSON */
    }
    if (r.ok && j && typeof j === 'object') return { ok: true, data: j as AskResponse };
    if (r.ok) return { ok: false, error: { status: r.status, kind: 'other', title: '后端的响应不是 JSON', messages: [`${r.status} ${r.statusText}`] } };
    return { ok: false, error: classifyAskError(r.status, j, r.statusText) };
  },
};

/** 路径（相对 /api），给 useApi 用 */
export const assistantPaths = {
  budget: '/v2/assistant/budget',
};
