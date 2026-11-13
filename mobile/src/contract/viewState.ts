import { lagOf, type PhoneExpected } from './calendar'
import type { Envelope, Status } from './types'
import { STATUSES } from './types'

// 页面的显示状态，与契约里的六种 status 一一对应。
export type ViewState =
  | { kind: 'ok'; pending?: Pending }
  | { kind: 'stale'; asOf: string; expected: string; reason: string | null; by: 'server' | 'phone' }
  | { kind: 'missing'; reason: string }
  | { kind: 'failed'; reason: string }
  | { kind: 'unknown'; reason: string }
  | { kind: 'insufficient'; reason: string; pending?: Pending }

/** 应到日的数据还没到，但还没过应到时刻：不算陈旧，只提示一句 */
export interface Pending {
  /** 还没到的那个数据日 */
  expected: string
  /** 它应到的时刻 */
  dueAt: Date
}

const DEFAULT_REASON: Record<Exclude<Status, 'ok'>, string> = {
  stale: '数据没有更新到应有的日期',
  missing: '来源文件不存在，服务器没有给出原因',
  failed: '任务失败，服务器没有给出原因',
  unknown: '查不到状态',
  insufficient: '证据不足',
}

/** 外层结构是否合契约。不合的响应按失败处理，不去猜内容。 */
export function isEnvelope(x: unknown): x is Envelope<unknown> {
  if (typeof x !== 'object' || x === null) return false
  const e = x as Record<string, unknown>
  return (
    typeof e.status === 'string' &&
    (STATUSES as readonly string[]).includes(e.status) &&
    (e.reason === null || typeof e.reason === 'string') &&
    (e.as_of === null || typeof e.as_of === 'string') &&
    (e.expected_as_of === null || typeof e.expected_as_of === 'string') &&
    typeof e.generated_at === 'string' &&
    typeof e.source === 'string' &&
    Array.isArray(e.labels) &&
    e.labels.every((l) => typeof l === 'string') &&
    Array.isArray(e.notes) &&
    e.notes.every((n) => typeof n === 'string') &&
    'data' in e
  )
}

/**
 * 从外层字段、手机时钟和交易日历得出页面状态。规则：
 * - 没有快照：缺失。
 * - status 是 failed、missing、unknown：照服务器写的来，reason 原样显示。
 * - 有内容（ok、stale、insufficient）时：
 *   - data 为空：缺失。
 *   - as_of 或 expected_as_of 为空：未知。没写明是哪天的内容，不能当最新的显示。
 *   - 手机算不出今天应有哪个数据日（没有日历、日历过期）：未知。
 *   - 服务器的判断和手机的判断取更差的那个：
 *       服务器已经标了 stale，或者它写的数据日早于它自己写的应到日：陈旧。手机不替它降级。
 *       服务器说没问题，但手机按自己的时钟和日历算出已经过期（过了悉尼次日 07:30 的应到时刻，
 *         或者落后不止一个交易日）：陈旧。电脑关机几天，快照里两个日期永远相等，靠手机这一侧才看得出来。
 *       服务器说没问题，手机算出只落后一天、还没过应到时刻：不算陈旧，带一个"今天的数据还没到"的提示。
 *         每天收盘后到次日早上都是这种情形，当天的数据本来就要夜里才到。
 *   - 数据日晚于手机算的应到日：未知。手机时间多半不对。
 */
export function deriveViewState(env: Envelope<unknown> | null, phone: PhoneExpected): ViewState {
  if (env === null) return { kind: 'missing', reason: '手机上还没有同步到这部分内容' }
  const reason = env.reason && env.reason.trim() !== '' ? env.reason : null
  switch (env.status) {
    case 'failed':
      return { kind: 'failed', reason: reason ?? DEFAULT_REASON.failed }
    case 'missing':
      return { kind: 'missing', reason: reason ?? DEFAULT_REASON.missing }
    case 'unknown':
      return { kind: 'unknown', reason: reason ?? DEFAULT_REASON.unknown }
    case 'stale':
    case 'insufficient':
    case 'ok': {
      if (env.data === null) return { kind: 'missing', reason: reason ?? DEFAULT_REASON.missing }
      if (env.as_of === null || env.expected_as_of === null) {
        return { kind: 'unknown', reason: '这份内容没有写明是哪天的、本该到哪天，不能当作最新内容显示' }
      }
      if (!phone.ok) return { kind: 'unknown', reason: phone.reason }
      if (env.as_of > phone.expected) {
        return { kind: 'unknown', reason: `内容的数据日 ${env.as_of} 晚于手机算出的应到日 ${phone.expected}，手机时间可能不对` }
      }
      const expected = env.expected_as_of > phone.expected ? env.expected_as_of : phone.expected
      const lag = lagOf(env.as_of, expected, phone)
      const serverSays = env.status === 'stale' || env.as_of < env.expected_as_of
      if (lag.overdue || serverSays) {
        return {
          kind: 'stale',
          asOf: env.as_of,
          expected,
          reason: serverSays ? reason : '家里的电脑没有送来更新的内容',
          by: serverSays ? 'server' : 'phone',
        }
      }
      const pending = lag.behind ? { expected, dueAt: lag.dueAt } : undefined
      if (env.status === 'insufficient') return { kind: 'insufficient', reason: reason ?? DEFAULT_REASON.insufficient, ...(pending ? { pending } : {}) }
      return pending ? { kind: 'ok', pending } : { kind: 'ok' }
    }
  }
}

/** 这个状态下 data 是否可以显示出来（陈旧时带着陈旧条显示，且不可记录） */
export function showsContent(v: ViewState): v is Extract<ViewState, { kind: 'ok' | 'insufficient' | 'stale' }> {
  return v.kind === 'ok' || v.kind === 'insufficient' || v.kind === 'stale'
}

/** 状态标签的文字。ok 没有标签。 */
export function statusLabel(status: Status, asOf?: string | null, reason?: string | null): string | null {
  switch (status) {
    case 'ok':
      return null
    case 'stale':
      return asOf ? `陈旧（截至 ${asOf}）` : '陈旧'
    case 'missing':
      return reason ? `缺失（${reason}）` : '缺失'
    case 'failed':
      return '失败'
    case 'unknown':
      return '未知'
    case 'insufficient':
      return '证据不足'
  }
}
