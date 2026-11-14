import { findDuplicateKey } from '../contract/strictJson'
import { phoneExpected, type PhoneExpected } from '../contract/calendar'
import type { Envelope, Latest, LiveNow, TradingCalendar } from '../contract/types'
import { vCalendar, vLatest, type Check } from '../contract/validate'
import { deriveViewState, isEnvelope, type ViewState } from '../contract/viewState'

// 手机上的一份快照。入口是 latest（网关 sync/latest 给出的那一段），
// 文件的键是 <数据日>/<树>/<文件>，树的名字与网关路径一致：judge、research、ops、me。
// 一份快照固定在一代上：同步时全部文件校验通过才整份换上，不会半新半旧。
//
// 每个文件的原始字节原样保存（这里是字符串原文），以后用来在电脑上复算哈希和摘要；
// 解析只用于显示，任何地方都不重新序列化再存。
//
// 本阶段快照只放在内存里，不写入手机存储。理由见 mobile/README.md。
export interface Bundle {
  latestRaw: string | null
  /** 键是 <数据日>/<树>/<文件> */
  files: Record<string, string>
  /** 同步那一刻服务器按它的时钟算的应到日。只作参考，过期判断以手机自己算的为准 */
  serverNow?: LiveNow | null
}

export const EMPTY_BUNDLE: Bundle = { latestRaw: null, files: {} }

/** me 是用户树：网关把它换成已验证设备的用户，路径里没有用户编号 */
export type Tree = 'judge' | 'research' | 'ops' | 'me'

export interface Doc<T> {
  raw: string
  env: Envelope<T>
}

function broken<T>(why: string): Envelope<T> {
  return { status: 'failed', reason: why, as_of: null, expected_as_of: null, generated_at: '', source: '手机本地检查', labels: [], notes: [], data: null }
}

/** 读入口。入口缺失或不合结构时返回 null，其余文件一律读不到。 */
export function readLatest(bundle: Bundle): Latest | null {
  if (bundle.latestRaw === null) return null
  try {
    const x: unknown = JSON.parse(bundle.latestRaw)
    return vLatest(x, 'latest') === null ? (x as Latest) : null
  } catch {
    return null
  }
}

/**
 * 解析一份文件。三道检查，任何一道不过都按失败处理、data 置空，不去猜内容：
 * 是不是合法的 JSON；外层九个字段合不合契约；内层 data 合不合这个文件的结构。
 * 返回 null 表示手机上没有这个文件。
 */
export function parseDoc<T>(raw: string | undefined | null, check: Check): Doc<T> | null {
  if (raw === undefined || raw === null) return null
  // 重复的键：JSON.parse 会悄悄取后一个。出现了说明内容被改过，整份不要（主控 C6 第 4 条）
  const dup = findDuplicateKey(raw)
  if (dup) return { raw, env: broken(`收到的内容里有重复的键（${dup}），没有显示`) }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return { raw, env: broken('收到的内容不是合法的 JSON，没有显示') }
  }
  if (!isEnvelope(parsed)) return { raw, env: broken('收到的内容缺少状态字段，没有显示') }
  if (parsed.data !== null) {
    const err = check(parsed.data, 'data')
    if (err) return { raw, env: broken(`收到的内容结构不对，没有显示（${err}）`) }
  }
  return { raw, env: parsed as Envelope<T> }
}

export function readDoc<T>(bundle: Bundle, tree: Tree, file: string, check: Check): Doc<T> | null {
  const latest = readLatest(bundle)
  if (latest === null) return null
  return parseDoc<T>(bundle.files[`${latest.path}/${tree}/${file}`], check)
}

/** 手机时钟加随快照下发的交易日历 */
export interface Clock {
  now: Date
  phone: PhoneExpected
}

export function makeClock(bundle: Bundle, now: Date): Clock {
  const cal = readDoc<TradingCalendar>(bundle, 'judge', 'calendar.json', vCalendar)
  // 日历文件自己的状态不参与判断：哪怕它被标成陈旧，里面的日子仍然是对的，到期日另有检查。
  return { now, phone: phoneExpected(cal?.env.data ?? null, now) }
}

export interface Loaded<T> {
  view: ViewState
  /** 只有在 view 可以显示内容时才有 */
  data: T | null
  env: Envelope<T> | null
}

export function load<T>(bundle: Bundle, clock: Clock, tree: Tree, file: string, check: Check): Loaded<T> {
  const doc = readDoc<T>(bundle, tree, file, check)
  const view = deriveViewState(doc?.env ?? null, clock.phone)
  const shows = view.kind === 'ok' || view.kind === 'insufficient' || view.kind === 'stale'
  return { view, data: shows ? (doc?.env.data ?? null) : null, env: doc?.env ?? null }
}
