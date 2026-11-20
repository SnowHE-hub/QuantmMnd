import type { PaperSeries, PaperSummary, ScoreProgress, ScoreRow, StockDoc, StockPrices } from './types'

// 内层 data 的结构校验。手写，不引入依赖。
// 校验不过的内容按失败处理并写明是哪个字段，不去猜、不白屏。

/** 返回 null 表示通过；否则是出问题的字段路径和原因 */
export type Check = (x: unknown, path: string) => string | null

export const str: Check = (x, p) => (typeof x === 'string' ? null : `${p} 不是文字`)
export const num: Check = (x, p) => (typeof x === 'number' && Number.isFinite(x) ? null : `${p} 不是数字`)
export const bool: Check = (x, p) => (typeof x === 'boolean' ? null : `${p} 不是是非值`)
export const anyValue: Check = () => null

export function nullable(c: Check): Check {
  return (x, p) => (x === null ? null : c(x, p))
}

/** 字段可以不出现；出现了就要合规 */
export function optional(c: Check): Check {
  const f: Check = (x, p) => c(x, p)
  ;(f as Check & { optional?: boolean }).optional = true
  return f
}

export function oneOf(...values: string[]): Check {
  return (x, p) => (typeof x === 'string' && values.includes(x) ? null : `${p} 不在允许的取值里`)
}

export function arr(c: Check): Check {
  return (x, p) => {
    if (!Array.isArray(x)) return `${p} 不是列表`
    for (let i = 0; i < x.length; i++) {
      const e = c(x[i], `${p}[${i}]`)
      if (e) return e
    }
    return null
  }
}

export function obj(shape: Record<string, Check>): Check {
  return (x, p) => {
    if (typeof x !== 'object' || x === null || Array.isArray(x)) return `${p} 不是对象`
    const o = x as Record<string, unknown>
    for (const [k, c] of Object.entries(shape)) {
      if (!(k in o)) {
        if ((c as Check & { optional?: boolean }).optional) continue
        return `${p}.${k} 缺失`
      }
      const e = c(o[k], `${p}.${k}`)
      if (e) return e
    }
    return null
  }
}

/** 和 obj 一样，另外不许出现表外的键。用在必须守白名单的地方（持仓比例版） */
export function exact(shape: Record<string, Check>): Check {
  const inner = obj(shape)
  return (x, p) => {
    const e = inner(x, p)
    if (e) return e
    for (const k of Object.keys(x as Record<string, unknown>)) if (!(k in shape)) return `${p}.${k} 不在白名单里`
    return null
  }
}

export function dict(c: Check): Check {
  return (x, p) => {
    if (typeof x !== 'object' || x === null || Array.isArray(x)) return `${p} 不是对象`
    for (const [k, v] of Object.entries(x as Record<string, unknown>)) {
      const e = c(v, `${p}.${k}`)
      if (e) return e
    }
    return null
  }
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
export const date: Check = (x, p) => (typeof x === 'string' && DATE_RE.test(x) ? null : `${p} 不是日期`)
/** 带时区偏移的时刻 */
export const ts: Check = (x, p) =>
  typeof x === 'string' && /(Z|[+-]\d{2}:\d{2})$/.test(x) && !Number.isNaN(new Date(x).getTime()) ? null : `${p} 不是带时区的时刻`

const STATUS = oneOf('ok', 'stale', 'missing', 'failed', 'unknown', 'insufficient')
const FROZEN = oneOf('实时冻结', '补建', '重算版')
const viewRef = obj({ ref_kind: str, ref: str })

export const vLatest = obj({ schema: num, data_date: date, generation: str, path: str, index_sha256: str, generated_at: ts })

export const vJudgeStatus = obj({
  data_through: date,
  expected_data_date: date,
  updated: bool,
  updated_at: ts,
  decision_date: date,
  next_session: date,
  result_visible_at: ts,
  act_deadline: ts,
  arrived_after_result_visible: bool,
})

export const vCalendar = obj({
  days: arr(date),
  through: date,
  due_rule: optional(obj({ tz: str, time: str, day_offset: num, text: nullable(str) })),
})

const liveNow = obj({ expected_as_of: date, due_at: ts, behind: bool, overdue: bool, stale_trading_days: num, calendar_through: date })
export const vSyncLatest = obj({ latest: nullable(vLatest), now: nullable(liveNow) })

export const vRegime = obj({ state: str, state_name: nullable(str), warmup: bool, days_in_state: nullable(num) })

const paperTier = obj({
  account_ret: nullable(num),
  control_ret: nullable(num),
  account_minus_control: nullable(num),
  account_max_dd: nullable(num),
  control_max_dd: nullable(num),
  avg_exposure: nullable(num),
  n_days: nullable(num),
  n: nullable(num),
  start: nullable(str),
  end: nullable(str),
  // 满仓沪深 300 的区间收益（主控 D25）：可以没有、可以是 null；是数时 −0.99 到 99（和序列块里满仓指数净值 0.01 到 100 对应）。between 定义在后面，这里内联
  full_hs300_ret: optional(nullable((x, p) => (typeof x === 'number' && Number.isFinite(x) && x >= -0.99 && x <= 99 ? null : `${p} 不是 −0.99 到 99 之间的数`))),
})
// 图表序列 series、series_note（导出 S1；批次 2.2 的 2.0、主控 D23）：宿主这里任何值都收，块自己的校验在下面的 vPaperSeries。
// 块坏了只当没有数据（paperSeriesOf 返回 null），宿主文件照常显示
export const vPaperSummary = obj({ tiers: dict(paperTier), tier_note: nullable(str), series: optional(anyValue), series_note: optional(anyValue) })

export const vCard = obj({
  item_id: str,
  section: str,
  view_ref: viewRef,
  freeze_state: FROZEN,
  drift: bool,
  ticker: nullable(str),
  name: nullable(str),
  action: nullable(str),
  side_class: nullable(str),
  rationale: nullable(str),
  evidence_count: num,
  labels: arr(str),
  result_visible_at: ts,
  act_deadline: ts,
  detail: optional(dict(anyValue)),
})

export const vSectionDoc = obj({
  section: str,
  decision_date: date,
  view_ref: viewRef,
  frozen_at: ts,
  freeze_state: FROZEN,
  drift: bool,
  result_visible_at: ts,
  act_deadline: ts,
  card_id: nullable(str),
  n_items: num,
  cards: arr(vCard),
  context: dict(anyValue),
})

export const vVetoSummary = obj({ section: str, decision_date: date, frozen_at: ts, freeze_state: FROZEN, drift: bool, n_items: num })

const healthStep = obj({
  id: str,
  title: str,
  status: STATUS,
  reason: nullable(str),
  as_of: nullable(str),
  expected_as_of: nullable(str),
  arrived_at: nullable(str),
  arrived_after_result_visible: bool,
  last_available: nullable(str),
  labels: arr(str),
  detail: dict(anyValue),
})
export const vHealth = obj({
  data_date: date,
  expected_data_date: date,
  stale_trading_days: num,
  overall: str,
  not_ok: arr(str),
  exempt_not_ok: arr(str),
  steps: arr(healthStep),
  expected_day: nullable(obj({ date, status: str, reason: nullable(str), arrived_at: nullable(str) })),
})

export const vLedger = obj({
  n: num,
  head: nullable(str),
  hash_ok: bool,
  n_drift: num,
  n_user_action: num,
  status_verify_ok: nullable(bool),
})

const userItem = obj({
  // 取值不设死：服务器以后加状态（例如部分写入）时原样显示，不让整份文件因此读不出来
  my_status: str,
  recordable: obj({ can: bool, reason: nullable(str) }),
  recorded_items: optional(num),
  total_items: optional(num),
})
export const vUsersToday = obj({
  decision_date: date,
  items: dict(userItem),
  personal_cards: arr(vCard),
  personal_note: nullable(str),
  system: obj({ artifacts_ready_at: nullable(ts), late: bool, frozen_sections: nullable(num), total_sections: nullable(num) }),
  no_action: arr(obj({ text: str, hint: nullable(str) })),
  empty_reasons: arr(str),
  failure: nullable(obj({ raw: nullable(str), runbook: nullable(str), last_success: nullable(str) })),
  review: anyValue,
})

export const vActionReceipt = obj({
  seq: num,
  hash: str,
  recorded_at: ts,
  timing: oneOf('结果可见前', '结果可见后', 'late'),
  seen: bool,
  n: num,
  batch_n: optional(num),
  did: optional(str),
  items: arr(obj({ item_id: str, seq: num, hash: str })),
  replay: bool,
  receipt_where: str,
})

export const vSeenReceipt = obj({ rid: num, recorded_at: ts, first: bool, where: str })

/** 网关响应的外层 */
export const vGwResponse = obj({ status: STATUS, reason: nullable(str), generated_at: str, data: anyValue })

export const vManifest = obj({ tree: str, files: arr(obj({ path: str, sha256: str, bytes: num, status: str })), tree_sha256: str })
export const vIndex = obj({ data_date: date, trees: dict(obj({ manifest: str, manifest_sha256: str, tree_sha256: str, n_files: num })) })

const decisionItem = obj({
  item_id: str,
  title: str,
  // C11.1：后端以后可能直接给结构化字段；有就用，没有就从条目编号和个股目录拼
  ticker: optional(nullable(str)),
  name: optional(nullable(str)),
  action: optional(nullable(str)),
  section: str,
  did: oneOf('照做', '不照做', '部分照做'),
  fraction: nullable(num),
  timing: oneOf('结果可见前', '结果可见后', 'late'),
  seen: oneOf('看到了当前冻结版', '看到的是旧版', '没有看到回执'),
  falsify_code: nullable(oneOf('below_ma20', 'underperform_pool_20d', 'downgrade_event', 'earnings_miss')),
  confidence: nullable(oneOf('低', '中', '高')),
  seq: num,
  hash: str,
  scorable: bool,
  chain: str,
})
export const vUsersDecisions = obj({
  days: arr(obj({ decision_date: date, pending: num, recorded: num, before_visible: num, late: num, items: arr(decisionItem) })),
  summary: nullable(obj({ good_good: num, good_bad: num, bad_good: num, bad_bad: num })),
  summary_note: nullable(str),
  window: obj({ from: date, to: date, trading_days: num }),
  incomplete_batches: num,
  voided_batches: obj({ n: num, n_actions: num }),
  mode: str,
})

// ---- 后端 B5（docs/v2/mobile_export.md 第 12 节） ----

export const vStockIndex = obj({
  decision_date: date,
  stocks: arr(obj({ ticker: str, name: nullable(str), file: str, sections: arr(str), has_pillars: bool })),
  pillars_status: str,
  pillars_reason: nullable(str),
})

const between = (lo: number, hi: number): Check => (x, p) => (typeof x === 'number' && Number.isFinite(x) && x >= lo && x <= hi ? null : `${p} 不在 ${lo} 到 ${hi} 之间`)
const vDriver = obj({ feature: str, subscore: between(0, 1), direction: oneOfNum(-1, 0, 1), contribution: between(-100, 100) })
function oneOfNum(...values: number[]): Check {
  return (x, p) => (typeof x === 'number' && values.includes(x) ? null : `${p} 不在允许的取值里`)
}
const vDim = obj({ name: str, score: nullable(between(-1, 101)), coverage: nullable(between(0, 1)), n_available: nullable(str), drivers: arr(vDriver), reason: nullable(str) })
const vVetoRule = obj({ rule: str, name: str })

export const vStockDoc = obj({
  ticker: str,
  name: nullable(str),
  decision_date: date,
  on_lists: arr(
    obj({
      section: str,
      title: str,
      item_id: str,
      view_ref: viewRef,
      action: nullable(str),
      side_class: nullable(str),
      rationale: nullable(str),
      evidence_count: num,
      freeze_state: FROZEN,
      detail: dict(anyValue),
    }),
  ),
  on_lists_note: nullable(str),
  evidence_note: nullable(str),
  pillars: nullable(
    obj({
      industry_sw_l1: nullable(str),
      in_pool: bool,
      composite_eqw: nullable(between(-1, 101)),
      composite_note: str,
      direction_note: nullable(str),
      raw_value_note: nullable(str),
      dims: dict(vDim),
    }),
  ),
  pillars_reason: nullable(str),
  pillars_source: nullable(str),
  wrong_if: obj({
    system: arr(str),
    stock: obj({
      veto: nullable(obj({ hits: arr(vVetoRule), unknown: arr(vVetoRule), note: nullable(str) })),
      veto_note: nullable(str),
      thin_pillars: arr(str),
      risk_flags: arr(obj({ kind: str, text: str })),
      brain: arr(obj({ action: nullable(str), rationale: nullable(str), item_id: str })),
    }),
    price: anyValue,
    price_note: nullable(str),
    mine_note: nullable(str),
  }),
  prices: anyValue,
  prices_note: nullable(str),
})

export const vScoreboard = obj({
  prereg: str,
  alpha_one_sided: nullable(num),
  z_downgrade: nullable(num),
  rows: arr(
    obj({
      object: str,
      horizon: nullable(str),
      forward_since: nullable(date),
      segment_weeks: nullable(num),
      looks_at_segments: nullable(arr(num)),
      look_boundaries: nullable(dict(num)),
      research_ic: nullable(num),
      breakeven_ic: nullable(num),
      min_weeks_to_decide: nullable(num),
      tier: nullable(str),
      tier_note: nullable(str),
      forward: nullable(num),
      forward_note: nullable(str),
      trials: nullable(num),
      trials_note: nullable(str),
      // 前瞻进度（导出 S1；2.0、D23）：宿主任何值都收，块校验在 vScoreProgress，坏了只当没有数据
      progress: optional(anyValue),
      progress_note: optional(anyValue),
    }),
  ),
  not_available: arr(obj({ object: str, reason: str })),
  order_note: nullable(str),
})

const CELL = oneOf('按时', '晚到', '补跑', '失败', '未运行', '未知')
export const vReconcile = obj({
  promise: arr(str),
  days: arr(
    obj({
      date,
      cell: CELL,
      reason: nullable(str),
      arrived_at: nullable(ts),
      result_visible_at: nullable(ts),
      frozen_ok: nullable(num),
      frozen_sections: nullable(num),
      frozen_backfilled: nullable(num),
    }),
  ),
  n_days: num,
  on_time: num,
  by_cell: dict(num),
  frozen_note: nullable(str),
  cell_note: nullable(str),
})

// 持仓比例版：键恰好是白名单 hr-1 里的那几个，多一个键（例如任何金额字段）整份拒收（裁决 D3）
const TICKER_RE = /^\d{6}\.(SH|SZ|BJ)$/
const vTicker: Check = (x, p) => (typeof x === 'string' && TICKER_RE.test(x) ? null : `${p} 不是股票代码`)
const rowShape = {
  ticker: vTicker,
  name: str,
  weight_pct: nullable(between(0, 100)),
  holding_days: nullable((x: unknown, p: string) => (typeof x === 'number' && Number.isInteger(x) && x >= 0 && x <= 36500 ? null : `${p} 不是持有天数`)),
  action: str,
}
// hr-2（后端 v2/app-backend-b7，预登记 W21、W22）多一个 rules：触发的规则编号，只有编号。R 后面只有一位数字（可以再跟一个 b），
// 下划线之后只许小写字母和下划线，编号里不许再有数字；最多 20 个，不重复（照后端 ratio.RULE_RE、MAX_RULES）
const RULE_RE = /^R\db?_[a-z_]{1,40}$/
const vRules: Check = (x, p) => {
  if (!Array.isArray(x)) return `${p} 不是列表`
  if (x.length > 20) return `${p} 超过 20 个`
  if (new Set(x).size !== x.length) return `${p} 有重复`
  for (let i = 0; i < x.length; i++) if (typeof x[i] !== 'string' || !RULE_RE.test(x[i])) return `${p}[${i}] 不是规则编号`
  return null
}
const vHoldingRowHr1 = exact(rowShape)
const vHoldingRowHr2 = exact({ ...rowShape, rules: vRules })
/** 页面：白名单 hr-1 的行恰好五个键；hr-2 的行恰好六个键（多 rules）。别的版本号不认 */
export const vHoldingsPage: Check = (x, p) => {
  const w = (x as { whitelist?: unknown } | null)?.whitelist
  if (w === 'hr-2') return exact({ as_of: date, whitelist: oneOf('hr-2'), holdings: arr(vHoldingRowHr2) })(x, p)
  return exact({ as_of: date, whitelist: oneOf('hr-1'), holdings: arr(vHoldingRowHr1) })(x, p)
}
// 记录编号和摘要只许约定的字符集和长度（Judge C5 复核的 F-1）：它们不显示，但会落地，不能借它们夹带文字
const pattern = (re: RegExp, what: string): Check => (x, p) => (typeof x === 'string' && re.test(x) ? null : `${p} 不是${what}`)
const vRowId = pattern(/^pv:[0-9a-f]{16}:[0-9a-f]{16}$/, '记录编号（pv:16 位十六进制:16 位十六进制）')
const vDigest = pattern(/^[0-9a-f]{64}$/, '64 位十六进制的摘要')
export const vHoldingsData = exact({
  page: vHoldingsPage,
  page_raw: str,
  view: nullable(exact({ page: oneOf('diagnosis_ratio'), decision_date: date, digest: vDigest })),
  items: arr(exact({ ticker: vTicker, decision_item_id: vRowId })),
  recordable: bool,
  notes: arr(str),
})

// ============================================================================ 图表三块（批次 2.2 的 2.0；规格 5.8；主控 D23）
// 导出契约：qmv2-series-be 的 docs/v2/mobile_export_series.md（112cdb1）第 2–5 节。
// 这三块校验不过，只当这一块没有数据：宿主文件的校验不受影响，图不画，显示对应的 *_note。
// 页面只经下面三个取块函数拿块，不直接读原始字段。

/** 0 到 100000 的整数（期数、天数、点数） */
const count: Check = (x, p) => (typeof x === 'number' && Number.isInteger(x) && x >= 0 && x <= 100000 ? null : `${p} 不是 0 到 100000 的整数`)
/** 净值、满仓指数：0.01 到 100 */
const navNum = between(0.01, 100)
/** 回撤（%）：−100 到 0 */
const ddNum = between(-100, 0)
/** 个股涨跌幅（%）：−99.99 到 5000 */
const pctNum = between(-99.99, 5000)

/** 日期字符串，严格升序、不重复 */
const ascendingDates: Check = (x, p) => {
  const e = arr(date)(x, p)
  if (e) return e
  const d = x as string[]
  for (let i = 1; i < d.length; i++) if (!(d[i] > d[i - 1])) return `${p}[${i}] 没有比前一天晚`
  return null
}

/** 一条等长的数列 */
function line(c: Check, n: number): Check {
  return (x, p) => {
    const e = arr(c)(x, p)
    if (e) return e
    return (x as unknown[]).length === n ? null : `${p} 有 ${(x as unknown[]).length} 个点，日期有 ${n} 个`
  }
}

/** 纸面序列（规格 5.8 第一行；契约第 2 节） */
export const vPaperSeries: Check = (x, p) => {
  const shape = obj({
    base: num,
    dates: ascendingDates,
    tiers: dict(anyValue),
    full_index_name: nullable(str),
    // 契约里首尾日期恒为日期；类型写的是 string，这里就要校验成日期（Judge 2.0 的 P2-2）
    start: date,
    end: date,
    n_days: count,
    n_points: count,
    sampled_every: count,
    extra_points: count,
    max_points: count,
  })(x, p)
  if (shape) return shape
  const s = x as { dates: string[]; tiers: Record<string, unknown>; n_points: number; sampled_every: number; max_points: number }
  const n = s.dates.length
  if (s.n_points !== n) return `${p}.n_points 是 ${s.n_points}，日期有 ${n} 个`
  if (n > 260) return `${p} 有 ${n} 个点，超过 260`
  if (n > s.max_points) return `${p} 有 ${n} 个点，超过 max_points`
  if (s.sampled_every < 1) return `${p}.sampled_every 小于 1`
  for (const [k, t] of Object.entries(s.tiers)) {
    const e = obj({
      account: line(navNum, n),
      control: line(navNum, n),
      account_dd_pct: line(ddNum, n),
      control_dd_pct: line(ddNum, n),
      full_index: nullable(line(navNum, n)),
    })(t, `${p}.tiers.${k}`)
    if (e) return e
  }
  return null
}

const MARK_SECTIONS = ['premarket', 'paper_orders', 'brain']

/** 个股涨跌幅（规格 5.8 第二行；契约第 3 节） */
export const vStockPrices: Check = (x, p) => {
  const shape = obj({
    kind: oneOf('pct_from_first'),
    dates: ascendingDates,
    pct: arr(pctNum),
    window_days: count,
    n_points: count,
    through: date,
    complete: bool,
    marks: arr(
      obj({
        date,
        sections: (y, q) => (Array.isArray(y) && y.length > 0 && y.every((v) => typeof v === 'string' && MARK_SECTIONS.includes(v)) ? null : `${q} 不是 premarket、paper_orders、brain 里的几个`),
      }),
    ),
  })(x, p)
  if (shape) return shape
  const s = x as { dates: string[]; pct: number[]; n_points: number; marks: unknown[] }
  const n = s.dates.length
  if (s.pct.length !== n) return `${p}.pct 有 ${s.pct.length} 个点，日期有 ${n} 个`
  if (n < 2 || n > 60) return `${p} 有 ${n} 个点，不在 2 到 60 之间`
  if (s.n_points !== n) return `${p}.n_points 是 ${s.n_points}，日期有 ${n} 个`
  if (s.marks.length > 60) return `${p}.marks 有 ${s.marks.length} 个，超过 60`
  return null
}

const vLook = obj({ k: count, at: count, due: nullable(date) })

/** 记分牌进度（规格 5.8 第三行；契约第 4 节） */
export const vScoreProgress: Check = (x, p) => {
  const shape = obj({ unit: str, elapsed: count, matured: count, total: count, looks: arr(vLook), min_periods: count, next_look: nullable(vLook) })(x, p)
  if (shape) return shape
  const s = x as { elapsed: number; matured: number; total: number; looks: { at: number }[] }
  if (s.matured > s.elapsed) return `${p}.matured 大于 elapsed`
  if (s.looks.length === 0) return `${p}.looks 是空的`
  for (let i = 1; i < s.looks.length; i++) if (!(s.looks[i].at > s.looks[i - 1].at)) return `${p}.looks[${i}].at 没有递增`
  if (s.looks[s.looks.length - 1].at !== s.total) return `${p}.looks 最后一个不等于 total`
  return null
}

/** 取一块：校验通过给块，不过给 null 和原因（原因只给测试和开发看，不上页面）；说明是文字才给 */
export interface ChartBlock<T> {
  block: T | null
  note: string | null
  problem: string | null
}

function chartBlock<T>(x: unknown, note: unknown, check: Check, path: string): ChartBlock<T> {
  const n = typeof note === 'string' ? note : null
  if (x === undefined || x === null) return { block: null, note: n, problem: null }
  const problem = check(x, path)
  return problem ? { block: null, note: n, problem } : { block: x as T, note: n, problem: null }
}

/**
 * 主控 D26：序列块自带的交易日序号 td。合规 = 数组、与 dates 等长、全是整数、第一个是 0、严格递增、最后一项不超过 100000（P3-31）。
 * 合规返回它；没有或不合规返回 null（不合规只丢掉 td，块照收，横轴退回 D24 的日历或下标等距）
 */
export function tdOf(td: unknown, n: number): number[] | null {
  if (!Array.isArray(td) || td.length !== n || n === 0) return null
  for (let i = 0; i < n; i++) {
    const v = td[i] as unknown
    if (typeof v !== 'number' || !Number.isInteger(v)) return null
    if (i === 0 ? v !== 0 : !(v > (td[i - 1] as number))) return null
  }
  // P3-31：上限和块里其他计数一样，最后一项（最大）不超过 100000
  if ((td[n - 1] as number) > 100000) return null
  return td as number[]
}

/** 块里的 td 不合规时返回去掉 td 的副本；合规或没有时原样返回 */
function withTd<T extends { dates: string[]; td?: number[] }>(b: ChartBlock<T>): ChartBlock<T> {
  if (!b.block || b.block.td === undefined || tdOf(b.block.td, b.block.dates.length)) return b
  const copy = { ...b.block }
  delete copy.td
  return { ...b, block: copy }
}

/** 纸面页的净值序列 */
export function paperSeriesOf(d: PaperSummary): ChartBlock<PaperSeries> {
  return withTd(chartBlock<PaperSeries>(d.series, d.series_note, vPaperSeries, 'data.series'))
}

/** 个股详情的涨跌幅 */
export function stockPricesOf(d: StockDoc): ChartBlock<StockPrices> {
  return withTd(chartBlock<StockPrices>(d.prices, d.prices_note, vStockPrices, 'data.prices'))
}

/** 记分牌一行的进度 */
export function rowProgressOf(r: ScoreRow): ChartBlock<ScoreProgress> {
  return chartBlock<ScoreProgress>(r.progress, r.progress_note, vScoreProgress, 'row.progress')
}
