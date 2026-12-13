import { findViolation } from '../contract/privacy'
import type { Check } from '../contract/validate'

// C16 擂台页（后端预登记 docs/v2/prereg/C16_arena_page.md；D1 事后改动 33）：judge/arena.json 的 ar-1。
// 后端从赛马竞技场最新一份矩阵报告导出：C1–C4 的确认性结论（资金档换成“档位 A–D”）、试验次数和校正说明、
// 五种风格各一条以 1 起点、按周取样的净值比值，以及数据截止日。没有排行榜，没有名次，没有资金额。
// 这里严格解析：多一个键、少一个键、编号或风格顺序不对、曲线不以 1 起点、日期不递增，整份拒收。

export const IDS = ['C1', 'C2', 'C3', 'C4'] as const
export const TIERS = ['档位 A', '档位 B', '档位 C', '档位 D'] as const
export const STYLES = ['ENS', 'DEF', 'BAL', 'AGG', 'CON'] as const
export const ARENA_STATUSES = ['检测到正向差异', '未检测到正向差异', '无法进行可靠确认性推断', '检测到正向差异（暂不作最终结论）', '状态未解析'] as const
/** 规格 C16 写定的一句话：不跟后端的字段走，页面上永远是这一句 */
export const FIXED_NOTE = '曲线最高的那条不代表更好，见结论'
export const MAX_POINTS = 600

export interface Conclusion {
  id: (typeof IDS)[number]
  tier: (typeof TIERS)[number]
  status: (typeof ARENA_STATUSES)[number]
  text: string | null
  text_note: string | null
}
export interface Curve {
  style: (typeof STYLES)[number]
  points: [string, number][] | null
  note: string | null
}
export interface ArenaData {
  format: 'ar-1'
  conclusions: Conclusion[]
  trials: { registered: number | null; runs: number | null; confirmatory: number }
  correction_note: string
  fixed_note: string
  curves: Curve[]
  curve_note: string
  order_note: string
  data_through: string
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
function need(ok: boolean, where: string): void {
  if (!ok) throw new Bad(`${where} 写法不对`)
}
const int = (x: unknown) => typeof x === 'number' && Number.isInteger(x) && x >= 0 && x <= 1_000_000
const text = (x: unknown, max: number) => typeof x === 'string' && x.length > 0 && [...x].length <= max
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/

function checkCurve(x: unknown, i: number): void {
  const c = keys(x, ['style', 'points', 'note'], `curves[${i}]`)
  need(c.style === STYLES[i], `curves[${i}].style`)
  if (c.points === null) {
    need(text(c.note, 80), `curves[${i}].note`)
    return
  }
  need(c.note === null, `curves[${i}].note`)
  const p = c.points
  need(Array.isArray(p) && p.length >= 1 && p.length <= MAX_POINTS, `curves[${i}].points`)
  let last = ''
  ;(p as unknown[]).forEach((pt, j) => {
    need(Array.isArray(pt) && pt.length === 2 && typeof pt[0] === 'string' && DATE_RE.test(pt[0]) && pt[0] > last, `curves[${i}].points[${j}]`)
    const v = (pt as unknown[])[1]
    need(typeof v === 'number' && Number.isFinite(v) && v > 0 && v < 1000, `curves[${i}].points[${j}]`)
    last = (pt as string[])[0]
  })
  need((p as [string, number][])[0][1] === 1, `curves[${i}] 的首点`)
}

function checkData(x: unknown): void {
  const d = keys(x, ['format', 'conclusions', 'trials', 'correction_note', 'fixed_note', 'curves', 'curve_note', 'order_note', 'data_through'], 'data')
  need(d.format === 'ar-1', 'data.format')
  need(Array.isArray(d.conclusions) && d.conclusions.length === IDS.length, 'data.conclusions')
  ;(d.conclusions as unknown[]).forEach((x, i) => {
    const c = keys(x, ['id', 'tier', 'status', 'text', 'text_note'], `conclusions[${i}]`)
    need(c.id === IDS[i] && c.tier === TIERS[i], `conclusions[${i}] 的编号`)
    need((ARENA_STATUSES as readonly unknown[]).includes(c.status), `conclusions[${i}].status`)
    need(c.text === null ? text(c.text_note, 80) : text(c.text, 200) && (c.text_note === null || text(c.text_note, 80)), `conclusions[${i}].text`)
  })
  const t = keys(d.trials, ['registered', 'runs', 'confirmatory'], 'data.trials')
  need((t.registered === null || int(t.registered)) && (t.runs === null || int(t.runs)) && t.confirmatory === IDS.length, 'data.trials')
  for (const k of ['correction_note', 'fixed_note', 'curve_note', 'order_note']) need(text(d[k], 300), `data.${k}`)
  need(Array.isArray(d.curves) && d.curves.length === STYLES.length, 'data.curves')
  ;(d.curves as unknown[]).forEach(checkCurve)
  need(typeof d.data_through === 'string' && DATE_RE.test(d.data_through), 'data.data_through')
}

export const vArena: Check = (x, path) => {
  try {
    checkData(x)
  } catch (e) {
    return e instanceof Bad ? `${path} ${e.message}` : `${path} 写法不对`
  }
  const v = findViolation(x, path)
  return v ? `${path} 有金额样式的内容：${v}` : null
}

export interface PlotMeta {
  firstDay: string
  lastDay: string
  lo: number
  hi: number
  yOne: number
}

/** 曲线的坐标元信息（起止日期、纵轴区间与 1.0 参考线位置） */
export function plotMeta(curves: Curve[], h: number, pad = 6): PlotMeta | null {
  const drawn = curves.filter((c) => c.points !== null)
  const days = [...new Set(drawn.flatMap((c) => c.points!.map((p) => p[0])))].sort()
  const vals = drawn.flatMap((c) => c.points!.map((p) => p[1]))
  if (days.length === 0) return null
  const lo = Math.min(...vals)
  const hi = Math.max(...vals)
  const span = hi - lo || 1
  const yOne = pad + (h - 2 * pad) * (1 - (1 - lo) / span)
  return { firstDay: days[0], lastDay: days[days.length - 1], lo, hi, yOne }
}

/** 对齐到日期并集的各风格序列（保持后端固定顺序，用于交互式周频十字线读数） */
export interface ArenaAligned {
  days: string[]
  byStyle: { style: Curve['style']; values: (number | null)[] }[]
}

export function arenaAligned(curves: Curve[]): ArenaAligned {
  const drawn = curves.filter((c) => c.points !== null)
  const days = [...new Set(drawn.flatMap((c) => c.points!.map((p) => p[0])))].sort()
  const byStyle = curves.map((c) => {
    const map = new Map((c.points ?? []).map((p) => [p[0], p[1]]))
    return { style: c.style, values: days.map((d) => map.get(d) ?? null) }
  })
  return { days, byStyle }
}

/** 曲线的画法：横轴按所有曲线日期的并集排，纵轴取所有点的最小、最大。顺序就是后端的固定顺序，不排序 */
export function plot(curves: Curve[], w: number, h: number, pad = 6): { style: string; d: string }[] {
  const drawn = curves.filter((c) => c.points !== null)
  const days = [...new Set(drawn.flatMap((c) => c.points!.map((p) => p[0])))].sort()
  const vals = drawn.flatMap((c) => c.points!.map((p) => p[1]))
  if (days.length === 0) return []
  const lo = Math.min(...vals)
  const hi = Math.max(...vals)
  const span = hi - lo || 1
  const xi = new Map(days.map((d, i) => [d, i]))
  const x = (d: string) => pad + ((w - 2 * pad) * (xi.get(d) ?? 0)) / Math.max(days.length - 1, 1)
  const y = (v: number) => pad + (h - 2 * pad) * (1 - (v - lo) / span)
  return drawn.map((c) => ({ style: c.style, d: c.points!.map((p, i) => `${i ? 'L' : 'M'}${x(p[0]).toFixed(1)} ${y(p[1]).toFixed(1)}`).join(' ') }))
}
