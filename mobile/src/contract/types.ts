// 《接口与权限契约》第 3 节的通用响应格式；后端导出（docs/v2/mobile_export.md）各文件的 data；
// 预登记增补 W3、W4、W13.2 的回执和动作字段。
//
// 状态字段由导出任务写好，手机不改写。手机自己另算一件事：
// 用手机时钟和随快照下发的交易日历算出"今天应有哪个数据日"，数据日早于它就是陈旧。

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

// ---- latest.json：快照入口 ----
export interface Latest {
  schema: number
  data_date: string
  generation: string
  /** 数据日目录，文件路径是 <path>/<树>/<文件> */
  path: string
  index_sha256: string
  generated_at: string
}

// ---- judge/ ----
export interface JudgeStatus {
  data_through: string
  expected_data_date: string
  updated: boolean
  /** 产物到齐的时刻 */
  updated_at: string
  decision_date: string
  next_session: string
  result_visible_at: string
  act_deadline: string
  arrived_after_result_visible: boolean
}

export interface TradingCalendar {
  days: string[]
  through: string
}

export interface Regime {
  state: string
  state_name: string | null
  warmup: boolean
  days_in_state: number | null
}

export interface PaperTier {
  account_ret: number | null
  control_ret: number | null
  account_minus_control: number | null
  account_max_dd: number | null
  control_max_dd: number | null
  avg_exposure: number | null
  n_days: number | null
  n: number | null
  start: string | null
  end: string | null
}

export interface PaperSummary {
  tiers: Record<string, PaperTier>
  tier_note: string | null
}

// ---- research/ ----
export type Section = 'paper_orders' | 'brain' | 'premarket' | 'veto' | 'personal_diagnosis' | 'falsify_hit'

/** 快照里一段的冻结方式。"未冻结"在快照里是该段 status=missing 加标签，不是这个字段的取值 */
export type FrozenState = '实时冻结' | '补建' | '重算版'
/** 界面上的冻结状态：比快照多一个"未冻结" */
export type FreezeState = FrozenState | '未冻结'

export interface ViewRef {
  ref_kind: string
  ref: string
}

/** research/ 里的一条卡片。my_status、recordable 属于每个用户，在 users/ 树里 */
export interface ResearchCard {
  item_id: string
  section: string
  view_ref: ViewRef
  freeze_state: FrozenState
  drift: boolean
  ticker: string | null
  name: string | null
  action: string | null
  side_class: string | null
  rationale: string | null
  evidence_count: number
  labels: string[]
  result_visible_at: string
  act_deadline: string
}

export interface SectionDoc {
  section: string
  decision_date: string
  view_ref: ViewRef
  frozen_at: string
  freeze_state: FrozenState
  drift: boolean
  result_visible_at: string
  act_deadline: string
  /** 合并卡的编号 card:<D>:<段>；只有 paper_orders 一段有 */
  card_id: string | null
  n_items: number
  cards: ResearchCard[]
  context: Record<string, unknown>
}

export interface VetoSummary {
  section: string
  decision_date: string
  frozen_at: string
  freeze_state: FrozenState
  drift: boolean
  n_items: number
}

// ---- ops/ ----
export interface HealthStep {
  id: string
  title: string
  status: Status
  reason: string | null
  as_of: string | null
  expected_as_of: string | null
  arrived_at: string | null
  arrived_after_result_visible: boolean
  last_available: string | null
  labels: string[]
  detail: Record<string, unknown>
}

export interface Health {
  data_date: string
  expected_data_date: string
  stale_trading_days: number
  overall: string
  not_ok: string[]
  exempt_not_ok: string[]
  steps: HealthStep[]
  expected_day: { date: string; status: string; reason: string | null; arrived_at: string | null } | null
}

export interface LedgerDoc {
  n: number
  head: string | null
  hash_ok: boolean
  n_drift: number
  n_user_action: number
  status_verify_ok: boolean | null
}

// ---- users/<uid>/：后端下一阶段才产出，这里的结构是客户端的提议 ----
export type MyStatus = '未记录' | '照做' | '不照做' | '部分照做' | '冲突' | 'late'

export interface Recordable {
  can: boolean
  /** 不能记时的原因，原样显示 */
  reason: string | null
}

export interface UserItemState {
  my_status: MyStatus
  recordable: Recordable
}

export interface UsersToday {
  decision_date: string
  /** 键是条目编号或合并卡编号 */
  items: Record<string, UserItemState>
  /** 个人持仓里需要决定的行，比例版，没有任何金额 */
  personal_cards: ResearchCard[]
}

export type Timing = '结果可见前' | '结果可见后' | 'late'
export type SeenKind = '看到了当前冻结版' | '看到的是旧版' | '没有看到回执'

export interface DecisionItem {
  item_id: string
  title: string
  section: string
  did: Did
  fraction: number | null
  timing: Timing
  seen: SeenKind
  falsify_code: FalsifyCode | null
  confidence: Confidence | null
  seq: number
  hash: string
  /** 个人持仓的动作能记不能打分 */
  scorable: boolean
}

export interface DecisionDay {
  decision_date: string
  pending: number
  recorded: number
  before_visible: number
  late: number
  items: DecisionItem[]
}

export interface DecisionSummary {
  good_good: number
  good_bad: number
  bad_good: number
  bad_bad: number
}

export interface UsersDecisions {
  days: DecisionDay[]
  /** 二乘二表：只有独立决定的个数。比率由服务器在样本够时才给，这里没有比率字段 */
  summary: DecisionSummary | null
}

// ---- 写接口 ----
export type Did = '照做' | '不照做' | '部分照做'
export type Confidence = '低' | '中' | '高'

// 预登记增补 W4 定下的四个取值。改取值要记为事后改动。
export const FALSIFY_CODES = ['below_ma20', 'underperform_pool_20d', 'downgrade_event', 'earnings_miss'] as const
export type FalsifyCode = (typeof FALSIFY_CODES)[number]

/** 幂等编号固定为 32 位小写十六进制（W4） */
export const IDEM_RE = /^[0-9a-f]{32}$/

// 请求体里没有任何时间字段，时刻只由服务器写。
// v1 有意不做自由文字：没有 falsify（自由文字）和 note 两个字段。
// item_id 可以是条目编号，也可以是合并卡编号 card:<D>:<段>；后者由服务器展开成逐条动作。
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

export interface ActionReceipt {
  seq: number
  /** 哈希前 8 位 */
  hash: string
  recorded_at: string
  timing: Timing
  /** 是否找到显示回执 */
  seen: boolean
  /** 合并卡：这次点击由服务器展开成了几条，序号从 seq 起连续 */
  batch_n?: number
}

// 不带停留时长（W3）。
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

export function isMergedCardId(id: string): boolean {
  return id.startsWith('card:')
}
