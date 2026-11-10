// 时间只做显示和倒计时。截止时刻由服务器给出，手机不自己算。

const BEIJING = 'Asia/Shanghai'

function parts(d: Date, timeZone?: string): Record<string, string> {
  const f = new Intl.DateTimeFormat('en-GB', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  })
  const o: Record<string, string> = {}
  for (const p of f.formatToParts(d)) o[p.type] = p.value
  return o
}

/** 必须带时区偏移。不带偏移的时间不接受，避免按手机时区误读。 */
export function parseTs(iso: string | null | undefined): Date | null {
  if (!iso) return null
  if (!/(Z|[+-]\d{2}:\d{2})$/.test(iso)) return null
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? null : d
}

/** "09:25"；timeZone 不给就是手机本地 */
export function hm(d: Date, timeZone?: string): string {
  const p = parts(d, timeZone)
  return `${p.hour}:${p.minute}`
}

/** "11-25 09:25" */
export function mdhm(d: Date, timeZone?: string): string {
  const p = parts(d, timeZone)
  return `${p.month}-${p.day} ${p.hour}:${p.minute}`
}

/** 同时给出北京时间和手机本地时间 */
export function dualHm(d: Date, localZone?: string): string {
  return `北京 ${hm(d, BEIJING)} / 本地 ${hm(d, localZone)}`
}

export function beijingHm(d: Date): string {
  return hm(d, BEIJING)
}

export function beijingMdhm(d: Date): string {
  return mdhm(d, BEIJING)
}

/** "11-25" 取自 "2026-11-25" */
export function md(date: string | null | undefined): string {
  if (!date) return '—'
  const m = /^\d{4}-(\d{2})-(\d{2})$/.exec(date)
  return m ? `${m[1]}-${m[2]}` : date
}

const WEEK = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']

export function weekday(date: string | null | undefined): string {
  if (!date) return ''
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date)
  if (!m) return ''
  return WEEK[new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).getUTCDay()]
}

/** 剩余时间的文字；已过返回 null */
export function remainText(target: Date, now: Date): string | null {
  const ms = target.getTime() - now.getTime()
  if (ms <= 0) return null
  const min = Math.floor(ms / 60000)
  if (min < 1) return '不到 1 分钟'
  const h = Math.floor(min / 60)
  const m = min % 60
  if (h === 0) return `${m} 分钟`
  return m === 0 ? `${h} 小时` : `${h} 小时 ${m} 分`
}
