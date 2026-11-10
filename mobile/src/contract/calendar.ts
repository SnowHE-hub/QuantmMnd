import type { TradingCalendar } from './types'

// 手机自己算"现在应有哪个数据日"。口径与后端一致（timing.py 的 latest_closed）：
// 北京时间 15:00 收盘之后，当天才算已经收盘。
// 这样家里电脑关着的时候，手机也知道手上的快照是不是过期了。

const CLOSE_MINUTES = 15 * 60

function beijing(now: Date): { date: string; minutes: number } {
  // 北京时间没有夏令时，固定 UTC+8。
  const t = new Date(now.getTime() + 8 * 3600 * 1000)
  return { date: t.toISOString().slice(0, 10), minutes: t.getUTCHours() * 60 + t.getUTCMinutes() }
}

/** now 时已经收盘的最近一个交易日；日历里找不到返回 null */
export function latestClosed(days: readonly string[], now: Date): string | null {
  const { date, minutes } = beijing(now)
  let i = -1
  for (let k = days.length - 1; k >= 0; k--) {
    if (days[k] <= date) {
      i = k
      break
    }
  }
  if (i >= 0 && days[i] === date && minutes < CLOSE_MINUTES) i -= 1
  return i >= 0 ? days[i] : null
}

export type PhoneExpected = { ok: true; expected: string } | { ok: false; reason: string }

/** 判断不了的时候不猜：日历缺失、过期、或手机日期早于日历起点，都如实返回原因 */
export function phoneExpected(cal: TradingCalendar | null, now: Date): PhoneExpected {
  if (cal === null || cal.days.length === 0) {
    return { ok: false, reason: '手机上没有交易日历，判断不了内容是不是过期了' }
  }
  const { date } = beijing(now)
  if (date > cal.through) {
    return { ok: false, reason: `手机上的交易日历只到 ${cal.through}，判断不了内容是不是过期了` }
  }
  const d = latestClosed(cal.days, now)
  if (d === null) {
    return { ok: false, reason: '手机的日期早于交易日历的起点，手机时间可能不对' }
  }
  return { ok: true, expected: d }
}
