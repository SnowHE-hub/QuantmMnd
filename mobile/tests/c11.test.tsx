import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../src/App'
import { runSelfCheck, runSelfCheckAll, selfCheckText, type SelfCheckResult } from '../src/app/selfCheck'
import { stockLabel } from '../src/components/stock'
import type { StockDoc } from '../src/contract/types'
import { counterFor, counterItems } from '../src/data/counter'
import { MERGED_COUNTER, pendingCount } from '../src/data/today'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { makeBundle, patchFile } from '../src/fixtures/build'
import { exCode } from '../src/fixtures/codes'
import { classifyHost, hostOf } from '../src/net/gwHost'
import { noReminders } from '../src/native/reminders'
import { Settings } from '../src/pages/Settings'
import { Today } from '../src/pages/Today'
import { StockDetail } from '../src/pages/StockDetail'
import { clockOf } from './helpers'
import { TransportError } from '../src/platform/types'
import { NOW_OK, ONLINE, P, ZONE, modelOf, openCard } from './helpers'

// C11：反方理由和证据入口、提醒只在有待办时发、两个网关地址（局域网和 Tailscale）和连通自检、
// 今日卡片和持仓行进入个股详情、股票写成"名称（代码.后缀）"（主控裁决 D7、D9）。

const root = join(__dirname, '..')
const stockData = (b: Bundle, t: string) => (JSON.parse(b.files[`${P}/research/stock_${t.toLowerCase().replace('.', '_')}.json`]) as { data: StockDoc }).data
const tab = (name: string) => fireEvent.click(Array.from(screen.getByRole('navigation').querySelectorAll('button')).find((b) => b.textContent === name)!)

beforeEach(() => cleanup())

function StockDetailOf({ b, t }: { b: Bundle; t: string }) {
  return <StockDetail bundle={b} clock={clockOf(b, NOW_OK)} sync={ONLINE} localZone={ZONE} ticker={t} onBack={() => undefined} />
}

function showToday(b: Bundle, onOpenStock = vi.fn()) {
  render(<Today model={modelOf(b, NOW_OK)} sync={ONLINE} now={new Date(NOW_OK)} localZone={ZONE} records={{}} secure="ok" onCommit={() => undefined} onOpenStock={onOpenStock} />)
  return onOpenStock
}

// ============================================================================ 1. 反方和证据
describe('C11 反方理由：从个股详情的"什么能证明这是错的"推出条数', () => {
  it('逐项数：系统层每句、否决命中、无法核查、覆盖率不足、风险标记、大脑标记；价位层不数', () => {
    const d = stockData(EXAMPLE.OK, exCode(50))
    const { items, missing } = counterItems(d)
    const s = d.wrong_if.stock
    const want = d.wrong_if.system.length + s.veto!.hits.length + s.veto!.unknown.length + s.thin_pillars.length + s.risk_flags.length + s.brain.length
    expect(items).toHaveLength(want)
    expect(want).toBeGreaterThan(2)
    expect(items).toContain('无法核查：大股东减持')
    expect(items).toContain('覆盖率不足的维度：消息事件')
    expect(missing).toEqual([])
  })

  it('否决规则给不出时写进"没有给出"，不当成 0 条；系统层空着也写明', () => {
    const t = exCode(50)
    const b = patchFile(EXAMPLE.OK, `${P}/research/stock_${t.toLowerCase().replace('.', '_')}.json`, (d) => {
      const w = (d.data as StockDoc).wrong_if
      w.stock.veto = null
      w.system = []
    })
    const c = counterFor(b, t)
    expect(c.kind).toBe('known')
    if (c.kind === 'known') expect(c.missing).toEqual(['系统层', '否决规则'])
  })

  it('没有个股详情文件：不给数，写"未提供"；合并卡的系统层汇总后端还没导出，也是"未提供"', () => {
    expect(counterFor(EXAMPLE.OK, '605999.SH')).toMatchObject({ kind: 'none' })
    expect(MERGED_COUNTER.kind).toBe('none')
  })

  it('今日卡片：每张卡都有"反方"入口；有详情的写条数，和推出来的一致；合并卡写"反方 未提供"', () => {
    showToday(EXAMPLE.OK)
    const cards = screen.getAllByTestId('today-card')
    expect(cards).toHaveLength(3)
    for (const c of cards) expect(within(c).getByTestId('counter-link')).toBeTruthy()
    const m = modelOf(EXAMPLE.OK, NOW_OK)
    cards.forEach((el, i) => {
      const want = m.cards[i].counter
      const link = within(el).getByTestId('counter-link')
      expect(link.dataset.counter).toBe(want.kind === 'known' ? String(want.n) : 'none')
      expect(link.textContent).toBe(want.kind === 'known' ? `反方 ${want.n} ›` : '反方 未提供 ›')
    })
    expect(within(cards[0]).getByTestId('counter-link').textContent).toBe('反方 未提供 ›')
    const brain = m.cards[1].counter
    expect(brain.kind).toBe('known')
    if (brain.kind === 'known') expect(brain.n).toBe(counterItems(stockData(EXAMPLE.OK, exCode(41))).items.length)
  })

  it('有个股详情：点"证据"进"为什么在名单上"，点"反方"进"什么能证明这是错的"，点名称进详情', () => {
    const open = showToday(EXAMPLE.OK)
    const card = screen.getAllByTestId('today-card')[1]
    fireEvent.click(within(card).getByTestId('evidence-link'))
    fireEvent.click(within(card).getByTestId('counter-link'))
    fireEvent.click(within(card).getByTestId('card-open'))
    expect(open.mock.calls).toEqual([
      [exCode(41), 'why', false],
      [exCode(41), 'wrong', false],
      [exCode(41), 'why', false],
    ])
  })

  it('合并卡：点"反方"就地写明系统层汇总未提供；"逐只查看"列出每一只，每一只都能进个股详情', () => {
    const open = showToday(EXAMPLE.OK)
    const card = screen.getAllByTestId('today-card')[0]
    fireEvent.click(within(card).getByTestId('counter-link'))
    expect(within(card).getByTestId('counter-panel').textContent).toContain('后端还没有导出，未提供')
    fireEvent.click(within(card).getByTestId('members-link'))
    const members = within(card).getAllByTestId('member-open')
    expect(members).toHaveLength(30)
    fireEvent.click(members[3])
    expect(open).toHaveBeenLastCalledWith(exCode(4), 'wrong')
    // C11.1（审美 3）：不再每行写"无详情文件"，列表头一句汇总
    expect(members[3].dataset.detail).toBe('0')
    expect(members[3].textContent).not.toContain('无详情文件')
    expect(within(card).getByTestId('members-summary').textContent).toContain('30 只里 0 只有详情文件')
  })

  it('没有个股详情的卡（个人持仓卡）：点"反方""证据"就地展开，写明未提供，不跳走', () => {
    const open = showToday(EXAMPLE.PERSONAL)
    const card = screen.getAllByTestId('today-card').find((c) => c.textContent!.includes('示例甲'))!
    fireEvent.click(within(card).getByTestId('counter-link'))
    expect(within(card).getByTestId('counter-panel').textContent).toContain('反方理由未提供')
    fireEvent.click(within(card).getByTestId('evidence-link'))
    expect(within(card).getByTestId('evidence-panel').textContent).toContain('证据明细未提供')
    expect(open).not.toHaveBeenCalledWith(expect.anything(), 'wrong')
  })

  it('在应用里：从今日卡片的"反方"进个股详情，落在"什么能证明这是错的"；返回回到今日', () => {
    render(<App />)
    fireEvent.click(within(screen.getAllByTestId('today-card')[1]).getByTestId('counter-link'))
    const d = screen.getByTestId('stock-detail')
    expect(d.dataset.focus).toBe('wrong')
    expect(d.dataset.view).toBe('ok')
    expect(within(d).getByTestId('sec-wrong')).toBeTruthy()
    fireEvent.click(screen.getByTestId('stock-back'))
    expect(screen.getAllByTestId('today-card')).toHaveLength(3)
  })
})

// ============================================================================ 4. 持仓行进个股详情
describe('C11 持仓行进入个股详情', () => {
  it('点持仓行的名称进入那只票的个股详情（没有详情文件就写明缺失）', async () => {
    render(<App />)
    tab('账本')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    const rows = await screen.findAllByTestId('holding-row')
    fireEvent.click(within(rows[0]).getByTestId('holding-open'))
    const d = screen.getByTestId('stock-detail')
    expect(within(d).getByRole('heading').textContent).toContain('605168.SH')
    expect(d.dataset.view).toBe('missing')
  })
})

// ============================================================================ 2. 提醒只在有待办时发
describe('C11 待决定条数（提醒用）', () => {
  it('正常的一天：3 条；在手机上记下的不算；整页陈旧或失败时不知道（null）', () => {
    const m = modelOf(EXAMPLE.OK, NOW_OK)
    expect(pendingCount(m)).toBe(3)
    expect(pendingCount(m, (id) => id === m.cards[1].item_id)).toBe(2)
    expect(pendingCount(modelOf(EXAMPLE.STALE, '2026-11-24T05:30:00+08:00'))).toBeNull()
    expect(pendingCount(modelOf(EXAMPLE.FAILED, '2026-11-24T05:30:00+08:00'))).toBeNull()
  })

  it('快照里已经记过的卡不算（合并卡已记"照做"，只剩两条大脑标记）', () => {
    const m = modelOf(makeBundle({ D: P, gen: '2026-11-26T03:31:40+08:00', updatedAt: '2026-11-26T02:12:00+08:00', paperStatus: '照做' }), NOW_OK)
    expect(m.cards.find((c) => c.merged)!.my_status).toBe('照做')
    expect(m.cards.find((c) => c.merged)!.recordable.can).toBe(true)
    expect(pendingCount(m)).toBe(2)
  })

  it('过了截止、不能在手机上记的（个人持仓卡）、已经记过的，都不算', () => {
    // 截止是下一交易日北京 15:00；15:10 还是这份内容，但三张卡都已过截止
    const late = modelOf(EXAMPLE.OK, '2026-11-26T15:10:00+08:00')
    expect(late.cards.every((c) => !c.recordable.can)).toBe(true)
    expect(pendingCount(late)).toBe(0)
    const p = modelOf(EXAMPLE.PERSONAL, NOW_OK)
    expect(p.cards.filter((c) => c.section === 'personal_diagnosis').length).toBeGreaterThan(0)
    expect(pendingCount(p)).toBe(p.cards.filter((c) => c.section !== 'personal_diagnosis').length)
  })
})

// ============================================================================ 3. 两个网关地址、连通自检
describe('C11 网关地址：局域网和 Tailscale', () => {
  it('接受 100.64.0.0/10 的地址和 *.ts.net 名字；局域网地址照收；公网地址、写法不对的不收', () => {
    expect(classifyHost('100.101.102.103')).toEqual({ ok: true, kind: 'tailscale-ip' })
    expect(classifyHost('100.64.0.1')).toEqual({ ok: true, kind: 'tailscale-ip' })
    expect(classifyHost('100.127.255.254')).toEqual({ ok: true, kind: 'tailscale-ip' })
    expect(classifyHost('qm-home.tail1234.ts.net')).toEqual({ ok: true, kind: 'tailscale-name' })
    expect(classifyHost('192.168.1.20')).toEqual({ ok: true, kind: 'lan-ip' })
    expect(classifyHost('10.0.2.2')).toEqual({ ok: true, kind: 'lan-ip' })
    expect(classifyHost('172.20.0.5')).toEqual({ ok: true, kind: 'lan-ip' })
    // C11.1（主控对 S-1 的裁定）：名字只收 *.ts.net、*.local、没有点的局域网主机名
    expect(classifyHost('qm-home.local')).toEqual({ ok: true, kind: 'lan-name' })
    expect(classifyHost('qm-home')).toEqual({ ok: true, kind: 'lan-name' })
    for (const bad of ['gw.home.lan', 'gw.example.com', '203.0.113.5.nip.io', '100.100.1.1.nip.io', 'ts.net', 'evil.com.local.example']) {
      expect([bad, classifyHost(bad).ok]).toEqual([bad, false])
    }
    for (const bad of ['100.63.0.1', '100.128.0.1', '8.8.8.8', '172.32.0.1', '192.168.1.256', '192.168.01.2', 'a_b.lan', '-a.lan', 'ts.net.', '', '10.0.2', '::1']) {
      expect([bad, classifyHost(bad).ok]).toEqual([bad, false])
    }
  })

  it('build.gradle 的 qmGwHostKind 和 classifyHost 用的是同一组范围；第二个地址只收 Tailscale；网络安全配置把两个主机都列上', () => {
    const g = readFileSync(join(root, 'android', 'app', 'build.gradle'), 'utf8')
    const ts = readFileSync(join(root, 'src', 'net', 'gwHost.ts'), 'utf8')
    for (const [groovy, tsx] of [
      ['o[0] == 100 && o[1] >= 64 && o[1] <= 127', 'o[0] === 100 && o[1] >= 64 && o[1] <= 127'],
      ["o[0] == 10 || (o[0] == 172 && o[1] >= 16 && o[1] <= 31) || (o[0] == 192 && o[1] == 168)", 'o[0] === 10 || (o[0] === 172 && o[1] >= 16 && o[1] <= 31) || (o[0] === 192 && o[1] === 168)'],
      ['[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?', '[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?'],
      ["h.endsWith('.ts.net') && labels.size() >= 3", "h.endsWith('.ts.net') && labels.length >= 3"],
      ["(h.endsWith('.local') && labels.size() >= 2) || labels.size() == 1", "(h.endsWith('.local') && labels.length >= 2) || labels.length === 1"],
    ]) {
      expect([groovy, g.includes(groovy)]).toEqual([groovy, true])
      expect([tsx, ts.includes(tsx)]).toEqual([tsx, true])
    }
    expect(g).toContain("def hostKind = qmGwHostKind(gwHost)")
    expect(g).toMatch(/if \(hostKind == null \|\| /)
    expect(g).toContain("!(hostTsKind in ['tailscale-ip', 'tailscale-name'])")
    expect(g).toContain('<domain includeSubdomains=\\"false\\">${gwHostTs}</domain>')
    expect(g).toContain("buildConfigField 'String', 'GW_BASE_TS'")
  })

  it('原生传输层：插件只把请求交给 QmNetSend（规则在 QmNetRoute）；行为由 JVM 测试 QmNetSendTest 对着本机的小服务器核对', () => {
    const dir = join(root, 'android', 'app', 'src', 'main', 'java', 'app', 'qmm', 'client')
    const plugin = readFileSync(join(dir, 'QmNetPlugin.java'), 'utf8')
    expect(plugin).toContain('QmNetRoute.bases(BuildConfig.GW_BASE, BuildConfig.GW_BASE_TS)')
    expect(plugin).toContain('QmNetSend.send(OPENER, STATE, bases, lan, System.currentTimeMillis(), method, path, hs, body)')
    expect(plugin).toContain('QmNetSend.probe(OPENER, base)')
    // 插件自己不再开连接、不再决定换不换地址
    expect(plugin).not.toMatch(/conn\.connect\(|setRequestMethod|QmNetRoute\.moveOn|catch \(javax\.net\.ssl/)
    const send = readFileSync(join(dir, 'QmNetSend.java'), 'utf8')
    // 证书不被信任：只在握手阶段算 tls，tls 立刻返回，不试下一个地址
    expect(send).toContain('if (QmNetRoute.TLS.equals(f.stage)) return Result.fail("tls");')
    expect(send).toContain('throw new Failure(QmNetRoute.CONNECT.equals(stage) ? QmNetRoute.TLS : QmNetRoute.AFTER, e);')
    // 不自定义信任管理器、主机名校验、套接字工厂
    for (const f of ['QmNetSend.java', 'QmNetRoute.java', 'QmNetPlugin.java']) {
      expect([f, /TrustManager|HostnameVerifier|SSLSocketFactory|setDefaultSSLSocketFactory|ALLOW_ALL/.test(readFileSync(join(dir, f), 'utf8'))]).toEqual([f, false])
    }
    // JVM 行为测试在仓库里（不在 vitest 里跑）：至少要有这几条
    const t = readFileSync(join(root, 'android', 'app', 'src', 'test', 'java', 'app', 'qmm', 'client', 'QmNetSendTest.java'), 'utf8')
    for (const name of ['postBodyArrivesWhole', 'getAndPostReallyWork', 'certificateErrorNeverMovesOn', 'probeTriesOnlyTheGivenAddress', 'probeIsABareGet', 'awaySyncProbesLanOnce', 'notOnWifiSkipsLan', 'brokenPooledConnectionGetMovesOnPostDoesNot']) {
      expect([name, t.includes(`public void ${name}()`)]).toEqual([name, true])
    }
  })
})

describe('C11 连通自检', () => {
  const ok = async () => ({ status: 401, headers: {}, body: new Uint8Array() })
  const fail = (kind: 'tls' | 'network' | 'unconfigured') => async () => {
    throw new TransportError(kind)
  }
  const vpn = (v: boolean | null) => async () => v

  it('分得清：连得上、证书不对、VPN 没开、网关不在线、没有地址', async () => {
    expect((await runSelfCheck({ base: 'https://100.101.102.103:8443', send: ok, vpnActive: vpn(true) })).kind).toBe('ok')
    expect((await runSelfCheck({ base: 'https://100.101.102.103:8443', send: fail('tls'), vpnActive: vpn(true) })).kind).toBe('tls')
    expect((await runSelfCheck({ base: 'https://100.101.102.103:8443', send: fail('network'), vpnActive: vpn(false) })).kind).toBe('vpn_off')
    expect((await runSelfCheck({ base: 'https://qm.tail1.ts.net', send: fail('network'), vpnActive: vpn(false) })).kind).toBe('vpn_off')
    expect((await runSelfCheck({ base: 'https://100.101.102.103:8443', send: fail('network'), vpnActive: vpn(true) })).kind).toBe('gateway_down')
    // 局域网地址连不上：不管 VPN 开没开，都是网关不在线（不怪 VPN）
    expect((await runSelfCheck({ base: 'https://192.168.1.20:8443', send: fail('network'), vpnActive: vpn(false) })).kind).toBe('gateway_down')
    // 证书不对优先于 VPN：连上了就不是 VPN 的事
    expect((await runSelfCheck({ base: 'https://100.101.102.103:8443', send: fail('tls'), vpnActive: vpn(false) })).kind).toBe('tls')
    expect((await runSelfCheck({ base: null, send: ok, vpnActive: vpn(true) })).kind).toBe('unconfigured')
    const down = await runSelfCheck({ base: 'https://100.101.102.103:8443', send: fail('network'), vpnActive: vpn(null) })
    expect(down.kind).toBe('gateway_down')
    expect(selfCheckText(down).text).toContain('也可能是 Tailscale 没开')
  })

  it('两个地址各查一遍，先局域网再 Tailscale，各报各的', async () => {
    const seen: number[] = []
    const r = await runSelfCheckAll({
      bases: ['https://192.168.1.20:8443', 'https://100.101.102.103:8443'],
      probe: async (i) => {
        seen.push(i)
        if (i === 0) throw new TransportError('network')
        return { status: 404, headers: {}, body: new Uint8Array() }
      },
      vpnActive: vpn(true),
    })
    expect(seen).toEqual([0, 1])
    expect(r.map((x) => [x.label, x.kind])).toEqual([
      ['局域网', 'gateway_down'],
      ['Tailscale', 'ok'],
    ])
    expect(hostOf('https://100.101.102.103:8443')).toBe('100.101.102.103')
  })

  const settingsProps = { reminders: noReminders, dates: () => [], usage: { log: {}, ok: true } as never, now: new Date(NOW_OK), deviceId: null, queued: 0, build: { commit: 'x', builtAt: 'y' }, gatewayBase: null }

  it('设置页：示例模式写明没有可自检的连接；联网模式点"开始自检"，每个地址一条结果，标题写出是哪种情况', async () => {
    render(<Settings {...settingsProps} live={false} />)
    expect(screen.getByTestId('selfcheck-none').textContent).toContain('没有网关地址')
    // 没有原生提醒的环境里也把规则写出来
    expect(screen.getByTestId('reminders-explain').textContent).toContain('提醒只在今天有待决定的项时才发')
    cleanup()
    const results: SelfCheckResult[] = [
      { kind: 'gateway_down', label: '局域网', base: 'https://192.168.1.20:8443', tailscale: false, vpn: false },
      { kind: 'vpn_off', label: 'Tailscale', base: 'https://100.101.102.103:8443', tailscale: true, vpn: false },
    ]
    render(<Settings {...settingsProps} live gatewayBases={['https://192.168.1.20:8443', 'https://100.101.102.103:8443']} selfCheck={async () => results} />)
    fireEvent.click(screen.getByTestId('selfcheck-run'))
    const out = await screen.findAllByTestId('selfcheck-result')
    expect(out.map((x) => x.querySelector('[data-kind]')!.getAttribute('data-kind'))).toEqual(['gateway_down', 'vpn_off'])
    expect(out[0].textContent).toContain('局域网：网关不在线')
    expect(out[1].textContent).toContain('Tailscale：VPN 没开')
    expect(screen.getByTestId('build-info').textContent).toContain('网关地址（先试）https://192.168.1.20:8443')
    expect(screen.getByTestId('build-info').textContent).toContain('网关地址（再试）https://100.101.102.103:8443')
  })
})

// ============================================================================ D9：名称（代码.后缀）
describe('C11 股票写法（主控裁决 D9）', () => {
  it('纯文字是"名称（代码.后缀）"；卡片标题也是', () => {
    expect(stockLabel('贵州茅台', '600519.SH')).toBe('贵州茅台（600519.SH）')
    for (const c of modelOf(EXAMPLE.OK, NOW_OK).cards.filter((x) => x.show.kind === 'stock')) expect(c.title).toMatch(/^示例\S*（\d{6}\.(SH|SZ|BJ)） · /)
  })

  it('应用里显示股票的地方：名称后面紧跟全角括号里的带后缀代码', async () => {
    render(<App />)
    const card = screen.getAllByTestId('today-card')[1]
    openCard(card)
    expect(within(card).getByTestId('stock-name').textContent).toMatch(/^示例41（\d{6}\.SZ）示例$/)
    fireEvent.click(screen.getByTestId('sub-candidates'))
    for (const s of screen.getAllByTestId('stock-name')) expect(s.textContent).toMatch(/^示例\d+（\d{6}\.(SH|SZ)）示例$/)
  })
})

// ============================================================================ Judge C10.1 第 11 节的 1 到 5
const css = readFileSync(join(root, 'src', 'styles', 'index.css'), 'utf8')
const tokens = (block: string) => Object.fromEntries([...block.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-f]{6})\b/gi)].map((m) => [m[1], m[2].toLowerCase()]))
const LIGHT = tokens(css.slice(css.indexOf(':root {'), css.indexOf('DARK-BEGIN')))
const DARK = tokens(css.slice(css.indexOf('DARK-BEGIN'), css.indexOf('DARK-END')))
const lum = (h: string) => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
const contrast = (a: string, b: string) => (Math.max(lum(a), lum(b)) + 0.05) / (Math.min(lum(a), lum(b)) + 0.05)

describe('C11 陈旧卡和记录入口（Judge C10.1 第 11 节）', () => {
  const staleCards = () => {
    showToday(EXAMPLE.OK, vi.fn())
    cleanup()
    render(<Today model={modelOf(EXAMPLE.STALE, '2026-11-24T05:30:00+08:00')} sync={ONLINE} now={new Date('2026-11-24T05:30:00+08:00')} localZone={ZONE} records={{}} secure="ok" onCommit={() => undefined} />)
    return screen.getAllByTestId('today-card')
  }

  it('1. 陈旧卡不再整体变淡：卡片和里面任何元素都没有透明度；改用琥珀色左边线加"陈旧"标签', () => {
    const cards = staleCards()
    expect(cards.length).toBeGreaterThan(0)
    for (const c of cards) {
      expect(c.dataset.stale).toBe('1')
      expect(c.className).toContain('border-l-4')
      expect(c.className).toContain('border-amber-mark')
      expect(within(c).getByTestId('stale-tag').textContent).toContain('陈旧')
      for (const el of [c, ...Array.from(c.querySelectorAll('*'))]) {
        const cls = (el.getAttribute('class') ?? '').split(/\s+/)
        expect([el.tagName, cls.filter((x) => /^opacity-/.test(x))]).toEqual([el.tagName, []])
      }
    }
  })

  it('1. 陈旧卡上各类文字的颜色，对卡片底、卡片里的浅底、琥珀标签底的对比度都不小于 4.5:1（深浅两套）', () => {
    const cards = staleCards()
    const used = new Set<string>()
    for (const c of cards) {
      for (const el of [c, ...Array.from(c.querySelectorAll('*'))]) {
        for (const x of (el.getAttribute('class') ?? '').split(/\s+/)) {
          const m = /^text-(ink|sub|faint|accent|amber)$/.exec(x)
          if (m) used.add(m[1])
        }
      }
    }
    expect([...used].sort()).toEqual(expect.arrayContaining(['amber', 'faint', 'ink', 'sub']))
    for (const [name, t] of [['浅色', LIGHT], ['深色', DARK]] as const) {
      for (const fg of used) {
        const backs = fg === 'amber' ? ['surface', 'amber-soft'] : ['surface', 'muted']
        for (const bg of backs) expect([name, fg, bg, contrast(t[fg], t[bg]) >= 4.5]).toEqual([name, fg, bg, true])
      }
    }
  })

  it('3. "记录"入口是次级按钮：不是整宽、不是强调色底，高度仍不小于 44px；"收起"宽也不小于 44px', () => {
    showToday(EXAMPLE.OK)
    const card = screen.getAllByTestId('today-card')[1]
    const r = within(card).getByTestId('card-record')
    expect(r.className).toContain('min-h-11')
    expect(r.className).toContain('border')
    expect(r.className).not.toMatch(/(^|\s)(w-full|bg-accent|bg-accent-soft)(\s|$)/)
    fireEvent.click(r)
    const x = within(card).getByTestId('card-collapse')
    expect(x.className).toContain('min-h-11')
    expect(x.className).toContain('min-w-11')
  })

  it('4. 整页没有负贡献：子项贡献是从零开始的单向条（刻度不变）；有负贡献时才是零在中间的正负条', () => {
    const t = exCode(50)
    render(<StockDetailOf b={EXAMPLE.OK} t={t} />)
    for (const x of screen.getAllByTestId('driver-bar')) {
      const bar = x.querySelector('[data-bar]')!
      expect(bar.getAttribute('x')).toBe('0')
      expect(Number(x.getAttribute('data-max'))).toBe(12.5)
      expect(parseFloat(bar.getAttribute('width')!)).toBeCloseTo((Number(x.getAttribute('data-value')) / 12.5) * 100, 6)
    }
    expect(screen.getByTestId('driver-note').textContent).toContain('都从零开始')
    cleanup()
    const b = patchFile(EXAMPLE.OK, `${P}/research/stock_${t.toLowerCase().replace('.', '_')}.json`, (d) => {
      ;(d.data as StockDoc).pillars!.dims.price.drivers[1].contribution = -3
    })
    render(<StockDetailOf b={b} t={t} />)
    const neg = screen.getAllByTestId('driver-bar').find((x) => Number(x.getAttribute('data-value')) === -3)!
    const bar = neg.querySelector('[data-bar]')!
    expect(parseFloat(bar.getAttribute('x')!) + parseFloat(bar.getAttribute('width')!)).toBeCloseTo(50, 6)
    expect(screen.getByTestId('driver-note').textContent).toContain('零在中间')
  })
})
