import { findViolation } from '../contract/privacy'
import { jsonShapeProblem } from '../contract/strictJson'
import type { Check } from '../contract/validate'

// C14 复盘页（后端预登记 C14_review_page.md 第 3、4、5 节；D1 事后改动 31）。
//
// 公开部分 research/review.json（rv-1）：电脑在导出时把盘后复盘的公开部分读进来，只留预登记里点名的字段。
//   块头固定写"重算版，不是当时展示的那一版"；样本不到门槛只给计数，比率是 null；比率必须等于计数之比。
// 第四块 review_attribution.json（ra-1）：站长持仓的一次性任务写的贡献占比和恒等式通过与否，没有任何金额。
// 两份都逐键按白名单核对：多一个、少一个、写法不对、有金额样式的文字，整份拒收。

export const REVIEW_NOTE = '重算版，不是当时展示的那一版'
export const R_PERSONAL = '持仓诊断按你本人的持仓算，不进共享的研究层'
export const R_PREMARKET = '那天的盘前候选重算不出来，这一项没有评价'
export const R_FORMAL_EMPTY = '正式日报只有少数几天，这一项暂时是 0 条'
export const R_CALENDAR = '交易日历不够，这一期还评价不了'
export const R_RULES = '那天没有每日运行，规则命中算不出来'
export const R_ROLES = '那天没有研究角色的声明记录'
export const R_DAILY = '当天没有每日运行的产物'
export const R_WATCH = '和持仓有关的观察（止损距离、解禁、除权、定期报告）只在本机，不进共享的研究层'
export const BLOCKS = [
  ['diagnosis', '持仓诊断'],
  ['premarket', '精选候选'],
  ['formal', '纸面委托'],
] as const
export type BlockKey = (typeof BLOCKS)[number][0]

export interface Counts {
  hits: number
  n: number
  rate: number | null
}
export interface ReviewBlock {
  key: BlockKey
  title: string
  hits: number | null
  n: number | null
  rate: number | null
  state: 'ok' | 'insufficient' | 'personal' | 'missing' | 'empty'
  reason: string | null
}
export interface Horizon {
  horizon_td: number
  decided: string | null
  state: 'ok' | 'missing'
  reason: string | null
  blocks: ReviewBlock[]
}
export interface PillarRow extends Counts {
  name: string
  base_n: number | null
  base_rate: number | null
}
export interface RuleRow extends Counts {
  rule: string
}
export interface RoleRow extends Counts {
  role: string
}
export interface Part<R> {
  state: 'ok' | 'missing'
  reason: string | null
  rows: R[]
}
export interface Regime {
  state: 'ok' | 'missing'
  code: string | null
  name: string | null
  days_in_state: number | null
}
export interface ReviewData {
  format: 'rv-1'
  date: string
  suggestions: { note: string; min_n: number; horizons: Horizon[] }
  signals: {
    decided: string | null
    horizon_td: number | null
    min_n: number
    pillars: Part<PillarRow> & { nearest_score_date: string | null }
    rules: Part<RuleRow>
    roles: Part<RoleRow>
  }
  market: {
    lookback_td: number
    indices: { code: string; name: string; close: number | null; ret_1d: number | null; ret_nd: number | null }[]
    breadth: { state: 'ok' | 'missing'; reason: string | null; n: number | null; up_pct: number | null; above_ma20_pct: number | null; above_ma60_pct: number | null; new_high_20d: number | null; new_low_20d: number | null }
    limits: { state: 'ok' | 'missing'; reason: string | null; limit_up: number | null; limit_down: number | null; suspended: number | null; n: number | null }
    regime: Regime
  }
  watch: { next_session: string | null; window_end: string | null; regime: Regime; note: string }
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const INDEX_RE = /^\d{6}\.(SH|SZ|CSI)$/
const RULE_RE = /^[a-z0-9_]{1,40}$/
const ROLE_RE = /^[A-Z]\d{1,2}$/
const STATE_RE = /^[a-z_]{1,40}$/

class Bad extends Error {}
const isObj = (x: unknown): x is Record<string, unknown> => typeof x === 'object' && x !== null && !Array.isArray(x)
function keys(x: unknown, want: string[], where: string): Record<string, unknown> {
  if (!isObj(x)) throw new Bad(`${where} 不是对象`)
  const k = Object.keys(x).sort()
  const w = [...want].sort()
  if (k.length !== w.length || !k.every((v, i) => v === w[i])) throw new Bad(`${where} 的字段不是规定的那几个`)
  return x
}
function list(x: unknown, cap: number, where: string): unknown[] {
  if (!Array.isArray(x) || x.length > cap) throw new Bad(`${where} 不是列表或太长`)
  return x
}
const int = (x: unknown, lo: number, hi: number) => typeof x === 'number' && Number.isInteger(x) && x >= lo && x <= hi
const num = (x: unknown, lo: number, hi: number) => typeof x === 'number' && Number.isFinite(x) && x >= lo && x <= hi
const text = (x: unknown, max: number) => typeof x === 'string' && x.length > 0 && [...x].length <= max
function need(ok: boolean, where: string): void {
  if (!ok) throw new Bad(`${where} 写法不对`)
}
const nullOr = (x: unknown, ok: (v: unknown) => boolean) => x === null || ok(x)
const day = (x: unknown) => typeof x === 'string' && DATE_RE.test(x)
const COUNT = (x: unknown) => int(x, 0, 100000)

/** 计数和比率：比率只能是 null（样本不到门槛）或恰好等于计数之比（到了门槛） */
function counts(r: Record<string, unknown>, minN: number, where: string): void {
  need(COUNT(r.n) && COUNT(r.hits) && (r.hits as number) <= (r.n as number), `${where} 的计数`)
  const n = r.n as number
  const want = n >= minN && n > 0 ? (r.hits as number) / n : null
  need(want === null ? r.rate === null : typeof r.rate === 'number' && Math.abs(r.rate - want) < 1e-9, `${where} 的比率`)
}

function regime(x: unknown, where: string): void {
  const r = keys(x, ['state', 'code', 'name', 'days_in_state'], where)
  if (r.state === 'missing') return need(r.code === null && r.name === null && r.days_in_state === null, where)
  need(r.state === 'ok' && typeof r.code === 'string' && STATE_RE.test(r.code) && nullOr(r.name, (v) => text(v, 20)) && nullOr(r.days_in_state, COUNT), where)
}

function block(x: unknown, key: BlockKey, title: string, minN: number): void {
  const b = keys(x, ['key', 'title', 'hits', 'n', 'rate', 'state', 'reason'], `第一块 ${title}`)
  need(b.key === key && b.title === title, `第一块 ${title} 的名字`)
  const blank = b.hits === null && b.n === null && b.rate === null
  if (b.state === 'personal') return need(key === 'diagnosis' && blank && b.reason === R_PERSONAL, `第一块 ${title}`)
  need(key !== 'diagnosis', '持仓诊断只能是本人的那一句')
  if (b.state === 'missing') return need(key === 'premarket' && blank && b.reason === R_PREMARKET, `第一块 ${title}`)
  if (b.state === 'empty') return need(key === 'formal' && blank && b.reason === R_FORMAL_EMPTY, `第一块 ${title}`)
  counts(b, minN, `第一块 ${title}`)
  if (b.state === 'ok') return need(b.rate !== null && b.reason === null, `第一块 ${title}`)
  need(b.state === 'insufficient' && b.rate === null && b.reason === `样本 ${b.n}，门槛 ${minN}，只给计数`, `第一块 ${title}`)
}

function rows(x: unknown, minN: number, key: 'rule' | 'role', re: RegExp, where: string): void {
  for (const r of list(x, 40, where)) {
    const o = keys(r, [key, 'hits', 'n', 'rate'], where)
    need(typeof o[key] === 'string' && re.test(o[key] as string), `${where} 的名字`)
    counts(o, minN, where)
  }
}

function checkData(x: unknown): void {
  const d = keys(x, ['format', 'date', 'suggestions', 'signals', 'market', 'watch'], '复盘')
  need(d.format === 'rv-1', '复盘的版本')
  need(day(d.date), '复盘的日期')
  // 一、昨日建议的事后对错
  const s = keys(d.suggestions, ['note', 'min_n', 'horizons'], '第一块')
  need(s.note === REVIEW_NOTE, '第一块的块头')
  need(int(s.min_n, 1, 1000), '第一块的门槛')
  for (const h of list(s.horizons, 4, '第一块')) {
    const o = keys(h, ['horizon_td', 'decided', 'state', 'reason', 'blocks'], '第一块的持有期')
    need(int(o.horizon_td, 1, 250) && nullOr(o.decided, day), '第一块的持有期')
    if (o.state === 'missing') {
      need(o.reason === R_CALENDAR && Array.isArray(o.blocks) && o.blocks.length === 0, '第一块的持有期')
      continue
    }
    need(o.state === 'ok' && o.reason === null && day(o.decided), '第一块的持有期')
    const bs = list(o.blocks, 3, '第一块的三块')
    need(bs.length === 3, '第一块的三块')
    BLOCKS.forEach(([k, t], i) => block(bs[i], k, t, s.min_n as number))
  }
  // 二、信号命中
  const g = keys(d.signals, ['decided', 'horizon_td', 'min_n', 'pillars', 'rules', 'roles'], '第二块')
  need(nullOr(g.decided, day) && nullOr(g.horizon_td, (v) => int(v, 1, 250)) && int(g.min_n, 1, 1000), '第二块')
  const minH = g.min_n as number
  const p = keys(g.pillars, ['state', 'reason', 'nearest_score_date', 'rows'], '第二块的四维')
  if (p.state === 'missing') {
    need(p.reason === `缺失：${(g.decided as string | null) ?? '—'} 没有评分文件` && nullOr(p.nearest_score_date, day) && Array.isArray(p.rows) && p.rows.length === 0, '第二块的四维')
  } else {
    need(p.state === 'ok' && p.reason === null && p.nearest_score_date === null, '第二块的四维')
    for (const r of list(p.rows, 40, '第二块的四维')) {
      const o = keys(r, ['name', 'hits', 'n', 'rate', 'base_n', 'base_rate'], '第二块的四维')
      need(text(o.name, 20) && nullOr(o.base_n, COUNT) && nullOr(o.base_rate, (v) => num(v, 0, 1)), '第二块的四维')
      need(o.base_rate === null || (o.base_n as number | null) !== null && (o.base_n as number) >= minH, '第二块的研究池基准')
      counts(o, minH, '第二块的四维')
    }
  }
  for (const [name, key, re, why] of [['rules', 'rule', RULE_RE, R_RULES], ['roles', 'role', ROLE_RE, R_ROLES]] as const) {
    const o = keys(g[name], ['state', 'reason', 'rows'], `第二块的${name}`)
    if (o.state === 'missing') need(o.reason === why && Array.isArray(o.rows) && o.rows.length === 0, `第二块的${name}`)
    else {
      need(o.state === 'ok' && o.reason === null, `第二块的${name}`)
      rows(o.rows, minH, key, re, `第二块的${name}`)
    }
  }
  // 三、市场回顾
  const m = keys(d.market, ['lookback_td', 'indices', 'breadth', 'limits', 'regime'], '第三块')
  need(int(m.lookback_td, 1, 250), '第三块的回看天数')
  const ret = (v: unknown) => num(v, -100, 1000)
  for (const x of list(m.indices, 20, '第三块的指数')) {
    const o = keys(x, ['code', 'name', 'close', 'ret_1d', 'ret_nd'], '第三块的指数')
    need(typeof o.code === 'string' && INDEX_RE.test(o.code) && text(o.name, 20) && nullOr(o.close, (v) => num(v, 0, 1000000)) && nullOr(o.ret_1d, ret) && nullOr(o.ret_nd, ret), '第三块的指数')
  }
  const pct = (v: unknown) => num(v, 0, 100)
  const b = keys(m.breadth, ['state', 'reason', 'n', 'up_pct', 'above_ma20_pct', 'above_ma60_pct', 'new_high_20d', 'new_low_20d'], '第三块的广度')
  const bv = [b.n, b.up_pct, b.above_ma20_pct, b.above_ma60_pct, b.new_high_20d, b.new_low_20d]
  if (b.state === 'missing') need(b.reason === R_DAILY && bv.every((v) => v === null), '第三块的广度')
  else need(b.state === 'ok' && b.reason === null && nullOr(b.n, COUNT) && [b.up_pct, b.above_ma20_pct, b.above_ma60_pct].every((v) => nullOr(v, pct)) && nullOr(b.new_high_20d, COUNT) && nullOr(b.new_low_20d, COUNT), '第三块的广度')
  const l = keys(m.limits, ['state', 'reason', 'limit_up', 'limit_down', 'suspended', 'n'], '第三块的涨跌停')
  const lv = [l.limit_up, l.limit_down, l.suspended, l.n]
  if (l.state === 'missing') need(l.reason === R_DAILY && lv.every((v) => v === null), '第三块的涨跌停')
  else need(l.state === 'ok' && l.reason === null && lv.every((v) => nullOr(v, COUNT)), '第三块的涨跌停')
  regime(m.regime, '第三块的态势')
  // 五、明日观察（公开部分）
  const w = keys(d.watch, ['next_session', 'window_end', 'regime', 'note'], '第五块')
  need(nullOr(w.next_session, day) && nullOr(w.window_end, day) && w.note === R_WATCH, '第五块')
  regime(w.regime, '第五块的态势')
}

/** research/review.json 的 data 核对（给 load 用）。返回 null 表示通过，否则是原因：整份按"格式不对"显示 */
export const vReview: Check = (x, path) => {
  try {
    checkData(x)
  } catch (e) {
    return e instanceof Bad ? `${path} ${e.message}` : `${path} 写法不对`
  }
  const v = findViolation(x, path)
  return v ? `${path} 有金额样式的内容：${v}` : null
}

/** 百分数：0.625 → "62.5%"；空 → "—" */
export function pct(rate: number | null): string {
  return rate === null ? '—' : `${(rate * 100).toFixed(1)}%`
}

/** 带正负号的百分数（数本身已经是百分数）：0.05 → "+0.05%" */
export function signedPct(v: number | null, digits = 2): string {
  if (v === null) return '—'
  const s = v.toFixed(digits)
  return v > 0 ? `+${s}%` : v < 0 ? `−${s.slice(1)}%` : `${s}%`
}

/** 今天（北京时间）不是交易日时页头那句话；是交易日、或者日历判断不了时是 null */
export function nonTradingHead(days: readonly string[] | null, now: Date, reviewDate: string | null): string | null {
  if (days === null || days.length === 0 || reviewDate === null) return null
  const today = new Date(now.getTime() + 8 * 3600 * 1000).toISOString().slice(0, 10)
  if (today < days[0] || today > days[days.length - 1] || days.includes(today)) return null
  return `今天不是交易日，下面是之前最近的交易日 ${reviewDate} 的复盘`
}

// ---------------------------------------------------------------------------- 第四块：归因比例版（ra-1）

export const ATTR_GROUPS = ['by_ticker', 'by_pillar', 'by_style', 'by_board'] as const
export type AttrGroup = (typeof ATTR_GROUPS)[number]
export const ATTR_GROUP_TITLE: Record<AttrGroup, string> = { by_ticker: '按个股', by_pillar: '按综合分档', by_style: '按风格', by_board: '按板块' }
export const ATTR_BASIS = '贡献占比 = 该组当日盈亏 ÷ 各组当日盈亏绝对值之和'
export const ATTR_STATUSES = ['ok', 'missing', 'failed'] as const

export interface AttrPage {
  as_of: string
  prev_date: string
  format: 'ra-1'
  groups: Record<AttrGroup, { group: string; contrib: number | null }[]>
  identity: '通过' | '未通过'
  n_missing: number
  basis: string
}
export interface AttrDoc {
  status: (typeof ATTR_STATUSES)[number]
  reason: string | null
  as_of: string | null
  generated_at: string | null
  source: string | null
  data: { page: AttrPage; notes: string[] } | null
}

/** C18：归因比例版的加密缓存（24 小时） */
export interface AttrCache {
  v: 1
  fetched_at: string
  raw: string
}

const TOP = ['as_of', 'data', 'generated_at', 'reason', 'schema_version', 'source', 'status']

function checkAttrPage(p: unknown): void {
  const o = keys(p, ['as_of', 'prev_date', 'format', 'groups', 'identity', 'n_missing', 'basis'], '归因页面')
  need(day(o.as_of) && day(o.prev_date) && (o.prev_date as string) < (o.as_of as string), '归因页面的日期')
  need(o.format === 'ra-1' && o.basis === ATTR_BASIS && (o.identity === '通过' || o.identity === '未通过') && int(o.n_missing, 0, 500), '归因页面')
  const g = keys(o.groups, [...ATTR_GROUPS], '归因分组')
  for (const k of ATTR_GROUPS) {
    for (const it of list(g[k], 500, '归因分组')) {
      const r = keys(it, ['group', 'contrib'], '归因的一组')
      need(text(r.group, 60) && nullOr(r.contrib, (v) => num(v, -1, 1)), '归因的一组')
    }
  }
}

/** 解析并核对归因文件。拒收的不显示 */
export function parseAttribution(raw: string): { ok: true; doc: AttrDoc } | { ok: false; reason: string } {
  const shape = jsonShapeProblem(raw)
  if (shape) return { ok: false, reason: `持仓盈亏归因${shape}，整份没有保存` }
  let x: unknown
  try {
    x = JSON.parse(raw)
  } catch {
    return { ok: false, reason: '持仓盈亏归因的内容不是合法的 JSON，没有保存' }
  }
  if (!isObj(x)) return { ok: false, reason: '持仓盈亏归因的外层不是对象，没有保存' }
  for (const k of Object.keys(x)) if (!TOP.includes(k)) return { ok: false, reason: `持仓盈亏归因的外层有白名单之外的字段（${k}），整份没有保存` }
  if (typeof x.status !== 'string' || !(ATTR_STATUSES as readonly string[]).includes(x.status)) return { ok: false, reason: '持仓盈亏归因没有合规的状态字段，没有保存' }
  if (x.status === 'ok' && Object.keys(x).length !== TOP.length) return { ok: false, reason: '持仓盈亏归因的外层字段不是规定的那几个，整份没有保存' }
  if (x.schema_version !== undefined && x.schema_version !== 1) return { ok: false, reason: '持仓盈亏归因的版本不认识，没有保存' }
  for (const k of ['reason', 'as_of', 'generated_at', 'source']) {
    const v = x[k]
    if (!(v === null || v === undefined || typeof v === 'string')) return { ok: false, reason: '持仓盈亏归因的外层字段写法不对，没有保存' }
  }
  const doc: AttrDoc = {
    status: x.status as AttrDoc['status'],
    reason: typeof x.reason === 'string' ? x.reason : null,
    as_of: typeof x.as_of === 'string' ? x.as_of : null,
    generated_at: typeof x.generated_at === 'string' ? x.generated_at : null,
    source: typeof x.source === 'string' ? x.source : null,
    data: null,
  }
  if (findViolation({ reason: doc.reason, source: doc.source })) return { ok: false, reason: '持仓盈亏归因的外层有金额样式的内容，整份没有保存' }
  if (x.data === null || x.data === undefined) {
    if (doc.status === 'ok') return { ok: false, reason: '持仓盈亏归因说没问题，却没有内容，没有保存' }
    return { ok: true, doc }
  }
  if (doc.status !== 'ok') return { ok: false, reason: '持仓盈亏归因不是 ok 却带着内容，没有保存' }
  try {
    const d = keys(x.data, ['page', 'notes'], '归因内容')
    checkAttrPage(d.page)
    need(Array.isArray(d.notes) && d.notes.every((n) => typeof n === 'string'), '归因的说明')
    need((d.page as AttrPage).as_of === doc.as_of, '归因外层的日期')
  } catch (e) {
    return { ok: false, reason: `持仓盈亏归因的内容不合规矩（${e instanceof Bad ? e.message : '写法不对'}），整份没有保存` }
  }
  if (findViolation(x.data, '$.data')) return { ok: false, reason: '持仓盈亏归因里有金额样式的内容，整份没有保存' }
  return { ok: true, doc: { ...doc, data: x.data as AttrDoc['data'] } }
}

/** 第四块画不画：只有手上有一份核对过的 ok 文件才画（只给站长：文件只经站长的路由来） */
export function attrShown(doc: AttrDoc | null | undefined): doc is AttrDoc & { data: NonNullable<AttrDoc['data']> } {
  return !!doc && doc.status === 'ok' && doc.data !== null
}
