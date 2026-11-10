import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import type { SyncState } from '../src/contract/types'
import { makeClock, type Bundle, type Clock } from '../src/data/snapshot'
import { buildToday, type TodayModel } from '../src/data/today'

export const FORBIDDEN: string[] = JSON.parse(readFileSync(join(__dirname, '..', 'scripts', 'forbidden_words.json'), 'utf8')).words

export const ZONE = 'Australia/Sydney'
export const ONLINE: SyncState = { online: true, last_sync_at: '2026-11-26T04:12:00+08:00' }
export const OFFLINE: SyncState = { online: false, last_sync_at: '2026-11-26T02:12:00+08:00' }

/** 示例"正常"场景的时刻：北京 11-26 06:13，离结果可见 3 小时 12 分 */
export const NOW_OK = '2026-11-26T06:13:00+08:00'
export const P = '2026-11-25'

export function findForbidden(text: string): string[] {
  return FORBIDDEN.filter((w) => text.includes(w))
}

export function clockOf(bundle: Bundle, now: string): Clock {
  return makeClock(bundle, new Date(now))
}

export function modelOf(bundle: Bundle, now: string): TodayModel {
  return buildToday(bundle, clockOf(bundle, now))
}

/** 金额类内容的检查：货币符号、金额类键名、金额类中文词 */
export function findAmounts(text: string): string[] {
  const hits: string[] = []
  if (/[¥￥]/.test(text)) hits.push('货币符号')
  if (/amounts?"/.test(text)) hits.push('amounts')
  if (/"(shares|qty|quantity|cost|market_value|pnl|principal|cash|proceeds|price|aum[a-z_]*)"/.test(text)) hits.push('金额类键名')
  if (/股数|市值|本金|到手|成本价|资金规模/.test(text)) hits.push('金额类词')
  return hits
}
