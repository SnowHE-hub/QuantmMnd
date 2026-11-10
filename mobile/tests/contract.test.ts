import { describe, expect, it } from 'vitest'
import type { Envelope } from '../src/contract/types'
import { STATUSES } from '../src/contract/types'
import { deriveViewState, isEnvelope, showsContent, statusLabel } from '../src/contract/viewState'
import { loadToday } from '../src/data/snapshot'
import { SCENARIOS } from '../src/fixtures'
import { dualHm, md, parseTs, remainText, weekday } from '../src/util/time'
import { FIXTURE_NAMES, fixture, rawFixture } from './helpers'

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

describe('通用状态字段到页面状态', () => {
  it('六种 status 各自对应一种页面状态', () => {
    expect(deriveViewState(env({})).kind).toBe('ok')
    expect(deriveViewState(env({ status: 'stale' })).kind).toBe('stale')
    expect(deriveViewState(env({ status: 'missing', data: null })).kind).toBe('missing')
    expect(deriveViewState(env({ status: 'failed' })).kind).toBe('failed')
    expect(deriveViewState(env({ status: 'unknown', data: null })).kind).toBe('unknown')
    expect(deriveViewState(env({ status: 'insufficient' })).kind).toBe('insufficient')
    expect(STATUSES).toHaveLength(6)
  })

  it('没有快照是缺失，不是空白', () => {
    const v = deriveViewState(null)
    expect(v.kind).toBe('missing')
  })

  it('status 写着 ok 但日期对不上，按陈旧处理：旧数据不能冒充新数据', () => {
    const v = deriveViewState(env({ as_of: '2026-11-24', expected_as_of: '2026-11-25' }))
    expect(v).toMatchObject({ kind: 'stale', asOf: '2026-11-24', expected: '2026-11-25' })
  })

  it('status 写着 ok 但没有 data，按缺失处理', () => {
    expect(deriveViewState(env({ data: null })).kind).toBe('missing')
  })

  it('reason 原样带出；服务器没给时用固定说明，不留空', () => {
    expect(deriveViewState(env({ status: 'failed', reason: '昨晚的生产没有完成' }))).toMatchObject({
      reason: '昨晚的生产没有完成',
    })
    const v = deriveViewState(env({ status: 'failed', reason: '  ' }))
    expect(v.kind === 'failed' && v.reason.length > 0).toBe(true)
  })

  it('失败、缺失、未知时不显示内容', () => {
    expect(showsContent(deriveViewState(env({ status: 'failed' })))).toBe(false)
    expect(showsContent(deriveViewState(env({ status: 'missing' })))).toBe(false)
    expect(showsContent(deriveViewState(env({ status: 'unknown' })))).toBe(false)
    expect(showsContent(deriveViewState(env({ status: 'stale' })))).toBe(true)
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
    const { labels: _labels, ...noLabels } = env({})
    expect(isEnvelope(noLabels)).toBe(false)
    expect(isEnvelope(null)).toBe(false)
  })
})

describe('快照读取', () => {
  it('保留原始字节，不重新序列化', () => {
    const raw = rawFixture('ok')
    const snap = loadToday(raw)
    expect(snap?.raw).toBe(raw)
    expect(snap?.raw).not.toBe(JSON.stringify(snap?.env))
  })

  it('不是 JSON、或不合契约的内容按失败处理，不去猜', () => {
    expect(loadToday('<html>')?.env.status).toBe('failed')
    expect(loadToday('{"status":"fine","data":{"cards":[]}}')?.env.status).toBe('failed')
    expect(loadToday('{"status":"fine","data":{"cards":[]}}')?.env.data).toBeNull()
    expect(loadToday(null)).toBeNull()
  })
})

describe('示例快照', () => {
  it.each(FIXTURE_NAMES)('%s 合契约的外层结构，时间都带时区', (name) => {
    const e = fixture(name)
    expect(isEnvelope(e)).toBe(true)
    expect(parseTs(e.generated_at)).not.toBeNull()
    if (e.status !== 'ok') expect(e.reason).toBeTruthy()
    for (const c of e.data?.cards ?? []) {
      expect(parseTs(c.result_visible_at)).not.toBeNull()
      expect(parseTs(c.act_deadline)).not.toBeNull()
      expect(c.view_ref.ref).toBeTruthy()
    }
  })

  it.each(FIXTURE_NAMES)('%s 里没有任何金额：没有 amounts 字段，没有货币符号，没有股数和金额类键名', (name) => {
    const raw = rawFixture(name)
    expect(raw).not.toMatch(/amounts?"/)
    expect(raw).not.toMatch(/[¥￥$]/)
    expect(raw).not.toMatch(/"(shares|qty|quantity|cost|market_value|pnl|principal|cash|proceeds|price)"/)
    expect(raw).not.toMatch(/股数|市值|本金|到手|成本/)
  })

  it.each(FIXTURE_NAMES)('%s 里的代码都是带 x 的占位写法，不是真实代码', (name) => {
    const raw = rawFixture(name)
    expect(raw).not.toMatch(/\b[0-9]{6}\b/)
    for (const c of fixture(name).data?.cards ?? []) {
      if (c.ticker !== null) expect(c.ticker).toMatch(/^\d{3}xxx$/)
    }
  })

  it('每个场景都标明是示例', () => {
    for (const s of SCENARIOS) {
      if (s.raw && isEnvelope(JSON.parse(s.raw))) {
        expect(JSON.parse(s.raw).source).toContain('示例')
      }
    }
  })
})

describe('时间显示', () => {
  it('不带时区偏移的时间不接受', () => {
    expect(parseTs('2026-11-26T09:25:00')).toBeNull()
    expect(parseTs('2026-11-26T09:25:00+08:00')).not.toBeNull()
    expect(parseTs(null)).toBeNull()
  })

  it('同时给出北京时间和手机本地时间', () => {
    const d = parseTs('2026-11-26T09:25:00+08:00')!
    expect(dualHm(d, 'Australia/Sydney')).toBe('北京 09:25 / 本地 12:25')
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
