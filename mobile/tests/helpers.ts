import { fireEvent, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { phoneExpected, type PhoneExpected } from '../src/contract/calendar'
import type { ActionReceipt, SyncState } from '../src/contract/types'
import { exampleDays } from '../src/fixtures/build'
import { makeClock, type Bundle, type Clock } from '../src/data/snapshot'
import { buildToday, type TodayModel } from '../src/data/today'

export const FORBIDDEN: string[] = JSON.parse(readFileSync(join(__dirname, '..', 'scripts', 'forbidden_words.json'), 'utf8')).words

export const ZONE = 'Australia/Sydney'
export const ONLINE: SyncState = { online: true, last_sync_at: '2026-11-26T04:12:00+08:00' }
export const OFFLINE: SyncState = { online: false, last_sync_at: '2026-11-26T02:12:00+08:00' }

/** 示例"正常"场景的时刻：北京 11-26 06:13，离结果可见 3 小时 12 分 */
export const NOW_OK = '2026-11-26T06:13:00+08:00'
export const P = '2026-11-25'

const DAYS = exampleDays()

/** 示例日历下，某个时刻手机算出的应到日 */
export function phoneAt(now: string, dueRule = true): PhoneExpected {
  return phoneExpected(
    { days: DAYS, through: DAYS[DAYS.length - 1], ...(dueRule ? { due_rule: { tz: 'Australia/Sydney', time: '07:30', day_offset: 1, text: null } } : {}) },
    new Date(now),
  )
}

/** 一条动作响应，缺省是单条 */
export function receipt(over: Partial<ActionReceipt> = {}): ActionReceipt {
  const seq = over.seq ?? 143
  return {
    seq,
    hash: '7f2a91c0',
    recorded_at: '2026-11-26T08:41:00+08:00',
    timing: '结果可见前',
    seen: true,
    n: 1,
    items: [{ item_id: 'x', seq, hash: '7f2a91c0' }],
    replay: false,
    receipt_where: '网关日志',
    ...over,
  }
}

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
  // 后端 B5 的个股详情里有两处叫 price 的键，都不是金额：四维里"量价波动"那一维（后面跟着 coverage），和恒为空的价位层。
  // 只把这两种写法拿掉，别处出现的 price 键照样算
  const t = text.replace(/"price": (null|\{\s*"coverage")/g, '')
  if (/"(shares|qty|quantity|cost|market_value|pnl|principal|cash|proceeds|price|aum[a-z_]*)"/.test(t)) hits.push('金额类键名')
  if (/股数|市值|本金|到手|成本价|资金规模/.test(text)) hits.push('金额类词')
  return hits
}

/**
 * C10.1：今日页的卡片默认折叠，三个按钮要先点"记录"才出来。点开一张卡（已经开着或没有"记录"入口就什么都不做）。
 * 点开之后三个按钮必须都在，免得"每个按钮都置灰"这类断言在零个按钮上空过。
 */
export function openCard(card: HTMLElement): void {
  const r = within(card).queryByTestId('card-record')
  // 入口置灰（不能记）时点不开，也就没有三个按钮
  if (!r || (r as HTMLButtonElement).disabled) return
  fireEvent.click(r)
  const n = within(card)
    .queryAllByRole('button')
    .filter((b) => ['照做', '不照做', '部分照做'].includes(b.textContent ?? '')).length
  if (n !== 3) throw new Error(`点开之后应有三个按钮，实际 ${n} 个`)
}

/**
 * 示例模式切换示例场景（批次 3 的 3.3 起，调试区在 我 › 设置 › 版本 的最下面）。
 * 已经在那一页（调试区看得见）就直接点；否则走一遍导航。
 */
export function pickScenario(label: string): void {
  if (!screen.queryByTestId('scenarios')) {
    fireEvent.click(within(screen.getByRole('navigation')).getByText('我'))
    const settingsTab = screen.getByTestId('me-settings')
    if (settingsTab.tagName === 'BUTTON') fireEvent.click(settingsTab)
    fireEvent.click(screen.getByTestId('settings-row-version'))
  }
  fireEvent.click(within(screen.getByTestId('scenarios')).getByText(label))
}
