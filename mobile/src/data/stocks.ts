import type { StockIndex } from '../contract/types'
import { vStockIndex } from '../contract/validate'
import { readDoc, type Bundle } from './snapshot'

// 个股详情的文件名和目录（后端 B5：research/stocks.json、research/stock_<代码>.json）。

/** 文件名照后端的规则：代码小写、点换成下划线。拼出来不合文件名规则的（例如代码里有别的字符）返回空串，读不到就按缺失显示 */
export function stockFileOf(ticker: string): string {
  const f = `stock_${ticker.toLowerCase().replace(/\./g, '_')}.json`
  return /^[a-z0-9_]{1,40}\.json$/.test(f) ? f : ''
}

/** 目录里有没有这只票的详情文件。目录读不到时按"没有"算，不去猜 */
export function stockIndex(bundle: Bundle): Map<string, StockIndex['stocks'][number]> {
  const d = readDoc<StockIndex>(bundle, 'research', 'stocks.json', vStockIndex)
  const out = new Map<string, StockIndex['stocks'][number]>()
  if (!d || (d.env.status !== 'ok' && d.env.status !== 'stale') || d.env.data === null) return out
  for (const s of d.env.data.stocks) if (s.file === stockFileOf(s.ticker)) out.set(s.ticker, s)
  return out
}
