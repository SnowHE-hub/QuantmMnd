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
})
export const vPaperSummary = obj({ tiers: dict(paperTier), tier_note: nullable(str) })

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
