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
      if (!(k in o)) return `${p}.${k} 缺失`
      const e = c(o[k], `${p}.${k}`)
      if (e) return e
    }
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

export const vCalendar = obj({ days: arr(date), through: date })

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
  my_status: oneOf('未记录', '照做', '不照做', '部分照做', '冲突', 'late'),
  recordable: obj({ can: bool, reason: nullable(str) }),
})
export const vUsersToday = obj({ decision_date: date, items: dict(userItem), personal_cards: arr(vCard) })

const decisionItem = obj({
  item_id: str,
  title: str,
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
})
export const vUsersDecisions = obj({
  days: arr(obj({ decision_date: date, pending: num, recorded: num, before_visible: num, late: num, items: arr(decisionItem) })),
  summary: nullable(obj({ good_good: num, good_bad: num, bad_good: num, bad_bad: num })),
})
