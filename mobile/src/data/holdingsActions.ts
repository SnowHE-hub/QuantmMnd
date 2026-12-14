import { findViolation } from '../contract/privacy'
import { jsonShapeProblem } from '../contract/strictJson'
import type { ActionReceipt, ActualActionRequest, ActualDid, ViewRef } from '../contract/types'

// C13 持仓行为（后端预登记 C13_holdings_actions.md；mobile_gateway.md 6.6）。
//
// 家里的电脑拿持仓库前一交易日和决策日两天的股数比方向，推出"昨天你做了什么"：买入、卖出、未动。
// 文件里只有方向：没有股数、金额、成本、价格、变化幅度，也不分新建、加仓、清仓、减仓。未动的不出条目，只给只数。
// 手机上的规矩和持仓比例版一样：键逐个按白名单核对，多一个、少一个都整份拒收、不落地；page_raw 要和 page 对得上；
// 单独一条路由 GET /m/v1/me/holdings_actions.json，单独加密缓存 24 小时。

export const ACTUAL_ACTIONS = ['买入', '卖出'] as const
export type ActualAction = (typeof ACTUAL_ACTIONS)[number]
/** 用户对一条推断的回答（D1 事后改动 30.3） */
export const ACTUAL_DIDS: readonly ActualDid[] = ['确认', '不是我做的']
export type { ActualDid }
export const ACT_TYPE = '实际执行'
export const DERIVED = '由持仓变化推出'
export const NO_PREV_TEXT = '还没有前一天的持仓，明天开始自动推出'
export const ACTIONS_STATUSES = ['ok', 'no_prev', 'missing', 'failed'] as const
export type ActionsStatus = (typeof ACTIONS_STATUSES)[number]

export interface ActionsRow {
  ticker: string
  name: string
  action: ActualAction
  decision_date: string
  basis: string
}

export interface ActionsPage {
  as_of: string
  prev_date: string
  format: 'act-1'
  actions: ActionsRow[]
  unchanged: number
}

export interface ActionsData {
  page: ActionsPage
  page_raw: string
  view: { page: 'holdings_actions'; decision_date: string; digest: string } | null
  items: { ticker: string; decision_item_id: string }[]
  recordable: boolean
  notes: string[]
}

export interface ActionsDoc {
  status: ActionsStatus
  reason: string | null
  as_of: string | null
  generated_at: string | null
  source: string | null
  data: ActionsData | null
}

/** 加密落地的那一份：原始文字和取到的时刻 */
export interface ActionsCache {
  v: 1
  fetched_at: string
  raw: string
}

const TOP_KEYS = ['as_of', 'data', 'generated_at', 'reason', 'schema_version', 'source', 'status']
const DATA_KEYS = ['items', 'notes', 'page', 'page_raw', 'recordable', 'view']
const PAGE_KEYS = ['actions', 'as_of', 'format', 'prev_date', 'unchanged']
const ROW_KEYS = ['action', 'basis', 'decision_date', 'name', 'ticker']
const VIEW_KEYS = ['decision_date', 'digest', 'page']
const ITEM_KEYS = ['decision_item_id', 'ticker']
const TICKER_RE = /^\d{6}\.(SH|SZ|BJ)$/
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const HEX64_RE = /^[0-9a-f]{64}$/
const PV_RE = /^pv:[0-9a-f]{16}:[0-9a-f]{16}$/
const MAX_ROWS = 500

export function basisText(prev: string, d: string): string {
  return `持仓库 ${prev} → ${d} 的股数变化方向`
}

const isObj = (x: unknown): x is Record<string, unknown> => typeof x === 'object' && x !== null && !Array.isArray(x)
const keysAre = (x: Record<string, unknown>, keys: string[]) => {
  const k = Object.keys(x).sort()
  return k.length === keys.length && k.every((v, i) => v === keys[i])
}

function same(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  if (Array.isArray(a)) return a.length === (b as unknown[]).length && a.every((x, i) => same(x, (b as unknown[])[i]))
  const ka = Object.keys(a as object)
  const kb = Object.keys(b as object)
  return ka.length === kb.length && ka.every((k) => k in (b as object) && same((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]))
}

/** 页面的形状和值。返回 null 表示通过，否则是原因 */
export function checkActionsPage(p: unknown): string | null {
  if (!isObj(p) || !keysAre(p, PAGE_KEYS)) return '页面的字段不是规定的那几个'
  if (typeof p.as_of !== 'string' || !DATE_RE.test(p.as_of) || typeof p.prev_date !== 'string' || !DATE_RE.test(p.prev_date) || !(p.prev_date < p.as_of)) return '页面的日期不对'
  if (p.format !== 'act-1') return '页面的版本不认识'
  if (typeof p.unchanged !== 'number' || !Number.isInteger(p.unchanged) || p.unchanged < 0 || p.unchanged > MAX_ROWS) return '未动的只数不对'
  if (!Array.isArray(p.actions) || p.actions.length > MAX_ROWS) return '条目数不对'
  const seen = new Set<string>()
  let last = ''
  for (const r of p.actions as unknown[]) {
    if (!isObj(r) || !keysAre(r, ROW_KEYS)) return '条目的字段不是规定的那几个'
    if (typeof r.ticker !== 'string' || !TICKER_RE.test(r.ticker) || seen.has(r.ticker)) return '条目的代码不对或重复'
    if (r.ticker < last) return '条目没有按代码排序'
    seen.add(r.ticker)
    last = r.ticker
    if (typeof r.name !== 'string' || [...r.name].length > 40) return `${r.ticker} 的名称不对`
    if (!(ACTUAL_ACTIONS as readonly string[]).includes(r.action as string)) return `${r.ticker} 的动作只能是买入或卖出`
    if (r.decision_date !== p.as_of || r.basis !== basisText(p.prev_date, p.as_of)) return `${r.ticker} 的决策日或依据不对`
  }
  const v = findViolation(p.actions, '$.data.page.actions')
  return v ? `有金额样式的内容：${v}` : null
}

/** 解析并核对。返回文件，或者拒收的原因（拒收的不落地、不显示） */
export function parseActions(raw: string): { ok: true; doc: ActionsDoc } | { ok: false; reason: string } {
  const shape = jsonShapeProblem(raw)
  if (shape) return { ok: false, reason: `持仓行为${shape}，整份没有保存` }
  let x: unknown
  try {
    x = JSON.parse(raw)
  } catch {
    return { ok: false, reason: '持仓行为的内容不是合法的 JSON，没有保存' }
  }
  if (!isObj(x)) return { ok: false, reason: '持仓行为的外层不是对象，没有保存' }
  // 外层只许白名单里的键。网关自己回答的"还没有生成"只带其中几个；任务写的 ok 文件七个键一个不少
  for (const k of Object.keys(x)) if (!TOP_KEYS.includes(k)) return { ok: false, reason: `持仓行为的外层有白名单之外的字段（${k}），整份没有保存` }
  if (x.status === 'ok' && !keysAre(x, TOP_KEYS)) return { ok: false, reason: '持仓行为的外层字段不是规定的那几个，整份没有保存' }
  if (x.schema_version !== undefined && x.schema_version !== 1) return { ok: false, reason: '持仓行为的版本不认识，没有保存' }
  if (typeof x.status !== 'string' || !(ACTIONS_STATUSES as readonly string[]).includes(x.status)) return { ok: false, reason: '持仓行为没有合规的状态字段，没有保存' }
  for (const k of ['reason', 'as_of', 'generated_at', 'source']) {
    const v = x[k]
    if (!(v === null || v === undefined || typeof v === 'string')) return { ok: false, reason: '持仓行为的外层字段写法不对，没有保存' }
  }
  const outer = findViolation({ reason: x.reason ?? null, source: x.source ?? null })
  if (outer) return { ok: false, reason: `持仓行为的外层有金额样式的内容（${outer}），整份没有保存` }
  const doc: ActionsDoc = {
    status: x.status as ActionsStatus,
    reason: typeof x.reason === 'string' ? x.reason : null,
    as_of: typeof x.as_of === 'string' ? x.as_of : null,
    generated_at: typeof x.generated_at === 'string' ? x.generated_at : null,
    source: typeof x.source === 'string' ? x.source : null,
    data: null,
  }
  if (x.data === null || x.data === undefined) {
    if (doc.status === 'ok') return { ok: false, reason: '持仓行为说没问题，却没有内容，没有保存' }
    return { ok: true, doc }
  }
  if (doc.status !== 'ok') return { ok: false, reason: '持仓行为不是 ok 却带着内容，没有保存' }
  const d = x.data
  if (!isObj(d) || !keysAre(d, DATA_KEYS)) return { ok: false, reason: '持仓行为的字段不是规定的那几个，整份没有保存' }
  const pageErr = checkActionsPage(d.page)
  if (pageErr) return { ok: false, reason: `持仓行为的内容不合规矩（${pageErr}），整份没有保存` }
  const page = d.page as unknown as ActionsPage
  if (typeof d.page_raw !== 'string') return { ok: false, reason: '持仓行为没有页面原文，没有保存' }
  if (jsonShapeProblem(d.page_raw)) return { ok: false, reason: '持仓行为的页面原文写法不对，没有保存' }
  let fromRaw: unknown
  try {
    fromRaw = JSON.parse(d.page_raw)
  } catch {
    return { ok: false, reason: '持仓行为的页面原文不是合法的 JSON，没有保存' }
  }
  if (!same(fromRaw, d.page)) return { ok: false, reason: '持仓行为的页面原文和页面对不上，没有保存' }
  if (doc.as_of !== page.as_of) return { ok: false, reason: '持仓行为外层的日期和页面里的日期不一致，没有保存' }
  if (!Array.isArray(d.notes) || !d.notes.every((n) => typeof n === 'string')) return { ok: false, reason: '持仓行为的说明写法不对，没有保存' }
  if (findViolation(d.notes, '$.data.notes')) return { ok: false, reason: '持仓行为的说明里有金额样式的内容，整份没有保存' }
  if (typeof d.recordable !== 'boolean') return { ok: false, reason: '持仓行为的可记录标记写法不对，没有保存' }
  const view = d.view
  if (view !== null) {
    if (!isObj(view) || !keysAre(view, VIEW_KEYS) || view.page !== 'holdings_actions' || view.decision_date !== page.as_of || typeof view.digest !== 'string' || !HEX64_RE.test(view.digest)) {
      return { ok: false, reason: '持仓行为的版本信息不对，没有保存' }
    }
  }
  if (d.recordable !== (view !== null)) return { ok: false, reason: '持仓行为的可记录标记和版本信息对不上，没有保存' }
  if (!Array.isArray(d.items)) return { ok: false, reason: '持仓行为的记录编号写法不对，没有保存' }
  const items = d.items as unknown[]
  if (view === null ? items.length > 0 : items.length !== page.actions.length) return { ok: false, reason: '持仓行为的记录编号和条目对不上，没有保存' }
  for (let i = 0; i < items.length; i++) {
    const it = items[i]
    if (!isObj(it) || !keysAre(it, ITEM_KEYS) || typeof it.decision_item_id !== 'string' || !PV_RE.test(it.decision_item_id)) return { ok: false, reason: '持仓行为的记录编号写法不对，没有保存' }
    if (it.ticker !== page.actions[i].ticker) return { ok: false, reason: '持仓行为的记录编号和条目的次序对不上，没有保存' }
    if (it.decision_item_id.slice(3, 19) !== (view as { digest: string }).digest.slice(0, 16)) return { ok: false, reason: '持仓行为的记录编号和版本对不上，没有保存' }
  }
  return { ok: true, doc: { ...doc, data: d as unknown as ActionsData } }
}

/** 一张"昨天你做了什么"卡 */
export interface ActualCard {
  item_id: string
  view_ref: ViewRef
  ticker: string
  name: string
  action: ActualAction
  decision_date: string
  basis: string
}

export type YesterdayView =
  | { kind: 'cards'; asOf: string; prevDate: string; cards: ActualCard[]; unchanged: number; recordable: boolean }
  | { kind: 'no_prev' }
  /** 持仓库不可用、没取到、电脑那一步失败：沿用持仓服务的提示（原因） */
  | { kind: 'unavailable'; reason: string }

export const NO_ACTIONS_DOC = '手机上没有持仓行为：还没有从家里的电脑取到，或者缓存已经超过 24 小时被清掉'

export function actionsView(doc: ActionsDoc | null): YesterdayView {
  if (doc === null) return { kind: 'unavailable', reason: NO_ACTIONS_DOC }
  if (doc.status === 'no_prev') return { kind: 'no_prev' }
  if (doc.status !== 'ok' || doc.data === null) return { kind: 'unavailable', reason: doc.reason ?? '持仓服务没有写原因' }
  const d = doc.data
  const cards: ActualCard[] = d.page.actions.map((r, i) => ({
    item_id: d.items[i]?.decision_item_id ?? `row:${r.ticker}`,
    view_ref: { ref_kind: 'view', ref: d.view ? d.view.digest.slice(0, 16) : '' },
    ticker: r.ticker,
    name: r.name,
    action: r.action,
    decision_date: r.decision_date,
    basis: r.basis,
  }))
  return { kind: 'cards', asOf: d.page.as_of, prevDate: d.page.prev_date, cards, unchanged: d.page.unchanged, recordable: d.recordable }
}

/** 卡上的那一句：你卖出了 名称（代码.后缀） */
export function actualLine(c: { action: ActualAction; name: string; ticker: string }): string {
  return `你${c.action}了 ${c.name || '名称缺'}（${c.ticker}）`
}

/**
 * C13/C18：手机上对一条推断记过什么。联网模式下经加密发件箱持久化与重试（recorder.ts 的 useActualRecorder）。
 */
export type ActualEntry =
  | { state: 'sending'; req: ActualActionRequest }
  | { state: 'queued'; req: ActualActionRequest; retry?: string }
  | { state: 'sent'; req: ActualActionRequest; receipt: ActionReceipt }
  | { state: 'rejected'; req: ActualActionRequest; reason: string }
export type ActualRecords = Record<string, ActualEntry[]>
