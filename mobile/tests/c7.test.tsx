import { beforeEach, describe, expect, it } from 'vitest'
import { Session } from '../src/app/session'
import { AMOUNT_RE, findViolation, normalizeForCheck } from '../src/contract/privacy'
import { findDuplicateKey, jsonShapeProblem } from '../src/contract/strictJson'
import { anyValue } from '../src/contract/validate'
import { parseHoldings } from '../src/data/holdings'
import { parseDoc } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { exampleHoldings } from '../src/fixtures/b5'
import { memoryPlatform } from '../src/platform/memory'
import { fakeGateway, type FakeGateway } from './fakeGateway'
import { NOW_OK, P } from './helpers'
import { APP_TIMEOUT } from './timeouts'

// 客户端 C7：Judge C5 复核的 F-1、F-3、F-4（F-2 在 build.gradle 里，由构建实测）。

const ZW = String.fromCharCode(0x200b)
const DIGEST = 'ab'.repeat(32)
const ROW_ID = (k: number) => `pv:${DIGEST.slice(0, 16)}:${k.toString(16).padStart(16, '0')}`

/** 照后端的写法造一份带旁路事件的持仓比例版：page_raw、items 和 page 同步，只改想改的那一处 */
function holdingsWith(mut: (page: any, doc: any) => void = () => undefined): string {
  const doc = JSON.parse(exampleHoldings(P, '2026-11-26T03:31:40+08:00'))
  doc.data.view = { page: 'diagnosis_ratio', decision_date: P, digest: DIGEST }
  doc.data.items = doc.data.page.holdings.map((r: { ticker: string }, k: number) => ({ ticker: r.ticker, decision_item_id: ROW_ID(k) }))
  doc.data.recordable = true
  mut(doc.data.page, doc)
  const sortKeys = (x: any): any =>
    Array.isArray(x) ? x.map(sortKeys) : x && typeof x === 'object' ? Object.fromEntries(Object.keys(x).sort().map((k) => [k, sortKeys(x[k])])) : x
  doc.data.page_raw = JSON.stringify(sortKeys(doc.data.page))
  return JSON.stringify(doc)
}
const reason = (raw: string) => {
  const r = parseHoldings(raw)
  return r.ok ? '' : r.reason
}

describe('F-1：检查之前先去零宽字符、做 NFKC', () => {
  it('归一化：全角数字和字母变半角，零宽字符去掉', () => {
    expect(normalizeForCheck('８５３４９２元')).toBe('853492元')
    expect(normalizeForCheck('ＲＭＢ５０００')).toBe('RMB5000')
    expect(normalizeForCheck(`85${ZW}万`)).toBe('85万')
    for (const c of [0x200b, 0x200c, 0x200d, 0x2060, 0xfeff]) expect(normalizeForCheck(`1${String.fromCharCode(c)}000股`)).toBe('1000股')
  })

  it('全角数字、全角货币字母、零宽字符隔开的金额：整份拒收', () => {
    expect(reason(holdingsWith((p) => (p.holdings[0].name = '示例甲８５３４９２元')))).toContain('金额样式')
    expect(reason(holdingsWith((p) => (p.holdings[0].name = '示例甲１０００股')))).toContain('金额样式')
    expect(reason(holdingsWith((p) => (p.holdings[0].name = `示例甲85${ZW}万`)))).toContain('金额样式')
    expect(reason(holdingsWith((_p, d) => (d.data.notes = ['ＲＭＢ5000'])))).toContain('金额样式')
    expect(findViolation({ ['ｍａｒｋｅｔ_ｖａｌｕｅ']: 1 })).toContain('禁用键名')
  })

  it('正常的名称不误拦（含全角字母的名称、数字字、后端遮过的〔已隐去〕）', () => {
    expect(reason(holdingsWith())).toBe('')
    for (const n of ['万科Ａ', '三六零', '七一二', '〔已隐去〕股份', 'ＴＣＬ科技', '两面针']) expect([n, reason(holdingsWith((p) => (p.holdings[0].name = n)))]).toEqual([n, ''])
  })

  it('记录编号和摘要只许约定的格式；编号和行一一对应、前 16 位是摘要的前 16 位；没有事件就不该有编号', () => {
    expect(reason(holdingsWith((_p, d) => (d.data.items[0].decision_item_id = 'pv:市值853492元')))).toContain('记录编号')
    expect(reason(holdingsWith((_p, d) => (d.data.items[0].decision_item_id = `pv:${DIGEST.slice(0, 16)}:XYZ`)))).toContain('记录编号')
    expect(reason(holdingsWith((_p, d) => (d.data.view.digest = '本金853492元')))).toContain('摘要')
    expect(reason(holdingsWith((_p, d) => (d.data.view.digest = 'AB'.repeat(32))))).toContain('摘要')
    // 前 16 位和编号对得上、后面夹着别的字：只有格式检查拦得住
    expect(reason(holdingsWith((_p, d) => (d.data.view.digest = DIGEST.slice(0, 16) + '市值853492元'.padEnd(48, 'z'))))).toContain('64 位十六进制')
    expect(reason(holdingsWith((_p, d) => (d.data.view.digest = DIGEST.slice(0, 16) + 'g'.repeat(48))))).toContain('64 位十六进制')
    expect(reason(holdingsWith((_p, d) => (d.data.view.page = 'diagnosis')))).not.toBe('')
    expect(reason(holdingsWith((_p, d) => ([d.data.items[0], d.data.items[1]] = [d.data.items[1], d.data.items[0]])))).toContain('次序')
    expect(reason(holdingsWith((_p, d) => (d.data.items[0].decision_item_id = `pv:${'cd'.repeat(8)}:${'0'.repeat(16)}`)))).toContain('摘要对不上')
    expect(reason(holdingsWith((_p, d) => (d.data.view = null)))).toContain('没有旁路事件')
  })
})

describe('各种文字的十进制数字一律换成 ASCII 再查（主控 C7 补充）', () => {
  it('阿拉伯-印度、波斯、天城文、孟加拉、泰文数字：换成 0-9；写成金额的整份拒收', () => {
    expect(normalizeForCheck('٨٥٣٤٩٢元')).toBe('853492元')
    expect(normalizeForCheck('۱۰۰۰股')).toBe('1000股')
    expect(normalizeForCheck('८५३४९२元')).toBe('853492元')
    expect(normalizeForCheck('৫০০০元')).toBe('5000元')
    expect(normalizeForCheck('๑๒๓')).toBe('123')
    expect(normalizeForCheck('浦发银行 31 天')).toBe('浦发银行 31 天')
    expect(reason(holdingsWith((p) => (p.holdings[0].name = '示例甲٨٥٣٤٩٢元')))).toContain('金额样式')
    expect(reason(holdingsWith((_p, d) => (d.data.notes = ['۱۰۰۰股'])))).toContain('金额样式')
    // 显示和落地的仍是原文：这里只是检查用
    expect(parseHoldings(holdingsWith((p) => (p.holdings[0].name = '示例甲٣')))).toMatchObject({ ok: true })
  })
})

describe('F-4：大小写变体', () => {
  it('50W、3K、rmb、Rmb、AUM、Usd 都算金额样式', () => {
    for (const s of ['50W', '3K', '2M', 'rmb 5000', 'Rmb 100', 'AUM 30m', 'Usd 20', '10 Shares', '1E6'])
      expect([s, AMOUNT_RE.test(normalizeForCheck(s))]).toEqual([s, true])
    expect(reason(holdingsWith((p) => (p.holdings[0].name = '示例甲50W')))).toContain('金额样式')
    expect(reason(holdingsWith((_p, d) => (d.data.notes = ['Rmb 100'])))).toContain('金额样式')
  })
})

describe('F-3：极深的嵌套不让扫描出错，持仓出错不连带快照', () => {
  const deep = (n: number) => '['.repeat(n) + ']'.repeat(n)

  it('十万层：重复键扫描自己接住，按结构不对拒收；浅的照常', () => {
    expect(() => findDuplicateKey(deep(100000))).toThrow()
    expect(jsonShapeProblem(deep(100000))).toContain('结构不对')
    expect(jsonShapeProblem(deep(50))).toBeNull()
    expect(jsonShapeProblem('{"a":1,"a":2}')).toContain('重复的键')
  })

  it('持仓比例版和快照文件深嵌套：拒收、按失败显示，不抛异常', () => {
    const raw = holdingsWith().replace('"recordable":true', `"recordable":true,"x":${deep(100000)}`)
    expect(raw.length).toBeGreaterThan(200000)
    expect(() => parseHoldings(raw)).not.toThrow()
    expect(reason(raw)).toContain('结构不对')
    const d = parseDoc<unknown>(`{"status":"ok","reason":null,"as_of":null,"expected_as_of":null,"generated_at":"x","source":"x","labels":[],"notes":[],"data":${deep(100000)}}`, anyValue)!
    expect(d.env.status).toBe('failed')
    expect(d.env.reason).toContain('结构不对')
  })

  describe('会话', () => {
    let now: Date
    let gw: FakeGateway
    let plat: ReturnType<typeof memoryPlatform>
    const clock = () => now
    beforeEach(async () => {
      now = new Date(NOW_OK)
      gw = await fakeGateway(EXAMPLE.OK, clock)
      plat = memoryPlatform(gw.transport, () => now.getTime())
    })
    async function paired() {
      const s = new Session(plat, { base: '', clock })
      await s.boot()
      expect((await s.pairWith(gw.code, '测试机')).ok).toBe(true)
      return s
    }

    it('网关给了一份十万层嵌套的持仓比例版（哈希对得上）：持仓不落地，快照照常算成功', async () => {
      gw.holdings.raw = `{"status":"ok","data":${deep(100000)}}`
      const s = await paired()
      await s.syncNow()
      expect(s.state.sync.online).toBe(true)
      expect(s.state.notice).toBeNull()
      expect(s.state.bundle.latestRaw).not.toBeNull()
      expect(plat.store.names()).toContain('snapshot')
      expect(plat.store.names()).not.toContain('holdings')
      expect(s.state.holdingsNote).toContain('结构不对')
    })

    it('取持仓时抛出意料之外的错：快照照常算成功，持仓写明出错', { timeout: APP_TIMEOUT }, async () => {
      const s = await paired()
      s.syncHoldings = async () => {
        throw new RangeError('意料之外')
      }
      await s.syncNow()
      expect(s.state.sync.online).toBe(true)
      expect(s.state.notice).toBeNull()
      expect(plat.store.names()).toContain('snapshot')
      expect(s.state.holdingsNote).toContain('快照不受影响')
    })
  })
})
