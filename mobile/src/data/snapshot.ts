import type { Envelope, TodayData } from '../contract/types'
import { isEnvelope } from '../contract/viewState'

export interface LoadedSnapshot {
  /** 原始字节，原样保留，用于以后在电脑上复算摘要 */
  raw: string
  env: Envelope<TodayData>
}

const BROKEN = (why: string): Envelope<TodayData> => ({
  status: 'failed',
  reason: why,
  as_of: null,
  expected_as_of: null,
  generated_at: '',
  source: '手机本地检查',
  labels: [],
  notes: [],
  data: null,
})

/**
 * 解析一份今日快照。外层结构不合契约时不去猜内容，按失败处理。
 * 返回 null 表示手机上没有这份快照。
 */
export function loadToday(raw: string | null): LoadedSnapshot | null {
  if (raw === null) return null
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return { raw, env: BROKEN('收到的内容不是合法的 JSON，没有显示') }
  }
  if (!isEnvelope(parsed)) {
    return { raw, env: BROKEN('收到的内容缺少状态字段，没有显示') }
  }
  return { raw, env: parsed as Envelope<TodayData> }
}
