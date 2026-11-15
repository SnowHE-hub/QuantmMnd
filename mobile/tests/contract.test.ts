import { describe, expect, it } from 'vitest'
import { DEFAULT_DUE_RULE, dueAt, lagOf, latestClosed, phoneExpected, zonedTime } from '../src/contract/calendar'
import type { Envelope } from '../src/contract/types'
import { FALSIFY_CODES, IDEM_RE, STATUSES } from '../src/contract/types'
import { vCard, vHealth, vJudgeStatus, vSectionDoc, vUsersToday } from '../src/contract/validate'
import { deriveViewState, isEnvelope, showsContent, statusLabel } from '../src/contract/viewState'
import { newIdem } from '../src/data/gateway'
import { makeClock, parseDoc, readDoc, readLatest } from '../src/data/snapshot'
import { SCENARIOS, EXAMPLE } from '../src/fixtures'
import { dumps, exampleDays, patchFile, withFile } from '../src/fixtures/build'
import { dualHm, md, parseTs, remainText, weekday } from '../src/util/time'
import { NOW_OK, P, findAmounts, findForbidden, phoneAt } from './helpers'

// 北京 11-26 06:13：应到日 11-25，它的应到时刻（悉尼 11-26 07:30，即北京 04:30）已过
const PHONE = phoneAt(NOW_OK)

function env(over: Partial<Envelope<unknown>>): Envelope<unknown> {
  return {
    status: 'ok',
    reason: null,
    as_of: '2026-11-25',
    expected_as_of: '2026-11-25',
    generated_at: '2026-11-26T03:31:40+08:00',
    source: 't',
    labels: [],
    notes: [],
    data: {},
    ...over,
  }
}

describe('手机自己算应到的数据日（口径同后端 latest_closed）', () => {
  const days = ['2026-11-20', '2026-11-23', '2026-11-24', '2026-11-25', '2026-11-26', '2026-11-27', '2026-11-30']
  const at = (s: string) => new Date(s)

  it('北京 15:00 收盘之后当天才算已收盘', () => {
    expect(latestClosed(days, at('2026-11-26T14:59:00+08:00'))).toBe('2026-11-25')
    expect(latestClosed(days, at('2026-11-26T15:00:00+08:00'))).toBe('2026-11-26')
  })
  it('周末和非交易日往回找', () => {
    expect(latestClosed(days, at('2026-11-28T10:00:00+08:00'))).toBe('2026-11-27')
    expect(latestClosed(days, at('2026-11-30T09:00:00+08:00'))).toBe('2026-11-27')
  })
  it('按北京时间算，不按手机所在时区', () => {
    // 悉尼 11-26 17:30 是北京 11-26 14:30，还没收盘
    expect(latestClosed(days, at('2026-11-26T17:30:00+11:00'))).toBe('2026-11-25')
    expect(latestClosed(days, at('2026-11-26T18:00:00+11:00'))).toBe('2026-11-26')
  })
  it('早于日历起点返回空', () => {
    expect(latestClosed(days, at('2026-11-20T10:00:00+08:00'))).toBeNull()
  })
  it('没有日历、日历过期、日期早于起点时不猜，给出原因', () => {
    expect(phoneExpected(null, at(NOW_OK)).ok).toBe(false)
    expect(phoneExpected({ days, through: '2026-11-30' }, at('2026-12-01T10:00:00+08:00'))).toMatchObject({ ok: false })
    expect(phoneExpected({ days, through: '2026-11-30' }, at('2026-11-19T10:00:00+08:00'))).toMatchObject({ ok: false })
    expect(phoneExpected({ days, through: '2026-11-30' }, at(NOW_OK))).toMatchObject({ ok: true, expected: '2026-11-25' })
  })
})

describe('应到时刻和过期（口径同后端的 due_rule 和网关的 overdue）', () => {
  it('悉尼次日 07:30，夏令时和冬令时都对', () => {
    // 11 月是夏令时（UTC+11）；6 月是标准时间（UTC+10）
    expect(dueAt('2026-11-25', DEFAULT_DUE_RULE)!.toISOString()).toBe('2026-11-25T20:30:00.000Z')
    expect(dueAt('2026-06-10', DEFAULT_DUE_RULE)!.toISOString()).toBe('2026-06-10T21:30:00.000Z')
    expect(zonedTime('2026-11-26', '07:30', 'Asia/Shanghai')!.toISOString()).toBe('2026-11-25T23:30:00.000Z')
    expect(zonedTime('2026-11-26', '7点半', 'Australia/Sydney')).toBeNull()
    expect(zonedTime('2026-11-26', '07:30', 'Nowhere/City')).toBeNull()
  })

  it('收盘之后、应到时刻之前，落后一天：不算过期', () => {
    const p = phoneAt('2026-11-26T19:00:00+08:00')
    expect(p.ok && p.expected).toBe('2026-11-26')
    if (!p.ok) throw new Error('unreachable')
    expect(lagOf('2026-11-25', '2026-11-26', p)).toMatchObject({ behind: true, gap: 1, overdue: false })
    expect(deriveViewState(env({}), p)).toMatchObject({ kind: 'ok', pending: { expected: '2026-11-26' } })
  })

  it('过了应到时刻还落后：过期', () => {
    // 悉尼 11-27 07:30 是北京 11-27 04:30
    const before = phoneAt('2026-11-27T04:29:00+08:00')
    const after = phoneAt('2026-11-27T04:30:00+08:00')
    expect(deriveViewState(env({}), before).kind).toBe('ok')
    expect(deriveViewState(env({}), after)).toMatchObject({ kind: 'stale', asOf: '2026-11-25', expected: '2026-11-26', by: 'phone' })
  })

  it('落后不止一个交易日：不用等应到时刻，直接算过期', () => {
    const p = phoneAt('2026-11-27T16:00:00+08:00')
    expect(p.ok && p.expected).toBe('2026-11-27')
    expect(deriveViewState(env({}), p).kind).toBe('stale')
  })

  it('不落后时没有提示', () => {
    expect(deriveViewState(env({}), PHONE)).toEqual({ kind: 'ok' })
  })

  it('旧日历里没有 due_rule：用缺省规则，结果相同', () => {
    expect(deriveViewState(env({}), phoneAt('2026-11-26T19:00:00+08:00', false))).toMatchObject({ kind: 'ok', pending: { expected: '2026-11-26' } })
  })

  it('证据不足的内容同样带这个提示', () => {
    expect(deriveViewState(env({ status: 'insufficient' }), phoneAt('2026-11-26T19:00:00+08:00'))).toMatchObject({ kind: 'insufficient', pending: { expected: '2026-11-26' } })
  })
})

describe('服务器标了 stale，手机必须显示陈旧（Judge C2 的 K-1）', () => {
  // 悉尼 11-26 06:40 是北京 03:40：应到日 11-25，它的应到时刻（悉尼 07:30）还没到
  const EARLY = phoneAt('2026-11-26T03:40:00+08:00')

  it('这个时刻手机自己的判断是：11-25 的数据没过期', () => {
    expect(deriveViewState(env({}), EARLY)).toEqual({ kind: 'ok' })
  })

  it('服务器对停住的纸面账本单独标了 stale（落后一天）：应到时刻之前也显示陈旧', () => {
    const v = deriveViewState(env({ status: 'stale', as_of: '2026-11-24', expected_as_of: '2026-11-25', reason: '纸面账本停在 2026-11-24，不是 2026-11-25' }), EARLY)
    expect(v).toMatchObject({ kind: 'stale', asOf: '2026-11-24', expected: '2026-11-25', reason: '纸面账本停在 2026-11-24，不是 2026-11-25', by: 'server' })
    expect('pending' in v).toBe(false)
  })

  it('服务器写的数据日早于它自己写的应到日，哪怕 status 写着 ok：陈旧，不显示成数据还没到', () => {
    const p = phoneAt('2026-11-24T04:00:00+08:00')
    const v = deriveViewState(env({ status: 'ok', as_of: '2026-11-20', expected_as_of: '2026-11-23' }), p)
    expect(v.kind).toBe('stale')
  })

  it('整份快照被导出任务标了 stale：应到时刻之前也是陈旧，不是数据还没到', () => {
    // 数据日 11-20，应到 11-23，悉尼 11-24 07:00（北京 04:00）
    const v = deriveViewState(env({ status: 'stale', as_of: '2026-11-20', expected_as_of: '2026-11-23', reason: '应为 2026-11-23，现为 2026-11-20' }), phoneAt('2026-11-24T04:00:00+08:00'))
    expect(v).toMatchObject({ kind: 'stale', by: 'server' })
  })

  it('status 是 stale 而两个日期相等：照样显示陈旧', () => {
    expect(deriveViewState(env({ status: 'stale', reason: '服务器说它旧了' }), EARLY)).toMatchObject({ kind: 'stale', reason: '服务器说它旧了' })
  })

  it('两边取更差的：服务器说没问题、手机算出过期，也是陈旧', () => {
    expect(deriveViewState(env({}), phoneAt('2026-12-01T10:00:00+08:00'))).toMatchObject({ kind: 'stale', by: 'phone' })
  })

  it('数据还没到的提示只在服务器说 ok、手机算出落后一天且没过应到时刻时出现', () => {
    const evening = phoneAt('2026-11-26T19:00:00+08:00')
    expect(deriveViewState(env({}), evening)).toMatchObject({ kind: 'ok', pending: { expected: '2026-11-26' } })
    expect(deriveViewState(env({ status: 'stale' }), evening).kind).toBe('stale')
  })
})

describe('日历自相矛盾时不猜', () => {
  it('days 的最后一天和 through 对不上：判断不了，按未知处理', () => {
    const days = ['2026-11-24', '2026-11-25']
    const p = phoneExpected({ days, through: '2027-12-31' }, new Date('2026-12-10T10:00:00+08:00'))
    expect(p.ok).toBe(false)
    expect(deriveViewState(env({}), p).kind).toBe('unknown')
  })
})

describe('通用状态字段到页面状态', () => {
  it('六种 status 各自对应一种页面状态', () => {
    expect(deriveViewState(env({}), PHONE).kind).toBe('ok')
    expect(deriveViewState(env({ status: 'stale', as_of: '2026-11-24' }), PHONE).kind).toBe('stale')
    expect(deriveViewState(env({ status: 'missing', data: null }), PHONE).kind).toBe('missing')
    expect(deriveViewState(env({ status: 'failed' }), PHONE).kind).toBe('failed')
    expect(deriveViewState(env({ status: 'unknown', data: null }), PHONE).kind).toBe('unknown')
    expect(deriveViewState(env({ status: 'insufficient' }), PHONE).kind).toBe('insufficient')
    expect(STATUSES).toHaveLength(6)
  })

  it('没有快照是缺失，不是空白', () => {
    expect(deriveViewState(null, PHONE).kind).toBe('missing')
  })

  it('Judge C-1：快照自己两个日期相等，但手机算出今天应有更晚的数据日，判陈旧', () => {
    const v = deriveViewState(env({}), phoneAt('2026-12-01T10:00:00+08:00'))
    expect(v).toMatchObject({ kind: 'stale', asOf: '2026-11-25', expected: '2026-11-30', by: 'phone' })
  })

  it('服务器写的应到日比手机算的还晚时，取较晚的那个', () => {
    const v = deriveViewState(env({ as_of: '2026-11-24', expected_as_of: '2026-11-26' }), PHONE)
    expect(v).toMatchObject({ kind: 'stale', expected: '2026-11-26' })
  })

  it('Judge C-2：status 是 ok 但 as_of 或 expected_as_of 为空，按未知处理', () => {
    expect(deriveViewState(env({ as_of: null }), PHONE).kind).toBe('unknown')
    expect(deriveViewState(env({ expected_as_of: null }), PHONE).kind).toBe('unknown')
    expect(deriveViewState(env({ status: 'stale', as_of: null }), PHONE).kind).toBe('unknown')
    expect(deriveViewState(env({ status: 'insufficient', expected_as_of: null }), PHONE).kind).toBe('unknown')
  })

  it('手机算不出应到日（没有日历）时按未知处理，不当正常', () => {
    const v = deriveViewState(env({}), { ok: false, reason: '手机上没有交易日历' })
    expect(v).toEqual({ kind: 'unknown', reason: '手机上没有交易日历' })
  })

  it('数据日晚于手机算出的应到日：手机时间多半不对，按未知处理', () => {
    expect(deriveViewState(env({}), phoneAt('2026-11-25T10:00:00+08:00')).kind).toBe('unknown')
  })

  it('status 写着 ok 但没有 data，按缺失处理', () => {
    expect(deriveViewState(env({ data: null }), PHONE).kind).toBe('missing')
  })

  it('reason 原样带出；服务器没给时用固定说明，不留空', () => {
    expect(deriveViewState(env({ status: 'failed', reason: '这一天的数据更新没有完成' }), PHONE)).toMatchObject({ reason: '这一天的数据更新没有完成' })
    const v = deriveViewState(env({ status: 'failed', reason: '  ' }), PHONE)
    expect(v.kind === 'failed' && v.reason.length > 0).toBe(true)
  })

  it('失败、缺失、未知时不显示内容', () => {
    expect(showsContent(deriveViewState(env({ status: 'failed' }), PHONE))).toBe(false)
    expect(showsContent(deriveViewState(env({ status: 'missing' }), PHONE))).toBe(false)
    expect(showsContent(deriveViewState(env({ status: 'unknown' }), PHONE))).toBe(false)
    expect(showsContent(deriveViewState(env({ as_of: null }), PHONE))).toBe(false)
    expect(showsContent(deriveViewState(env({ status: 'stale', as_of: '2026-11-24' }), PHONE))).toBe(true)
  })

  it('状态标签文字', () => {
    expect(statusLabel('ok')).toBeNull()
    expect(statusLabel('stale', '11-21')).toBe('陈旧（截至 11-21）')
    expect(statusLabel('missing', null, '当天没有生成备忘')).toBe('缺失（当天没有生成备忘）')
    expect(statusLabel('failed')).toBe('失败')
    expect(statusLabel('unknown')).toBe('未知')
    expect(statusLabel('insufficient')).toBe('证据不足')
  })

  it('外层结构检查：缺字段或 status 不在六种之内都不算', () => {
    expect(isEnvelope(env({}))).toBe(true)
    expect(isEnvelope({ status: 'fine', data: {} })).toBe(false)
    expect(isEnvelope({ ...env({}), status: 'OK' })).toBe(false)
    expect(isEnvelope({ ...env({}), labels: [1] })).toBe(false)
    const { labels: _labels, ...noLabels } = env({})
    expect(isEnvelope(noLabels)).toBe(false)
    expect(isEnvelope(null)).toBe(false)
  })
})

describe('Judge C-3：内层结构校验', () => {
  const okStatus = JSON.parse(EXAMPLE.OK.files[`${P}/judge/status.json`])

  it('合结构的内容通过', () => {
    expect(vJudgeStatus(okStatus.data, 'data')).toBeNull()
    expect(vSectionDoc(JSON.parse(EXAMPLE.OK.files[`${P}/research/paper_orders.json`]).data, 'data')).toBeNull()
    expect(vHealth(JSON.parse(EXAMPLE.OK.files[`${P}/ops/health.json`]).data, 'data')).toBeNull()
    expect(vUsersToday(JSON.parse(EXAMPLE.OK.files[`${P}/me/today.json`]).data, 'data')).toBeNull()
  })

  it('data 是空对象、缺字段、类型不对，都指出是哪个字段', () => {
    expect(vJudgeStatus({}, 'data')).toContain('data.data_through 缺失')
    expect(vJudgeStatus({ ...okStatus.data, result_visible_at: '2026-11-26T09:25:00' }, 'data')).toContain('result_visible_at')
    expect(vJudgeStatus([], 'data')).toContain('不是对象')
    const card = JSON.parse(EXAMPLE.OK.files[`${P}/research/paper_orders.json`]).data.cards[0]
    expect(vCard(card, 'c')).toBeNull()
    expect(vCard({ ...card, rationale: null, action: null }, 'c')).toBeNull()
    expect(vCard({ ...card, freeze_state: '未冻结' }, 'c')).toContain('freeze_state')
    const { view_ref: _v, ...noRef } = card
    expect(vCard(noRef, 'c')).toContain('view_ref 缺失')
  })

  it('内层不合结构的文件按失败处理，data 置空，原因里写明字段', () => {
    const doc = parseDoc(dumps({ ...okStatus, data: {} }), vJudgeStatus)
    expect(doc?.env.status).toBe('failed')
    expect(doc?.env.data).toBeNull()
    expect(doc?.env.reason).toContain('data_through')
  })

  it('不是 JSON、外层不合契约的内容同样按失败处理，不去猜', () => {
    expect(parseDoc('<html>', vJudgeStatus)?.env.status).toBe('failed')
    expect(parseDoc('{"status":"fine","data":{"cards":[]}}', vJudgeStatus)?.env.status).toBe('failed')
    expect(parseDoc(undefined, vJudgeStatus)).toBeNull()
  })
})

describe('快照的读法', () => {
  it('入口是 latest.json，路径是 <数据日>/<树>/<文件>', () => {
    expect(readLatest(EXAMPLE.OK)).toMatchObject({ data_date: P, path: P })
    expect(Object.keys(EXAMPLE.OK.files)).toContain(`${P}/judge/status.json`)
    expect(Object.keys(EXAMPLE.OK.files)).toContain(`${P}/research/veto_summary.json`)
    expect(Object.keys(EXAMPLE.OK.files)).toContain(`${P}/ops/health.json`)
  })

  it('入口缺失或坏掉时，什么都读不到', () => {
    expect(readDoc({ latestRaw: null, files: EXAMPLE.OK.files }, 'judge', 'status.json', vJudgeStatus)).toBeNull()
    expect(readDoc({ latestRaw: '{"data_date":1}', files: EXAMPLE.OK.files }, 'judge', 'status.json', vJudgeStatus)).toBeNull()
  })

  it('保留原始字节，不重新序列化', () => {
    const raw = EXAMPLE.OK.files[`${P}/judge/status.json`]
    const odd = raw.replace('{\n', '{\n\n  ')
    const doc = readDoc(withFile(EXAMPLE.OK, `${P}/judge/status.json`, odd), 'judge', 'status.json', vJudgeStatus)
    expect(doc?.raw).toBe(odd)
    expect(doc?.raw).not.toBe(JSON.stringify(doc?.env))
  })

  it('示例时钟下各场景的日历判断', () => {
    expect(makeClock(EXAMPLE.OK, new Date(NOW_OK)).phone).toMatchObject({ ok: true, expected: P, rule: { tz: 'Australia/Sydney', time: '07:30', day_offset: 1 } })
    expect(makeClock(EXAMPLE.OK, new Date('2026-12-01T10:00:00+08:00')).phone).toMatchObject({ ok: true, expected: '2026-11-30' })
    expect(makeClock(withFile(EXAMPLE.OK, `${P}/judge/calendar.json`, null), new Date(NOW_OK)).phone.ok).toBe(false)
  })
})

describe('示例快照', () => {
  const all = SCENARIOS.flatMap((s) => Object.entries(s.bundle.files).map(([path, raw]) => [s.id, path, raw] as const))

  it('每个文件都标明是示例', () => {
    for (const [, , raw] of all) {
      const x = JSON.parse(raw)
      if (isEnvelope(x)) expect(x.source).toContain('示例')
    }
  })

  it('没有任何金额：没有 amounts 字段，没有货币符号，没有股数和金额类键名', () => {
    for (const [id, path, raw] of all) expect([id, path, findAmounts(raw)]).toEqual([id, path, []])
  })

  // C10（站长要求）：示例代码改成合法形状（6 位数字加交易所后缀），名称一律是"示例××"，页面顶上的示例条写明是示例。
  // 不许出现不带后缀的 6 位数字代码；带后缀的代码所在的卡片或行，名称都以"示例"开头。
  it('代码都是带交易所后缀的示例写法，名称都是示例', () => {
    let n = 0
    for (const [id, path, raw] of all) {
      if (path.endsWith('calendar.json')) continue
      expect([id, path, /(?<![0-9a-f])[0-9]{6}(?![0-9a-f])(?!(\.(SH|SZ|BJ)|_(sh|sz|bj))\b)/.test(raw)]).toEqual([id, path, false])
      const walk = (x: unknown): void => {
        if (Array.isArray(x)) return x.forEach(walk)
        if (x === null || typeof x !== 'object') return
        const o = x as Record<string, unknown>
        if (typeof o.ticker === 'string' && /^\d{6}\.(SH|SZ|BJ)$/.test(o.ticker)) {
          n += 1
          expect([id, path, o.ticker, typeof o.name === 'string' && o.name.startsWith('示例')]).toEqual([id, path, o.ticker, true])
        }
        Object.values(o).forEach(walk)
      }
      walk(JSON.parse(raw))
    }
    expect(n).toBeGreaterThan(20)
  })

  it('没有禁用词', () => {
    for (const [id, path, raw] of all) expect([id, path, findForbidden(raw)]).toEqual([id, path, []])
  })

  it('时间都带时区；状态不是 ok 时都有原因', () => {
    for (const [, , raw] of all) {
      const x = JSON.parse(raw)
      if (!isEnvelope(x)) continue
      expect(parseTs(x.generated_at)).not.toBeNull()
      if (x.status !== 'ok') expect(x.reason).toBeTruthy()
    }
  })

  it('"未冻结"在快照里是 status=missing 加标签，不是 freeze_state 的取值', () => {
    const brain = JSON.parse(EXAMPLE.EMPTY.files['2026-11-19/research/brain.json'])
    expect(brain.status).toBe('missing')
    expect(brain.labels).toContain('未冻结')
    for (const [, , raw] of all) expect(raw).not.toContain('"freeze_state": "未冻结"')
  })

  it('示例日历只含周一到周五', () => {
    const d = exampleDays('2026-11-20', '2026-11-30')
    expect(d).toEqual(['2026-11-20', '2026-11-23', '2026-11-24', '2026-11-25', '2026-11-26', '2026-11-27', '2026-11-30'])
  })

  it('patchFile 只改指定的文件', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/judge/status.json`, (d) => {
      d.as_of = null
    })
    expect(b.files[`${P}/judge/regime.json`]).toBe(EXAMPLE.OK.files[`${P}/judge/regime.json`])
    expect(JSON.parse(b.files[`${P}/judge/status.json`]).as_of).toBeNull()
  })
})

describe('写接口的约定', () => {
  it('证伪条件的四个代码以预登记增补 W4 为准', () => {
    expect([...FALSIFY_CODES].sort()).toEqual(['below_ma20', 'downgrade_event', 'earnings_miss', 'underperform_pool_20d'])
  })
  it('幂等编号是 32 位小写十六进制', () => {
    for (let i = 0; i < 50; i++) expect(newIdem()).toMatch(IDEM_RE)
    expect(IDEM_RE.test('ABCDEF0123456789abcdef0123456789')).toBe(false)
    expect(IDEM_RE.test('abc')).toBe(false)
  })
})

describe('时间显示', () => {
  it('不带时区偏移的时间不接受', () => {
    expect(parseTs('2026-11-26T09:25:00')).toBeNull()
    expect(parseTs('2026-11-26T09:25:00+08:00')).not.toBeNull()
    expect(parseTs(null)).toBeNull()
  })
  it('同时给出北京时间和手机本地时间', () => {
    expect(dualHm(parseTs('2026-11-26T09:25:00+08:00')!, 'Australia/Sydney')).toBe('北京 09:25 / 本地 12:25')
  })
  it('倒计时文字', () => {
    const t = parseTs('2026-11-26T09:25:00+08:00')!
    expect(remainText(t, parseTs('2026-11-26T06:13:00+08:00')!)).toBe('3 小时 12 分')
    expect(remainText(t, parseTs('2026-11-26T09:19:00+08:00')!)).toBe('6 分钟')
    expect(remainText(t, parseTs('2026-11-26T09:25:00+08:00')!)).toBeNull()
  })
  it('日期和星期', () => {
    expect(md('2026-11-25')).toBe('11-25')
    expect(weekday('2026-11-25')).toBe('周三')
    expect(md(null)).toBe('—')
  })
})
