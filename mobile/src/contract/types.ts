// 《接口与权限契约》第 3 节的通用响应格式，以及 4.5、4.6 节的卡片和动作字段。
// 状态字段由导出任务写好，手机不推断。手机只做两件事：
// 比较 as_of 和 expected_as_of（不同就是陈旧），以及判断自己有没有连上。

export type Status = 'ok' | 'stale' | 'missing' | 'failed' | 'unknown' | 'insufficient'

export const STATUSES: readonly Status[] = ['ok', 'stale', 'missing', 'failed', 'unknown', 'insufficient']

export interface Envelope<T> {
  status: Status
  /** 状态不是 ok 时的中文原因，原样显示 */
  reason: string | null
  as_of: string | null
  expected_as_of: string | null
  /** 带时区偏移 */
  generated_at: string
  source: string
  labels: string[]
  /** 必须原样展示的说明文字 */
  notes: string[]
  data: T | null
}

export type Section = 'paper_orders' | 'brain' | 'premarket' | 'personal_diagnosis' | 'falsify_hit'

export type FreezeState = '实时冻结' | '补建' | '重算版' | '未冻结'

export type MyStatus = '未记录' | '照做' | '不照做' | '部分照做' | '冲突' | 'late'

export interface ViewRef {
  ref_kind: string
  ref: string
}

export interface Recordable {
  can: boolean
  /** 不能记时的原因，原样显示 */
  reason: string | null
}

// 卡片里没有 amounts 字段：金额不进任何快照，只走实时接口，本阶段不做。
export interface Card {
  item_id: string
  section: Section
  view_ref: ViewRef
  freeze_state: FreezeState
  /** 冻结时刻，带时区；未冻结时为空 */
  frozen_at: string | null
  drift: boolean
  ticker: string | null
  name: string | null
  action: string
  side_class: string
  rationale: string
  evidence_count: number | null
  counter_count: number | null
  labels: string[]
  result_visible_at: string
  act_deadline: string
  my_status: MyStatus
  recordable: Recordable
}

export interface SectionState {
  section: Section
  status: Status
  reason: string | null
}

export interface TodayData {
  decision_date: string
  next_trade_date: string | null
  result_visible_at: string | null
  system: {
    /** 产物到齐的时刻，带时区；没到齐为空 */
    artifacts_ready_at: string | null
    /** 服务器判定的晚到 */
    late: boolean
    frozen_sections: number
    total_sections: number
    freeze_state: FreezeState
  }
  cards: Card[]
  /** 各段自己的状态。某段缺失时在这里写明，不拿旧内容顶替 */
  sections: SectionState[]
  /** 不需要你做的事的摘要行 */
  no_action: { text: string; hint: string | null }[]
  /** 空状态要给的原因，由服务器写好 */
  empty_reasons: string[]
  regime: { status: Status; reason: string | null; text: string | null; labels: string[] } | null
  review: { text: string } | null
  /** 失败时的原文，只有站长能看到 */
  failure: { raw: string; runbook: string | null; last_success: string | null } | null
}

export type Did = '照做' | '不照做' | '部分照做'
export type Confidence = '低' | '中' | '高'

export const FALSIFY_CODES = ['below_ma20', 'lag_pool_20d', 'derisk_event', 'miss_guidance'] as const
export type FalsifyCode = (typeof FALSIFY_CODES)[number]

// 请求体里没有任何时间字段。时刻只由服务器写。
export interface ActionRequest {
  idem: string
  item_id: string
  view_ref: ViewRef
  did: Did
  fraction?: number
  falsify_code?: FalsifyCode
  confidence?: Confidence
  client: string
}

export type Timing = '结果可见前' | '结果可见后' | 'late'

export interface ActionReceipt {
  seq: number
  /** 哈希前 8 位 */
  hash: string
  recorded_at: string
  timing: Timing
  /** 是否找到显示回执 */
  seen: boolean
}

export interface SeenRequest {
  ref_kind: string
  ref: string
  item_id: string
  client: string
}

/** 手机自己的连接状态。不来自快照。 */
export interface SyncState {
  online: boolean
  /** 上次同步成功的时刻，带时区；从未同步为空 */
  last_sync_at: string | null
}
