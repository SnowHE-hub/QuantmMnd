import type { StockDoc } from '../contract/types'
import { actionText } from './action'
import { vStockDoc } from '../contract/validate'
import { readDoc, type Bundle } from './snapshot'
import { stockFileOf, stockIndex } from './stocks'

// C11（用户原话"每条建议带证据和反方理由"）：今日卡片上的"反方 N"。
// 后端目前没有为今日卡片单独导出反方条数；这里用已有的导出推出来：
// 个股详情文件（research/stock_<代码>.json）里"什么能证明这是错的"三层，逐项数一遍。
//   系统层：每一句算一项；
//   个股层：否决规则命中、无法核查、覆盖率不足的维度、风险标记、大脑标记，每个名字算一项；
//   价位层：这一版手机不显示价位，不计数。
// 否决规则"给不出"（veto 为 null）时不算 0，照样只数能数的那几项，页面上写明哪一层没有给出。
// 没有个股详情文件、或文件读不了：不给数，写"未提供"，不编造。

export type Counter =
  | { kind: 'known'; n: number; items: string[]; missing: string[] }
  | { kind: 'none'; reason: string }

/** 一只票"什么能证明这是错的"里能数的每一项（文字），以及没有给出的那几层 */
export function counterItems(d: StockDoc): { items: string[]; missing: string[] } {
  const w = d.wrong_if
  const items: string[] = []
  const missing: string[] = []
  for (const t of w.system) items.push(`系统层：${t}`)
  if (w.system.length === 0) missing.push('系统层')
  const s = w.stock
  if (s.veto === null) missing.push('否决规则')
  else {
    for (const h of s.veto.hits) items.push(`否决规则命中：${h.name}`)
    for (const h of s.veto.unknown) items.push(`无法核查：${h.name}`)
  }
  for (const p of s.thin_pillars) items.push(`覆盖率不足的维度：${p}`)
  for (const f of s.risk_flags) items.push(`风险标记：${f.text}`)
  for (const b of s.brain) items.push(`大脑标记：${[actionText(b.action), b.rationale].filter(Boolean).join('：') || '没有写明'}`)
  return { items, missing }
}

/** 这只票有没有个股详情文件（目录里有、文件名合规则） */
export function hasStockDetail(bundle: Bundle, ticker: string | null): boolean {
  return ticker !== null && stockIndex(bundle).has(ticker)
}

/** 卡片上的"反方 N"。没有详情文件或读不了时给出原因 */
export function counterFor(bundle: Bundle, ticker: string | null): Counter {
  if (ticker === null) return { kind: 'none', reason: '这张卡没有股票代码' }
  if (!hasStockDetail(bundle, ticker)) return { kind: 'none', reason: '这只票没有个股详情文件，反方理由未提供' }
  const doc = readDoc<StockDoc>(bundle, 'research', stockFileOf(ticker), vStockDoc)
  if (doc === null || (doc.env.status !== 'ok' && doc.env.status !== 'stale') || doc.env.data === null) {
    return { kind: 'none', reason: '个股详情文件读不了，反方理由未提供' }
  }
  const { items, missing } = counterItems(doc.env.data)
  return { kind: 'known', n: items.length, items, missing }
}
