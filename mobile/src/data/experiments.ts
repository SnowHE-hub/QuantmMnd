import { findViolation } from '../contract/privacy'
import type { Check } from '../contract/validate'

// C15 实验页（后端预登记 docs/v2/prereg/C15_experiments_page.md；D1 事后改动 32）：judge/experiments.json 的 ex-1。
// 后端只读预登记目录里的文件头和章节标题；结果一边只有标题（数字换成 #）。摘录字段保留，后端现在一律给空（预登记事后改动 1）。
// U16 和自述“未揭盲”的结果栏写固定句。
// 这里严格解析：多一个键、少一个键、状态不在六种里、counts 与条目对不上、blinded / none 却带结果章节，整份拒收。

export const STATUSES = ['进行中', '达标', '未达标', '未检测到', '未揭盲', '已偏离'] as const
export type ExStatus = (typeof STATUSES)[number]
export const UNPARSED = '状态未解析'
export const BLINDED = '未揭盲，结果不可见'
export const NO_RESULT = '尚无结果'
export const NO_SECTION = '（这一边没有对应的章节）'

export interface PreSection {
  key: string | null
  level: number
  title: string
  excerpt: string | null
}
export interface ResSection {
  key: string | null
  level: number
  title: string
}
export interface Experiment {
  key: string
  id: string
  title: string
  registered: string | null
  commit: string | null
  prereg_before_code: true | null
  status: ExStatus
  status_note: string | null
  conclusion: string | null
  conclusion_note: string | null
  amendments: number
  deviated: boolean | null
  result: 'visible' | 'blinded' | 'none'
  result_note: string | null
  prereg_sections: PreSection[]
  result_sections: ResSection[]
}
export interface ExperimentsData {
  format: 'ex-1'
  source_note: string
  statuses: ExStatus[]
  counts: Record<ExStatus, number>
  unparsed: number
  unreadable: number
  experiments: Experiment[]
}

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
function need(ok: boolean, where: string): void {
  if (!ok) throw new Bad(`${where} 写法不对`)
}
const int = (x: unknown, lo: number, hi: number) => typeof x === 'number' && Number.isInteger(x) && x >= lo && x <= hi
const text = (x: unknown, max: number) => typeof x === 'string' && x.length > 0 && [...x].length <= max
const nullOr = (x: unknown, ok: (v: unknown) => boolean) => x === null || ok(x)
const KEY_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$/
const ID_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,19}$/
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const COMMIT_RE = /^[0-9a-f]{7,40}$/
const SEC_KEY_RE = /^\d{1,3}(\.\d{1,3})*$/
const isStatus = (x: unknown): x is ExStatus => typeof x === 'string' && (STATUSES as readonly string[]).includes(x)

function section(x: unknown, withExcerpt: boolean, where: string): void {
  const s = keys(x, withExcerpt ? ['key', 'level', 'title', 'excerpt'] : ['key', 'level', 'title'], where)
  need(nullOr(s.key, (v) => typeof v === 'string' && SEC_KEY_RE.test(v)), `${where}.key`)
  need(s.level === 2 || s.level === 3, `${where}.level`)
  need(text(s.title, 120), `${where}.title`)
  if (withExcerpt) need(nullOr(s.excerpt, (v) => text(v, 400)), `${where}.excerpt`)
  // 结果一边的标题：数字一律换成了 #
  if (!withExcerpt) need(!/[0-9０-９]/.test(s.title as string), `${where}.title`)
}

const ENTRY = ['key', 'id', 'title', 'registered', 'commit', 'prereg_before_code', 'status', 'status_note', 'conclusion', 'conclusion_note', 'amendments', 'deviated', 'result', 'result_note', 'prereg_sections', 'result_sections']

function entry(x: unknown, where: string): Experiment {
  const r = keys(x, ENTRY, where)
  need(typeof r.key === 'string' && KEY_RE.test(r.key), `${where}.key`)
  need(typeof r.id === 'string' && ID_RE.test(r.id) && (r.key as string).split('_')[0] === r.id, `${where}.id`)
  need(text(r.title, 120), `${where}.title`)
  need(nullOr(r.registered, (v) => typeof v === 'string' && DATE_RE.test(v)), `${where}.registered`)
  need(nullOr(r.commit, (v) => typeof v === 'string' && COMMIT_RE.test(v)), `${where}.commit`)
  need(r.prereg_before_code === null || r.prereg_before_code === true, `${where}.prereg_before_code`)
  need(isStatus(r.status), `${where}.status`)
  need(r.status_note === null || r.status_note === UNPARSED, `${where}.status_note`)
  need(nullOr(r.conclusion, (v) => text(v, 80) && !/[0-9０-９]/.test(v as string)), `${where}.conclusion`)
  need(nullOr(r.conclusion_note, (v) => text(v, 80)), `${where}.conclusion_note`)
  need(r.conclusion === null || r.conclusion_note === null, `${where}.conclusion_note`)
  need(int(r.amendments, 0, 1000), `${where}.amendments`)
  need(r.deviated === null || typeof r.deviated === 'boolean', `${where}.deviated`)
  need(r.status !== '已偏离' || r.deviated === true, `${where}.deviated`)
  const pre = list(r.prereg_sections, 60, `${where}.prereg_sections`)
  pre.forEach((s, i) => section(s, true, `${where}.prereg_sections[${i}]`))
  const res = list(r.result_sections, 60, `${where}.result_sections`)
  res.forEach((s, i) => section(s, false, `${where}.result_sections[${i}]`))
  // 结果栏的三种情况（预登记第 3 节的状态表）
  if (r.result === 'blinded') {
    need(r.result_note === BLINDED && r.status === '未揭盲' && res.length === 0 && r.conclusion === null, `${where}.result`)
  } else if (r.result === 'none') {
    need(r.result_note === NO_RESULT && r.status === '进行中' && res.length === 0 && r.conclusion === null, `${where}.result`)
  } else if (r.result === 'visible') {
    need(r.result_note === null, `${where}.result_note`)
  } else {
    throw new Bad(`${where}.result 写法不对`)
  }
  return r as unknown as Experiment
}

function checkData(x: unknown): void {
  const d = keys(x, ['format', 'source_note', 'statuses', 'counts', 'unparsed', 'unreadable', 'experiments'], 'data')
  need(d.format === 'ex-1', 'data.format')
  need(text(d.source_note, 200), 'data.source_note')
  need(Array.isArray(d.statuses) && d.statuses.length === STATUSES.length && d.statuses.every((s, i) => s === STATUSES[i]), 'data.statuses')
  const counts = keys(d.counts, [...STATUSES], 'data.counts')
  const rows = list(d.experiments, 200, 'data.experiments').map((e, i) => entry(e, `data.experiments[${i}]`))
  for (const s of STATUSES) need(counts[s] === rows.filter((r) => r.status === s).length, `data.counts.${s}`)
  need(d.unparsed === rows.filter((r) => r.status_note === UNPARSED).length, 'data.unparsed')
  need(int(d.unreadable, 0, 100000), 'data.unreadable')
  need(new Set(rows.map((r) => r.key)).size === rows.length, 'data.experiments')
}

export const vExperiments: Check = (x, path) => {
  try {
    checkData(x)
  } catch (e) {
    return e instanceof Bad ? `${path} ${e.message}` : `${path} 写法不对`
  }
  const v = findViolation(x, path)
  return v ? `${path} 有金额样式的内容：${v}` : null
}

/** 一行：两边按节号对齐。先按预登记的顺序，结果里节号相同的放同一行；结果里多出来的节接在后面 */
export interface AlignedRow {
  key: string | null
  pre: PreSection | null
  res: ResSection | null
}

export function align(pre: PreSection[], res: ResSection[]): AlignedRow[] {
  const used = new Set<number>()
  const rows: AlignedRow[] = pre.map((p) => {
    const j = p.key === null ? -1 : res.findIndex((r, k) => !used.has(k) && r.key === p.key)
    if (j >= 0) used.add(j)
    return { key: p.key, pre: p, res: j >= 0 ? res[j] : null }
  })
  res.forEach((r, k) => {
    if (!used.has(k)) rows.push({ key: r.key, pre: null, res: r })
  })
  return rows
}

/** 页头的三项（规格 C15：预登记是否早于代码、事后改动条数、有没有偏离） */
export function headFacts(e: Experiment): { before: string; amendments: string; deviated: string } {
  return {
    before: e.prereg_before_code ? '文件头自述是' : '文件头没有写明',
    amendments: `${e.amendments} 条`,
    deviated: e.deviated === null ? '没有写明' : e.deviated ? '有' : '没有',
  }
}
