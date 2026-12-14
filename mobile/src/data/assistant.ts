import { findViolation } from '../contract/privacy'

// C17/C18 助手“问证据”（后端预登记 docs/v2/prereg/C17_assistant_ask.md；D1 事后改动 34）：网关 POST /m/v1/assistant/ask 的回答 as-1。
// 从个股详情底部进入，自动带上代码和日期；请求体只有问题、代码、日期，不带任何持仓。
// 这一版只有示例模式：联网要改 S1、S2 冻结的 session、recorder、net，归 C18。
// 回答严格解析：多一个键、少一个键、徽章或状态不认识，整份拒收。预算只有占日上限的比例，没有钱数。
// 历史记录只存本机（localStorage），在“我”标签里看；不上传、不进账本。

export const ASK_STATES = ['answered', 'abstain', 'budget', 'unreachable', 'privacy', 'failed'] as const
export type AskState = (typeof ASK_STATES)[number]
export const BADGES = ['已核实', '与证据不符', '已删除'] as const
export type Badge = (typeof BADGES)[number]
/** 网关拒收时的代号（4xx / 5xx 的 code） */
export const REFUSE_CODES = ['privacy', 'budget', 'unreachable', 'bad_input', 'assistant_off', 'clock'] as const
export type RefuseCode = (typeof REFUSE_CODES)[number]
export const MAX_QUESTION = 500

export interface AskClaim {
  text: string
  badge: Badge
  evidence_ids: string[]
}
export interface AskData {
  format: 'as-1'
  state: AskState
  answer: string
  claims: AskClaim[]
  removed_count: number
  removed: string[]
  tools_used: string[]
  evidence_ids: string[]
  withheld: string[]
  budget: { this_ask_share: number | null; remaining_share: number | null }
  sent: { system: string; user: string; tools: string[] } | null
  code: string | null
  as_of: string | null
  disclaimer: string | null
}
/** 一次提问的结果：拿到回答，或者被拒（发送之前就停了，或者模型不可达） */
export type AskView = { kind: 'answer'; d: AskData } | { kind: 'refused'; code: RefuseCode; reason: string }

class Bad extends Error {}
const isObj = (x: unknown): x is Record<string, unknown> => typeof x === 'object' && x !== null && !Array.isArray(x)
function keys(x: unknown, want: string[], where: string): Record<string, unknown> {
  if (!isObj(x)) throw new Bad(`${where} 不是对象`)
  const k = Object.keys(x).sort()
  const w = [...want].sort()
  if (k.length !== w.length || !k.every((v, i) => v === w[i])) throw new Bad(`${where} 的字段不是规定的那几个`)
  return x
}
function need(ok: boolean, where: string): void {
  if (!ok) throw new Bad(`${where} 写法不对`)
}
const str = (x: unknown) => typeof x === 'string'
const strs = (x: unknown) => Array.isArray(x) && x.every(str)
const share = (x: unknown) => x === null || (typeof x === 'number' && Number.isFinite(x) && x >= 0 && x <= 1)
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const CODE_RE = /^\d{6}\.(SH|SZ|BJ)$/

/** 严格检查 as-1。合格返回 null，不合格返回原因 */
export function vAsk(x: unknown): string | null {
  try {
    const d = keys(x, ['format', 'state', 'answer', 'claims', 'removed_count', 'removed', 'tools_used', 'evidence_ids', 'withheld', 'budget', 'sent', 'code', 'as_of', 'disclaimer'], 'data')
    need(d.format === 'as-1', 'format')
    need((ASK_STATES as readonly unknown[]).includes(d.state), 'state')
    need(str(d.answer), 'answer')
    need(Array.isArray(d.claims), 'claims')
    ;(d.claims as unknown[]).forEach((c, i) => {
      const o = keys(c, ['text', 'badge', 'evidence_ids'], `claims[${i}]`)
      need(str(o.text) && (BADGES as readonly unknown[]).includes(o.badge) && strs(o.evidence_ids), `claims[${i}]`)
      need(o.badge !== '已删除' || (o.evidence_ids as string[]).length === 0, `claims[${i}].evidence_ids`)
    })
    need(strs(d.removed) && d.removed_count === (d.removed as string[]).length, 'removed')
    need(strs(d.tools_used) && strs(d.evidence_ids) && strs(d.withheld), 'tools_used / evidence_ids / withheld')
    const b = keys(d.budget, ['this_ask_share', 'remaining_share'], 'budget')
    need(share(b.this_ask_share) && share(b.remaining_share), 'budget')
    if (d.sent !== null) {
      const s = keys(d.sent, ['system', 'user', 'tools'], 'sent')
      need(str(s.system) && str(s.user) && strs(s.tools), 'sent')
    }
    need(d.code === null || (str(d.code) && CODE_RE.test(d.code as string)), 'code')
    need(d.as_of === null || (str(d.as_of) && DATE_RE.test(d.as_of as string)), 'as_of')
    need(d.disclaimer === null || str(d.disclaimer), 'disclaimer')
    return null
  } catch (e) {
    if (e instanceof Bad) return e.message
    throw e
  }
}

/** 方案 5.10 的状态表：每种情况一个标题、一句话 */
export const STATE_TEXT: Record<'abstain' | 'budget' | 'privacy' | 'unreachable' | 'withheld' | 'failed' | 'bad_input' | 'assistant_off' | 'clock', { title: string; text: string }> = {
  abstain: { title: '弃答', text: '现有的公开证据不够，模型没有作答。' },
  budget: { title: '预算用完', text: '今天的助手预算已经用完，明天再问。' },
  privacy: { title: '隐私拦下', text: '问题里像是有自己的股数、成本或金额，没有发出去。去掉以后再问。' },
  unreachable: { title: '模型不可达', text: '这次没有拿到回答，稍后再试。' },
  withheld: { title: '证据被扣留', text: '下面这些证据在当时还没有生效的版本，没有交给模型。' },
  failed: { title: '没有答完', text: '这次的工具循环没有正常结束，回答不完整。' },
  bad_input: { title: '问题没有发出', text: '代码、日期或问题的写法不对。' },
  assistant_off: { title: '助手没有开', text: '家里电脑上的助手没有打开。' },
  clock: { title: '手机时间不准', text: '手机时间与家里电脑相差过大，电脑拒绝了请求。打开“自动设置时间”后再试。' },
}

/** 回答或拒收 → 页面顶部要显示的状态（answered 且没有扣留的证据时没有） */
export function banners(v: AskView): (keyof typeof STATE_TEXT)[] {
  if (v.kind === 'refused') return [v.code]
  const out: (keyof typeof STATE_TEXT)[] = []
  if (v.d.state !== 'answered') out.push(v.d.state)
  if (v.d.withheld.length > 0) out.push('withheld')
  return out
}

/** 比例 → 百分数；保留 1 位小数（整数省略 .0，极小正数写 <0.1%），避免低费用误显 0%；没有就写“—” */
export const pct = (x: number | null) => {
  if (x === null) return '—'
  if (x === 0) return '0%'
  const v = Math.round(x * 1000) / 10
  if (v === 0) return '<0.1%'
  return `${Number.isInteger(v) ? v : v.toFixed(1)}%`
}

// ---------------------------------------------------------------------------- 本机历史
export const HISTORY_KEY = 'qm.ask.history'
export const MAX_HISTORY = 30
/** 隐私拦下时不落盘、不展示用户原问题，只保留固定脱敏占位（Judge P2-1） */
export const PRIVACY_HISTORY_REDACTED = '（已由隐私检查拦截，未保存问题原文）'
export const isPrivacyStopped = (v: AskView) =>
  (v.kind === 'refused' && v.code === 'privacy') || (v.kind === 'answer' && v.d.state === 'privacy')
export interface AskRecord {
  at: string
  code: string
  date: string
  question: string
  outcome: string
}
const isRec = (x: unknown): x is AskRecord => isObj(x) && ['at', 'code', 'date', 'question', 'outcome'].every((k) => str(x[k]))

/** 读本机历史（新的在前）。读不出来就当没有 */
export function readHistory(): AskRecord[] {
  try {
    const x: unknown = JSON.parse(window.localStorage.getItem(HISTORY_KEY) ?? '[]')
    return Array.isArray(x) ? x.filter(isRec) : []
  } catch {
    return []
  }
}

/** 记一条（新的在前，最多 MAX_HISTORY 条）。存盘前先过一遍本地隐私检查：命中金额/股数/持仓样式一律脱敏（Judge R5 P2-A1） */
export function addHistory(r: AskRecord): void {
  try {
    const safe: AskRecord = findViolation({ question: r.question }) !== null ? { ...r, question: PRIVACY_HISTORY_REDACTED } : r
    window.localStorage.setItem(HISTORY_KEY, JSON.stringify([safe, ...readHistory()].slice(0, MAX_HISTORY)))
  } catch {
    /* 存不下不影响提问 */
  }
}

/** 清空本机历史 */
export function clearHistory(): void {
  try {
    window.localStorage.removeItem(HISTORY_KEY)
  } catch {
    /* 忽略 */
  }
}

/** 一次结果在历史里怎么写 */
export function outcomeOf(v: AskView): string {
  if (v.kind === 'refused') return STATE_TEXT[v.code].title
  return v.d.state === 'answered' ? '已回答' : STATE_TEXT[v.d.state].title
}
