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

/** 数据应到的时刻：某个交易日的数据应在 tz 时区、往后 day_offset 天的 time 之前到齐 */
export interface DueRule {
  tz: string
  /** HH:MM 或 HH:MM:SS */
  time: string
  day_offset: number
  text: string | null
}

export interface TradingCalendar {
  days: string[]
  through: string
  /** 旧快照里可能没有；没有时用缺省规则（悉尼次日 07:30） */
  due_rule?: DueRule
}

/** sync/latest 响应里按服务器现在的时刻算的应到日 */
export interface LiveNow {
  expected_as_of: string
  due_at: string
  behind: boolean
  overdue: boolean
  stale_trading_days: number
  calendar_through: string
}

export interface SyncLatest {
  latest: Latest | null
  now: LiveNow | null
  server_time?: string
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
  /** 满仓沪深 300 的区间收益（主控 D25）；旧文件没有，这一档没有成交时是 null */
  full_hs300_ret?: number | null
}

export interface PaperSummary {
  tiers: Record<string, PaperTier>
  tier_note: string | null
  /**
   * 图表序列（导出 S1，契约 mobile_export_series.md 第 2 节；批次 2.2 的 2.0、主控 D23）。没校验之前不假装有类型：
   * 只能经 contract/validate.ts 的 paperSeriesOf 取，校验不过当作没有数据。旧格式没有这两个键
   */
  series?: unknown
  series_note?: unknown
}

/** 纸面一档的序列：都和 dates 等长；full_index 这一档没有成交时是 null */
export interface PaperSeriesTier {
  account: number[]
  control: number[]
  account_dd_pct: number[]
  control_dd_pct: number[]
  full_index: number[] | null
}

/** judge/paper_summary.json 的 data.series（校验过的） */
export interface PaperSeries {
  base: number
  dates: string[]
  /** 键是化名 paper_a、paper_b、paper_c（D23：依次是一档、二档、三档） */
  tiers: Record<string, PaperSeriesTier>
  full_index_name: string | null
  start: string
  end: string
  n_days: number
  n_points: number
  sampled_every: number
  extra_points: number
  max_points: number
  /** 主控 D26：每个点距第一个点相隔几个交易日（从 0 起、严格递增、与 dates 等长）。可选；不合规时取块函数会去掉它 */
  td?: number[]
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
  /** 该段白名单里的细节（盘前候选有排名、ENS 百分位、合成分等）。键随段不同，页面只显示认得的几项 */
  detail?: Record<string, unknown>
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

// ---- 用户树（网关路径里写 me）。today.json 和 decisions.json 都由后端导出（docs/v2/mobile_gateway.md 6.2、decision_ledger_users.md 第 5 节） ----
// 部分写入：合并卡里有的条目有记录、有的没有（增补 W16.4）。这时带 recorded_items 和 total_items，界面写"已记 x/y 条"，不当成照做。
// 服务器以后给出别的取值时原样显示，不当成照做。
export type MyStatus = '未记录' | '照做' | '不照做' | '部分照做' | '冲突' | 'late' | '部分写入' | (string & {})

export interface Recordable {
  can: boolean
  /** 不能记时的原因，原样显示 */
  reason: string | null
}

export interface UserItemState {
  my_status: MyStatus
  recordable: Recordable
  /** 只有合并卡带：已有记录的条目数和总条目数 */
  recorded_items?: number
  total_items?: number
}

export interface UsersToday {
  decision_date: string
  /** 键是条目编号或合并卡编号。空的合并卡和盘前候选不在里面 */
  items: Record<string, UserItemState>
  /** v1 的快照里永远是空数组：持仓比例版另走内存同步，本阶段不接 */
  personal_cards: ResearchCard[]
  personal_note: string | null
  system: {
    /** 夜间生产完成的时刻；没完成为空 */
    artifacts_ready_at: string | null
    /** 是否晚于结果可见 */
    late: boolean
    frozen_sections: number | null
    total_sections: number | null
  }
  /** 不需要你做的事，由服务器写好 */
  no_action: { text: string; hint: string | null }[]
  /** 只在没有任何可记录项时给 */
  empty_reasons: string[]
  failure: { raw: string | null; runbook: string | null; last_success: string | null } | null
  /** 复盘：现在没有来源，恒为空 */
  review: unknown
}

export type Timing = '结果可见前' | '结果可见后' | 'late'
export type SeenKind = '看到了当前冻结版' | '看到的是旧版' | '没有看到回执'

export interface DecisionItem {
  item_id: string
  title: string
  /** C11.1：后端以后可能给的结构化字段（代码、名称、动作代号）；没有时手机从条目编号和个股目录拼 */
  ticker?: string | null
  name?: string | null
  action?: string | null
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
  /** 这条记录在哪条链上：主链，或用户链 */
  chain: string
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
  /** 二乘二表：只有独立决定的个数。比率由服务器在样本够时才给，这里没有比率字段。现在恒为空 */
  summary: DecisionSummary | null
  /** summary 为空的原因，原样显示。summary 为空时不准显示成 0 */
  summary_note: string | null
  window: { from: string; to: string; trading_days: number }
  /** 没写完的批的个数 */
  incomplete_batches: number
  /** 已经作废的批：个数和动作条数 */
  voided_batches: { n: number; n_actions: number }
  /** 现在读的是哪种模式：主链加网关日志，或用户链 */
  mode: string
}

// ---- 写接口 ----
export type Did = '照做' | '不照做' | '部分照做'
/** C13 持仓行为确认的回答（后端 D1 事后改动 30.3）：只在带 act_type 的动作里用 */
export type ActualDid = '确认' | '不是我做的'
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

/**
 * C13：持仓行为确认的动作请求（后端 D1 事后改动 30、mobile_gateway.md 6.6）。和 ActionRequest 走同一个接口 POST /m/v1/me/actions，
 * 多 act_type、derived 两个固定值，did 只有确认、不是我做的，note 是可不填的一句理由；不带比例、证伪条件、信心
 */
export interface ActualActionRequest {
  idem: string
  item_id: string
  view_ref: ViewRef
  did: ActualDid
  act_type: '实际执行'
  derived: '由持仓变化推出'
  note?: string
  client: string
}

export interface ActionReceipt {
  /** 这批第一条的序号 */
  seq: number
  /** 这批第一条的哈希前 8 位 */
  hash: string
  recorded_at: string
  timing: Timing
  /** 是否找到显示回执 */
  seen: boolean
  /** 这批几条。合并卡由服务器展开，单条是 1 */
  n: number
  /** 同 n。后端 B3 起带这个字段 */
  batch_n?: number
  /**
   * 预留：重放时服务器第一次收到的 did。后端答应在重放的响应里带上，字段名以后端定的为准（现在按 did 读）。
   * 有了它，用户链模式下"同一个编号内容不同"就能和正常重放分开。没有这个字段时照旧。
   */
  did?: string
  items: { item_id: string; seq: number; hash: string }[]
  /** 是不是同一个幂等编号的重放（没有新增） */
  replay: boolean
  /** 回执记在哪里。退路期间是网关日志，不在链上 */
  receipt_where: string
}

export interface SeenReceipt {
  rid: number
  recorded_at: string
  /** 同一版本的同一张卡只记第一次 */
  first: boolean
  where: string
}

/** 网关写接口和 sync/latest 的响应外层。比快照文件的外层少几个字段，多一个 code */
export interface GwResponse<T> {
  status: Status
  reason: string | null
  code?: string | null
  generated_at: string
  data: T | null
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
  /** 这次打开应用之后同步成功了几次。时刻只精确到秒，靠它分辨"又同步成功了一次" */
  n_synced?: number
}

export function isMergedCardId(id: string): boolean {
  return id.startsWith('card:')
}

// ---- 后端 B5：个股详情、记分牌、系统承诺对账（docs/v2/mobile_export.md 第 12 节） ----

/** research/stocks.json：个股详情的目录 */
export interface StockIndex {
  decision_date: string
  stocks: { ticker: string; name: string | null; file: string; sections: string[]; has_pillars: boolean }[]
  pillars_status: string
  pillars_reason: string | null
}

export interface PillarDriver {
  feature: string
  subscore: number
  direction: number
  contribution: number
}

export interface PillarDim {
  name: string
  score: number | null
  coverage: number | null
  n_available: string | null
  drivers: PillarDriver[]
  reason: string | null
}

export interface StockOnList {
  section: string
  title: string
  item_id: string
  view_ref: ViewRef
  action: string | null
  side_class: string | null
  rationale: string | null
  evidence_count: number
  freeze_state: FrozenState
  detail: Record<string, unknown>
}

export interface VetoRule {
  rule: string
  name: string
}

/** research/stock_<代码>.json */
export interface StockDoc {
  ticker: string
  name: string | null
  decision_date: string
  on_lists: StockOnList[]
  on_lists_note: string | null
  evidence_note: string | null
  pillars: {
    industry_sw_l1: string | null
    in_pool: boolean
    composite_eqw: number | null
    composite_note: string
    direction_note: string | null
    raw_value_note: string | null
    dims: Record<string, PillarDim>
  } | null
  pillars_reason: string | null
  pillars_source: string | null
  wrong_if: {
    system: string[]
    stock: {
      veto: { hits: VetoRule[]; unknown: VetoRule[]; note: string | null } | null
      veto_note: string | null
      thin_pillars: string[]
      risk_flags: { kind: string; text: string }[]
      brain: { action: string | null; rationale: string | null; item_id: string }[]
    }
    price: unknown
    price_note: string | null
    mine_note: string | null
  }
  /** 近 60 个交易日涨跌幅（导出 S1，契约第 3 节）。只能经 stockPricesOf 取，校验不过当作没有数据 */
  prices: unknown
  prices_note: string | null
}

/** 个股走势上的一个标记：这一天出现在哪几段冻结卡片上 */
export interface PriceMark {
  date: string
  sections: ('premarket' | 'paper_orders' | 'brain')[]
}

/** research/stock_<代码>.json 的 data.prices（校验过的）：相对窗口第一天的涨跌幅（%），不是价位 */
export interface StockPrices {
  kind: 'pct_from_first'
  dates: string[]
  pct: number[]
  window_days: number
  n_points: number
  through: string
  complete: boolean
  marks: PriceMark[]
  /** 主控 D26：同 PaperSeries.td */
  td?: number[]
}

/** judge/scoreboard.json 的一行：只有预登记写定的常数 */
export interface ScoreRow {
  object: string
  horizon: string | null
  forward_since: string | null
  segment_weeks: number | null
  looks_at_segments: number[] | null
  look_boundaries: Record<string, number> | null
  research_ic: number | null
  breakeven_ic: number | null
  min_weeks_to_decide: number | null
  tier: string | null
  tier_note: string | null
  forward: number | null
  forward_note: string | null
  trials: number | null
  trials_note: string | null
  /** 前瞻进度（导出 S1，契约第 4 节）。只能经 rowProgressOf 取，校验不过当作没有数据；旧格式没有这两个键 */
  progress?: unknown
  progress_note?: unknown
}

/** 进度里的一个看点：段数 k、对应的期数 at、到期日（日历够不着是 null） */
export interface ProgressLook {
  k: number
  at: number
  due: string | null
}

/** judge/scoreboard.json 一行的 progress（校验过的） */
export interface ScoreProgress {
  unit: string
  elapsed: number
  matured: number
  total: number
  looks: ProgressLook[]
  min_periods: number
  next_look: ProgressLook | null
}

export interface Scoreboard {
  prereg: string
  alpha_one_sided: number | null
  z_downgrade: number | null
  rows: ScoreRow[]
  not_available: { object: string; reason: string }[]
  order_note: string | null
}

/** 系统承诺对账的六种格子 */
export const RECONCILE_CELLS = ['按时', '晚到', '补跑', '失败', '未运行', '未知'] as const
export type ReconcileCell = (typeof RECONCILE_CELLS)[number]

export interface ReconcileDay {
  date: string
  cell: ReconcileCell
  reason: string | null
  arrived_at: string | null
  result_visible_at: string | null
  frozen_ok: number | null
  frozen_sections: number | null
  frozen_backfilled: number | null
}

/** judge/reconcile_system.json */
export interface ReconcileSystem {
  promise: string[]
  days: ReconcileDay[]
  n_days: number
  on_time: number
  by_cell: Record<string, number>
  frozen_note: string | null
  cell_note: string | null
}

/** 诊断动作的全部取值，照后端 quantmind/v2/exits/schema.py 的 ACTIONS（持仓比例版的 action 只能是其中之一） */
export const HOLD_ACTIONS = ['坚定持有', '分批止盈', '止损卖出', '逻辑证伪清仓', '弱转强加仓', '换股调仓'] as const

/** 站长持仓的比例版里的一行（白名单 hr-1）：只有这五个字段，没有任何金额（裁决 D3） */
export interface HoldingRow {
  ticker: string
  name: string
  weight_pct: number | null
  holding_days: number | null
  action: string
  /** 白名单 hr-2 才有：触发的规则编号（只有编号，没有说明文字）。页面不显示它 */
  rules?: string[]
}

/** GET /m/v1/me/holdings_ratio.json 的 data（mobile_gateway.md 6.4） */
export interface HoldingsRatioData {
  page: { as_of: string; whitelist: string; holdings: HoldingRow[] }
  page_raw: string
  view: { page: string; decision_date: string; digest: string } | null
  items: { ticker: string; decision_item_id: string }[]
  recordable: boolean
  notes: string[]
}

/** 持仓比例版文件的外层。和快照文件不同：没有 expected_as_of、labels、notes；网关没有文件时只回 status、reason、data */
export interface HoldingsRatioDoc {
  status: Status
  reason: string | null
  as_of: string | null
  generated_at: string | null
  source: string | null
  data: HoldingsRatioData | null
}
