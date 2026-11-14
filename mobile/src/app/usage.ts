import { useEffect, useRef, useState } from 'react'

// 使用计数（产品方案 7.4 的"使用镜"，执行计划 5.3 的观察期指标"北京交易时段的打开次数占比"）。
//
// 只记在这台手机上，不上传；以后要上传必须另行裁决。记的只有四个数，按北京日期分桶：
// 打开几次、其中几次在交易时段、停留多少毫秒、其中多少在交易时段。不记看了哪一页、哪张卡。
// 真机上这份计数放在加密存储里，本机清空或设备被吊销时一起清掉。
//
// 交易时段：交易日的北京 09:30 到 11:30、13:00 到 15:00。是不是交易日看随快照下发的日历；
// 手机上没有日历、或这一天超出了日历的范围时，按周一到周五算。
// 一次"打开" = 应用从看不见变成看得见（冷启动，或从后台回到前台）。

export interface UsageDay {
  opens: number
  opensTrading: number
  ms: number
  msTrading: number
}
/** 键是北京日期 yyyy-MM-dd */
export type UsageLog = Record<string, UsageDay>

export interface UsageStore {
  load(): Promise<UsageLog>
  save(log: UsageLog): Promise<void>
}

export const USAGE_KEEP_DAYS = 60
/** 一次停留最多记这么久：手机亮着放在一边不算在看 */
export const MAX_VISIT_MS = 2 * 3600 * 1000

const H8 = 8 * 3600 * 1000
const SESSIONS: [number, number][] = [
  [9 * 60 + 30, 11 * 60 + 30],
  [13 * 60, 15 * 60],
]

/** 北京时间没有夏令时，固定 UTC+8 */
export function beijingDate(t: Date): string {
  return new Date(t.getTime() + H8).toISOString().slice(0, 10)
}

function isTradingDay(date: string, days: readonly string[] | null): boolean {
  if (days !== null && days.length > 0 && date >= days[0] && date <= days[days.length - 1]) return days.includes(date)
  const wd = new Date(`${date}T00:00:00Z`).getUTCDay()
  return wd >= 1 && wd <= 5
}

/** 某个北京日期的交易时段，写成绝对时刻的区间 */
function sessionsOf(date: string, days: readonly string[] | null): [number, number][] {
  if (!isTradingDay(date, days)) return []
  const midnight = new Date(`${date}T00:00:00Z`).getTime() - H8
  return SESSIONS.map(([a, b]) => [midnight + a * 60000, midnight + b * 60000])
}

export function inSession(t: Date, days: readonly string[] | null): boolean {
  const x = t.getTime()
  return sessionsOf(beijingDate(t), days).some(([a, b]) => x >= a && x < b)
}

/** [start, end) 这段时间里有多少毫秒落在交易时段 */
export function sessionOverlapMs(start: Date, end: Date, days: readonly string[] | null): number {
  let total = 0
  const last = beijingDate(end)
  // 逐个北京日期看；一段停留最多跨两天，这里多留几天的余量就停，免得坏时钟让它转个不停
  for (let d = beijingDate(start), i = 0; d <= last && i < 5; i++) {
    for (const [a, b] of sessionsOf(d, days)) total += Math.max(0, Math.min(b, end.getTime()) - Math.max(a, start.getTime()))
    d = new Date(new Date(`${d}T00:00:00Z`).getTime() + 86400000).toISOString().slice(0, 10)
  }
  return total
}

const day = (log: UsageLog, d: string): UsageDay => log[d] ?? { opens: 0, opensTrading: 0, ms: 0, msTrading: 0 }

/** 记一次打开。打开的那一刻在不在交易时段，决定它算不算"交易时段的打开" */
export function addOpen(log: UsageLog, at: Date, days: readonly string[] | null): UsageLog {
  const d = beijingDate(at)
  const x = day(log, d)
  return prune({ ...log, [d]: { ...x, opens: x.opens + 1, opensTrading: x.opensTrading + (inSession(at, days) ? 1 : 0) } }, d)
}

/** 记一段停留，记在开始那一刻的北京日期上。时钟倒走或时长为负的不记；超长的截到上限 */
export function addDwell(log: UsageLog, start: Date, end: Date, days: readonly string[] | null): UsageLog {
  const span = end.getTime() - start.getTime()
  if (!(span > 0)) return log
  const stop = new Date(start.getTime() + Math.min(span, MAX_VISIT_MS))
  const d = beijingDate(start)
  const x = day(log, d)
  return { ...log, [d]: { ...x, ms: x.ms + (stop.getTime() - start.getTime()), msTrading: x.msTrading + sessionOverlapMs(start, stop, days) } }
}

/** 只留最近 keep 天 */
export function prune(log: UsageLog, today: string, keep = USAGE_KEEP_DAYS): UsageLog {
  const cut = new Date(new Date(`${today}T00:00:00Z`).getTime() - (keep - 1) * 86400000).toISOString().slice(0, 10)
  const out: UsageLog = {}
  for (const [d, v] of Object.entries(log)) if (d >= cut && d <= today) out[d] = v
  return out
}

export interface UsageSummary extends UsageDay {
  days: number
  /** 交易时段打开次数占比；一次都没打开过是 null，不写成 0 */
  share: number | null
}

/** 截到 today（北京日期）为止最近 n 天的合计 */
export function summarize(log: UsageLog, today: string, n = 7): UsageSummary {
  const cut = new Date(new Date(`${today}T00:00:00Z`).getTime() - (n - 1) * 86400000).toISOString().slice(0, 10)
  const s: UsageDay = { opens: 0, opensTrading: 0, ms: 0, msTrading: 0 }
  for (const [d, v] of Object.entries(log)) {
    if (d < cut || d > today) continue
    s.opens += v.opens
    s.opensTrading += v.opensTrading
    s.ms += v.ms
    s.msTrading += v.msTrading
  }
  return { ...s, days: n, share: s.opens > 0 ? s.opensTrading / s.opens : null }
}

/** 读回来的东西不合规就当作没有：计数坏了不影响别的 */
export function parseUsage(raw: string | null | undefined): UsageLog {
  if (!raw) return {}
  try {
    const j = JSON.parse(raw) as unknown
    if (typeof j !== 'object' || j === null || Array.isArray(j)) return {}
    const out: UsageLog = {}
    for (const [d, v] of Object.entries(j as Record<string, unknown>)) {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(d) || typeof v !== 'object' || v === null) continue
      const x = v as Record<string, unknown>
      const num = (k: string) => (typeof x[k] === 'number' && Number.isFinite(x[k]) && (x[k] as number) >= 0 ? (x[k] as number) : 0)
      out[d] = { opens: num('opens'), opensTrading: num('opensTrading'), ms: num('ms'), msTrading: num('msTrading') }
    }
    return out
  } catch {
    return {}
  }
}

/**
 * 在应用外壳里用一次。看得见时记一次打开并立刻落地（之后进程被杀也不丢这一次）；
 * 变成看不见或卸载时补记这一段的停留。store 为空时不记。
 */
export function useUsage(store: UsageStore | null, days: readonly string[] | null, clock: () => Date = () => new Date()): UsageLog {
  const [log, setLog] = useState<UsageLog>({})
  const logRef = useRef<UsageLog>({})
  const daysRef = useRef(days)
  daysRef.current = days
  const clockRef = useRef(clock)
  clockRef.current = clock

  useEffect(() => {
    if (store === null) return
    let alive = true
    let ready = false
    let startedAt: Date | null = null
    const commit = (next: UsageLog) => {
      logRef.current = next
      if (alive) setLog(next)
      void store.save(next).catch(() => undefined)
    }
    const begin = () => {
      if (!ready || startedAt !== null || document.visibilityState !== 'visible') return
      startedAt = clockRef.current()
      commit(addOpen(logRef.current, startedAt, daysRef.current))
    }
    const end = () => {
      if (startedAt === null) return
      const s = startedAt
      startedAt = null
      commit(addDwell(logRef.current, s, clockRef.current(), daysRef.current))
    }
    const onVis = () => (document.visibilityState === 'visible' ? begin() : end())
    document.addEventListener('visibilitychange', onVis)
    void store.load().then(
      (l) => {
        logRef.current = l
        ready = true
        if (alive) {
          setLog(l)
          begin()
        }
      },
      () => {
        ready = true
        if (alive) begin()
      },
    )
    return () => {
      end()
      alive = false
      document.removeEventListener('visibilitychange', onVis)
    }
  }, [store])

  return log
}
