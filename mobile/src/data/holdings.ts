import { lagOf, type PhoneExpected } from '../contract/calendar'
import type { HoldingsRatioData, HoldingsRatioDoc, Status } from '../contract/types'
import { HOLD_ACTIONS, STATUSES } from '../contract/types'
import { findViolation } from '../contract/privacy'
import { jsonShapeProblem } from '../contract/strictJson'
import { vHoldingsData } from '../contract/validate'
import type { ViewState } from '../contract/viewState'

// 站长持仓的比例版（后端 B5，mobile_gateway.md 6.4）。
//
// 它不在快照里：单独一条路由 GET /m/v1/me/holdings_ratio.json，文件在家里电脑的内存文件系统上，电脑重启后暂时没有。
// 手机上的规矩：
// - 只收白名单 hr-1 的五个字段（代码、名称、占比、持有天数、动作）。外层或 data 里多出任何一个键，整份拒收、不落地（裁决 D3：
//   不能让任何金额字段借着"多一个键"进到手机存储里）。
// - data.page_raw 是 page 的原文，要和 page 对得上（同一份内容），对不上整份拒收。原样保存这个字符串。
// - 和快照分开同步、分开缓存（同样加密、同样 24 小时）。
// - 陈旧的判断与快照相同：拿 as_of 和手机算出的应到日比。

/** 加密落地的那一份：原始字节（文字）和取到的时刻 */
export interface HoldingsCache {
  v: 1
  fetched_at: string
  raw: string
}

const TOP_KEYS = new Set(['schema_version', 'status', 'reason', 'as_of', 'generated_at', 'source', 'data'])

function same(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  if (Array.isArray(a)) return a.length === (b as unknown[]).length && a.every((x, i) => same(x, (b as unknown[])[i]))
  const ka = Object.keys(a as object)
  const kb = Object.keys(b as object)
  return ka.length === kb.length && ka.every((k) => k in (b as object) && same((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]))
}

const MAX_ROWS = 500

/**
 * 页面的值（Judge C5 的 I-7），照后端 ratio.check_page：行数不超过 500；代码不重复；名称不超过 40 字；
 * 占比是一位小数；动作只能是诊断动作之一（不超过 20 字）；整页过金额样式的检查（findViolation）。
 * 键、类型、范围已经由 vHoldingsData 查过。返回 null 表示通过，否则是原因
 */
export function checkHoldingsPage(page: HoldingsRatioData['page']): string | null {
  const rows = page.holdings
  if (rows.length > MAX_ROWS) return '行数超过 500'
  const seen = new Set<string>()
  for (const r of rows) {
    if (seen.has(r.ticker)) return `代码重复（${r.ticker}）`
    seen.add(r.ticker)
    if ([...r.name].length > 40) return `${r.ticker} 的名称超过 40 字`
    if (r.weight_pct !== null && Math.round(r.weight_pct * 10) / 10 !== r.weight_pct) return `${r.ticker} 的占比不是一位小数`
    if (!(HOLD_ACTIONS as readonly string[]).includes(r.action)) return `${r.ticker} 的动作不在诊断动作里`
  }
  const v = findViolation(page, '$.data.page')
  return v ? `有金额样式的内容：${v}` : null
}

/** 解析并核对。返回文件，或者拒收的原因（拒收的不落地、不显示） */
export function parseHoldings(raw: string): { ok: true; doc: HoldingsRatioDoc } | { ok: false; reason: string } {
  // 重复的键：JSON.parse 会悄悄取后一个，前一个原样留在原文里落地。出现了就整份不要
  const shape = jsonShapeProblem(raw)
  if (shape) return { ok: false, reason: `持仓比例版${shape}，整份没有保存` }
  let x: unknown
  try {
    x = JSON.parse(raw)
  } catch {
    return { ok: false, reason: '持仓比例版的内容不是合法的 JSON，没有保存' }
  }
  if (typeof x !== 'object' || x === null || Array.isArray(x)) return { ok: false, reason: '持仓比例版的外层不是对象，没有保存' }
  const o = x as Record<string, unknown>
  for (const k of Object.keys(o)) if (!TOP_KEYS.has(k)) return { ok: false, reason: `持仓比例版的外层有白名单之外的字段（${k}），整份没有保存` }
  if (typeof o.status !== 'string' || !(STATUSES as readonly string[]).includes(o.status)) return { ok: false, reason: '持仓比例版没有合规的状态字段，没有保存' }
  if (!(o.reason === null || o.reason === undefined || typeof o.reason === 'string')) return { ok: false, reason: '持仓比例版的原因字段不对，没有保存' }
  if (!(o.source === null || o.source === undefined || typeof o.source === 'string')) return { ok: false, reason: '持仓比例版的来源字段不对，没有保存' }
  // 外层的文字（原因、来源）同样不许有金额样式
  const outer = findViolation({ reason: o.reason ?? null, source: o.source ?? null })
  if (outer) return { ok: false, reason: `持仓比例版的外层有金额样式的内容（${outer}），整份没有保存` }
  const status = o.status as Status
  const doc: HoldingsRatioDoc = {
    status,
    reason: typeof o.reason === 'string' ? o.reason : null,
    as_of: typeof o.as_of === 'string' ? o.as_of : null,
    generated_at: typeof o.generated_at === 'string' ? o.generated_at : null,
    source: typeof o.source === 'string' ? o.source : null,
    data: null,
  }
  if (o.data === null || o.data === undefined) {
    if (status === 'ok') return { ok: false, reason: '持仓比例版说没问题，却没有内容，没有保存' }
    return { ok: true, doc }
  }
  if (status !== 'ok') return { ok: false, reason: '持仓比例版不是 ok 却带着内容，没有保存' }
  const err = vHoldingsData(o.data, 'data')
  if (err) return { ok: false, reason: `持仓比例版的字段不是白名单里的那几个，整份没有保存（${err}）` }
  const data = o.data as HoldingsRatioData
  const pageErr = checkHoldingsPage(data.page)
  if (pageErr) return { ok: false, reason: `持仓比例版的内容不合规矩（${pageErr}），整份没有保存` }
  const notesErr = findViolation(data.notes, '$.data.notes')
  if (notesErr) return { ok: false, reason: `持仓比例版的说明里有金额样式的内容（${notesErr}），整份没有保存` }
  const shapeRaw = jsonShapeProblem(data.page_raw)
  if (shapeRaw) return { ok: false, reason: `持仓比例版的 page_raw ${shapeRaw}，整份没有保存` }
  let fromRaw: unknown
  try {
    fromRaw = JSON.parse(data.page_raw)
  } catch {
    return { ok: false, reason: '持仓比例版的 page_raw 不是合法的 JSON，没有保存' }
  }
  if (!same(fromRaw, data.page)) return { ok: false, reason: '持仓比例版的 page_raw 和 page 对不上，没有保存' }
  if (doc.as_of !== data.page.as_of) return { ok: false, reason: '持仓比例版外层的日期和页面里的日期不一致，没有保存' }
  if (data.view !== null && data.items.length !== data.page.holdings.length) return { ok: false, reason: '持仓比例版的记录编号和持仓行对不上，没有保存' }
  // 记录编号和持仓行一一对应、次序相同；编号的前 16 位是摘要的前 16 位（mobile_gateway.md 6.4）
  if (data.view === null && data.items.length > 0) return { ok: false, reason: '持仓比例版没有旁路事件却带着记录编号，没有保存' }
  for (let i = 0; i < data.items.length; i++) {
    const it = data.items[i]
    if (it.ticker !== data.page.holdings[i].ticker) return { ok: false, reason: '持仓比例版的记录编号和持仓行的次序对不上，没有保存' }
    if (data.view !== null && it.decision_item_id.slice(3, 19) !== data.view.digest.slice(0, 16)) return { ok: false, reason: '持仓比例版的记录编号和摘要对不上，没有保存' }
  }
  return { ok: true, doc: { ...doc, data } }
}

/** 持仓页的显示状态。规则与快照文件相同：缺就是缺；数据日落后、过了应到时刻就是陈旧 */
export function holdingsView(doc: HoldingsRatioDoc | null, phone: PhoneExpected): ViewState {
  if (doc === null) return { kind: 'missing', reason: '手机上没有持仓比例版：还没有从家里的电脑取到，或者缓存已经超过 24 小时被清掉' }
  if (doc.status === 'failed') return { kind: 'failed', reason: doc.reason ?? '持仓比例版生成失败，电脑没有写原因' }
  if (doc.status === 'unknown') return { kind: 'unknown', reason: doc.reason ?? '查不到持仓比例版的状态' }
  if (doc.status === 'missing' || doc.data === null) return { kind: 'missing', reason: doc.reason ?? '家里的电脑上没有持仓比例版，电脑没有写原因' }
  if (doc.as_of === null) return { kind: 'unknown', reason: '持仓比例版没有写明是哪天的行情，不能当作最新内容显示' }
  if (!phone.ok) return { kind: 'unknown', reason: phone.reason }
  if (doc.as_of > phone.expected) return { kind: 'unknown', reason: `持仓比例版的日期 ${doc.as_of} 晚于手机算出的应到日 ${phone.expected}，手机时间可能不对` }
  const lag = lagOf(doc.as_of, phone.expected, phone)
  if (lag.overdue || doc.status === 'stale') {
    return { kind: 'stale', asOf: doc.as_of, expected: phone.expected, reason: doc.status === 'stale' ? doc.reason : '诊断用的行情没有更新到应有的日期', by: doc.status === 'stale' ? 'server' : 'phone' }
  }
  return lag.behind ? { kind: 'ok', pending: { expected: phone.expected, dueAt: lag.dueAt } } : { kind: 'ok' }
}
