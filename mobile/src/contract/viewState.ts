import type { Envelope, Status } from './types'
import { STATUSES } from './types'

// 页面的显示状态，与契约里的六种 status 一一对应。
export type ViewState =
  | { kind: 'ok' }
  | { kind: 'stale'; asOf: string | null; expected: string | null; reason: string | null }
  | { kind: 'missing'; reason: string }
  | { kind: 'failed'; reason: string }
  | { kind: 'unknown'; reason: string }
  | { kind: 'insufficient'; reason: string }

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
    Array.isArray(e.notes) &&
    'data' in e
  )
}

/**
 * 从外层字段得出页面状态。规则：
 * - 没有快照：缺失。
 * - status 不是 ok：照服务器写的来，reason 原样显示。
 * - status 是 ok 但 as_of 与 expected_as_of 不同：陈旧。旧数据不能冒充新数据。
 * - status 是 ok 但 data 为空：缺失。
 */
export function deriveViewState(env: Envelope<unknown> | null): ViewState {
  if (env === null) return { kind: 'missing', reason: '手机上还没有同步到任何内容' }
  const reason = env.reason && env.reason.trim() !== '' ? env.reason : null
  switch (env.status) {
    case 'failed':
      return { kind: 'failed', reason: reason ?? DEFAULT_REASON.failed }
    case 'missing':
      return { kind: 'missing', reason: reason ?? DEFAULT_REASON.missing }
    case 'unknown':
      return { kind: 'unknown', reason: reason ?? DEFAULT_REASON.unknown }
    case 'stale':
      if (env.data === null) return { kind: 'missing', reason: reason ?? DEFAULT_REASON.missing }
      return { kind: 'stale', asOf: env.as_of, expected: env.expected_as_of, reason }
    case 'insufficient':
      if (env.data === null) return { kind: 'missing', reason: reason ?? DEFAULT_REASON.missing }
      return { kind: 'insufficient', reason: reason ?? DEFAULT_REASON.insufficient }
    case 'ok':
      if (env.data === null) return { kind: 'missing', reason: reason ?? DEFAULT_REASON.missing }
      if (env.as_of !== null && env.expected_as_of !== null && env.as_of !== env.expected_as_of) {
        return { kind: 'stale', asOf: env.as_of, expected: env.expected_as_of, reason }
      }
      return { kind: 'ok' }
  }
}

/** 这个状态下 data 是否可以显示出来（陈旧时带着陈旧条显示，且不可记录） */
export function showsContent(v: ViewState): boolean {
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
