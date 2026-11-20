import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 批次 3 · 3.3 我 · 设置：标准列表和二级页（规格 4.10；预登记 docs/design_r2_batch3_prereg.md 第 15 节、15.1）

const secure = vi.hoisted(() => ({ state: 'ok' as SecureState }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean): SecureState => (sensitive ? secure.state : 'ok'),
}))

import App from '../src/App'
import { backDepth, handleBack, resetBackStack } from '../src/app/backstack'
import { setHapticImpl, type HapticKind } from '../src/app/haptics'
import { memoryReminders, type Reminders } from '../src/native/reminders'
import type { SelfCheckResult } from '../src/app/selfCheck'
import { Settings } from '../src/pages/Settings'
import { findForbidden } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const NOW = new Date('2026-11-25T06:13:00+08:00')
const BUILD = { commit: 'abc1234', builtAt: '2026-11-14T00:00:00Z' }
const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 5))))

let hits: HapticKind[] = []
beforeEach(() => {
  resetBackStack()
  hits = []
  setHapticImpl((k) => void hits.push(k))
})
afterEach(() => {
  cleanup()
  setHapticImpl(null)
  resetBackStack()
})

type Props = Parameters<typeof Settings>[0]
const base = (over: Partial<Props> = {}): Props => ({
  reminders: memoryReminders(undefined, true),
  dates: () => ['2026-11-26'],
  usage: {},
  now: NOW,
  live: false,
  deviceId: null,
  queued: 0,
  build: BUILD,
  gatewayBase: null,
  ...over,
})
const liveProps = (over: Partial<Props> = {}): Partial<Props> => ({
  live: true,
  deviceId: 'd000000000001',
  gatewayBase: 'https://gw.example:8443',
  gatewayBases: ['https://192.168.1.5:8443', 'https://box.tail.example:8443'],
  lastSync: '11-25 06:10',
  queued: 2,
  onForget: async () => undefined,
  keyHardware: async () => true,
  selfCheck: async () => [],
  ...over,
})
const show = (over: Partial<Props> = {}) => render(<Settings {...base(over)} />)

/** 一组里各行的左边标题，按页面上的顺序 */
function rowTitles(group: HTMLElement): string[] {
  return Array.from(group.querySelectorAll(':scope > *')).map((row) => {
    const head = row.querySelector('span')
    // 行的第一段文字是标题；第二行说明在里面另一层 span 里，去掉
    const t = head ? Array.from(head.childNodes).filter((n) => n.nodeType === Node.TEXT_NODE).map((n) => n.textContent).join('') : ''
    return (t || row.textContent || '').trim()
  })
}

const SUBS = [
  ['how', '提醒是怎么工作的'],
  ['connection', '连接'],
  ['usage', '使用情况'],
  ['about', '关于与隐私'],
  ['version', '版本'],
] as const

describe('首页三组：行名和顺序', () => {
  it('联网模式：提醒、这台手机、关于三组，组内行的顺序照预登记 15.1', async () => {
    show(liveProps())
    await settle()
    const remind = screen.getByTestId('reminders')
    const device = screen.getByTestId('settings-device')
    const about = screen.getByTestId('settings-about')
    // 三组在页面上的先后
    expect(remind.compareDocumentPosition(device) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(device.compareDocumentPosition(about) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    const text = screen.getByTestId('settings').textContent!
    expect(text.indexOf('提醒')).toBeLessThan(text.indexOf('这台手机'))
    expect(text.lastIndexOf('这台手机')).toBeLessThan(text.lastIndexOf('关于'))

    const order = (box: HTMLElement, names: string[]) => {
      const t = box.textContent!
      const at = names.map((n) => t.indexOf(n))
      expect(at.every((i) => i >= 0)).toBe(true)
      expect([...at].sort((a, b) => a - b)).toEqual(at)
    }
    order(remind, ['待决定提醒', '提醒时间', '没收到数据时提醒我', '提醒是怎么工作的'])
    order(device, ['连接', '上次同步', '待提交的记录', '使用情况', '重新配对', '清空这台手机'])
    order(about, ['关于与隐私', '版本'])
    expect(within(device).getByTestId('settings-last-sync').textContent).toContain('11-25 06:10')
    expect(within(device).getByTestId('settings-queued').textContent).toContain('2 条')
    expect(within(about).getByTestId('settings-row-version').textContent).toContain('0.1.0')
    // 原来的“保存”按钮没有了
    expect(screen.queryByTestId('reminders-save')).toBeNull()
    expect(screen.queryByText('保存')).toBeNull()
  })

  it('示例模式：没有上次同步、没有重新配对和清空，写一行“示例模式没有配对设备”', async () => {
    show()
    await settle()
    const device = screen.getByTestId('settings-device')
    expect(within(device).queryByTestId('settings-last-sync')).toBeNull()
    expect(within(device).queryByTestId('repair')).toBeNull()
    expect(within(device).queryByTestId('wipe')).toBeNull()
    expect(within(device).getByTestId('device-none').textContent).toBe('示例模式没有配对设备')
    expect(rowTitles(device).length).toBe(4)
  })

  it('开关是 role="switch"，首页每个二级页入口是 settings-row-<名字>', async () => {
    show(liveProps())
    await settle()
    expect(screen.getByTestId('reminders-enabled').getAttribute('role')).toBe('switch')
    for (const [name] of SUBS) expect(screen.getByTestId(`settings-row-${name}`).tagName).toBe('BUTTON')
  })
})

describe('二级页：能进能退（返回按钮和返回键）', () => {
  for (const [name, title] of SUBS) {
    it(`${title}：返回按钮退回首页`, async () => {
      show(liveProps())
      await settle()
      expect(backDepth()).toBe(0)
      fireEvent.click(screen.getByTestId(`settings-row-${name}`))
      await settle()
      expect(screen.getByTestId(`settings-sub-${name}`)).toBeTruthy()
      expect(screen.getByTestId('settings-sub-title').textContent).toBe(title)
      // 二级页里不再出现首页那几块
      expect(screen.queryByTestId('settings-device')).toBeNull()
      expect(screen.queryByTestId('settings-about')).toBeNull()
      expect(screen.queryByTestId('reminders')).toBeNull()
      expect(backDepth()).toBe(1)
      const back = screen.getByTestId('settings-back')
      expect(back.textContent).toBe('设置')
      expect(back.getAttribute('aria-label')).toBe('返回设置')
      expect(back.className).toContain('min-h-11')
      expect(back.className).toContain('min-w-11')
      fireEvent.click(back)
      await settle()
      expect(screen.queryByTestId(`settings-sub-${name}`)).toBeNull()
      expect(screen.getByTestId('settings-device')).toBeTruthy()
      expect(backDepth()).toBe(0)
    })

    it(`${title}：系统返回键退回首页，再按一次交给系统`, async () => {
      show(liveProps())
      await settle()
      fireEvent.click(screen.getByTestId(`settings-row-${name}`))
      await settle()
      let used = false
      await act(async () => {
        used = handleBack()
      })
      await settle()
      expect(used).toBe(true)
      expect(screen.queryByTestId(`settings-sub-${name}`)).toBeNull()
      expect(screen.getByTestId('settings-about')).toBeTruthy()
      expect(backDepth()).toBe(0)
      await act(async () => {
        used = handleBack()
      })
      expect(used).toBe(false)
    })
  }
})

describe('改了就保存，保存成功给一次轻触感', () => {
  it('拨开关：交给原生薄层一次，轻触感一次，不出提示', async () => {
    const r = memoryReminders(undefined, true)
    show({ reminders: r })
    await settle()
    fireEvent.click(screen.getByTestId('reminders-enabled'))
    await settle()
    expect(r.calls.filter((c) => c.op === 'configure')).toHaveLength(1)
    expect(hits).toEqual(['light'])
    expect(screen.queryByTestId('reminders-msg')).toBeNull()
  })

  it('改提醒时间：存一次，轻触感一次', async () => {
    const r = memoryReminders(undefined, true)
    show({ reminders: r })
    await settle()
    fireEvent.change(screen.getByTestId('reminder-time'), { target: { value: '07:45' } })
    await settle()
    expect(r.calls.filter((c) => c.op === 'configure').pop()!.arg).toMatchObject({ reminder: '07:45' })
    expect(hits).toEqual(['light'])
  })

  it('时间不合规：不存、不给触感，在下面写原因；改回合规的再存', async () => {
    const r = memoryReminders(undefined, true)
    show({ reminders: r })
    await settle()
    fireEvent.change(screen.getByTestId('deadman-time'), { target: { value: '07:00' } })
    await settle()
    expect(r.calls.filter((c) => c.op === 'configure')).toHaveLength(0)
    expect(hits).toEqual([])
    expect(screen.getByTestId('reminders-msg').textContent!.length).toBeGreaterThan(0)
    fireEvent.change(screen.getByTestId('deadman-time'), { target: { value: '09:10' } })
    await settle()
    expect(r.calls.filter((c) => c.op === 'configure')).toHaveLength(1)
    expect(screen.queryByTestId('reminders-msg')).toBeNull()
    expect(hits).toEqual(['light'])
  })

  it('保存失败：不给触感，写“没有保存成功”', async () => {
    const r: Reminders = { ...memoryReminders(undefined, true), configure: async () => Promise.reject(new Error('x')) }
    show({ reminders: r })
    await settle()
    fireEvent.click(screen.getByTestId('reminders-enabled'))
    await settle()
    expect(hits).toEqual([])
    expect(screen.getByTestId('reminders-msg').textContent).toBe('没有保存成功')
  })

  it('连着改两下：按顺序交给原生薄层，后改的盖住先改的', async () => {
    const order: string[] = []
    const mem = memoryReminders(undefined, true)
    let first = true
    const r: Reminders = {
      ...mem,
      configure: async (s, d, f) => {
        // 第一次故意慢回来
        if (first) {
          first = false
          await new Promise((res) => setTimeout(res, 20))
        }
        order.push(s.reminder ?? '')
        return mem.configure(s, d, f)
      },
    }
    show({ reminders: r })
    await settle()
    fireEvent.change(screen.getByTestId('reminder-time'), { target: { value: '07:41' } })
    fireEvent.change(screen.getByTestId('reminder-time'), { target: { value: '07:42' } })
    await act(async () => void (await new Promise((res) => setTimeout(res, 60))))
    expect(order).toEqual(['07:41', '07:42'])
    expect((await mem.status()).reminder).toBe('07:42')
  })
})

describe('重新配对、清空：底部弹层，两个次按钮，不用红色', () => {
  for (const [id, title, go] of [
    ['repair', '重新配对', '清空并重新配对'],
    ['wipe', '清空这台手机', '清空这台手机'],
  ] as const) {
    it(`${title}`, async () => {
      const calls: string[] = []
      show(liveProps({ queued: 1, onForget: async (why) => void calls.push(why) }))
      await settle()
      expect(screen.queryByTestId('forget-sheet')).toBeNull()
      fireEvent.click(screen.getByTestId(id))
      const sheet = screen.getByTestId('forget-sheet')
      expect(sheet.getAttribute('role') ?? within(sheet).queryByRole('dialog')).toBeTruthy()
      expect(within(sheet).getByTestId('forget-confirm').textContent).toContain('不能撤销')
      expect(within(sheet).getByTestId('forget-queued').textContent).toContain('1 条')
      const cancel = within(sheet).getByTestId('forget-cancel')
      const ok = within(sheet).getByTestId('forget-go')
      expect([cancel.getAttribute('data-btn'), ok.getAttribute('data-btn')]).toEqual(['secondary', 'secondary'])
      expect([cancel.textContent, ok.textContent]).toEqual(['不清了', go])
      // 弹层里任何元素都不带 err 色
      const errs = Array.from(sheet.querySelectorAll('[class]')).filter((e) => /(^|[\s:-])err(\b|-)/.test(e.getAttribute('class') ?? ''))
      expect(errs).toEqual([])
      expect(/(^|[\s:-])err(\b|-)/.test(sheet.getAttribute('class') ?? '')).toBe(false)
      // 不清了：关掉，什么都没清
      fireEvent.click(cancel)
      expect(screen.queryByTestId('forget-sheet')).toBeNull()
      expect(calls).toEqual([])
      // 返回键也能关
      fireEvent.click(screen.getByTestId(id))
      await act(async () => void handleBack())
      await settle()
      expect(screen.queryByTestId('forget-sheet')).toBeNull()
      // 确认才清
      fireEvent.click(screen.getByTestId(id))
      fireEvent.click(screen.getByTestId('forget-go'))
      await settle()
      expect(calls).toEqual([id])
    })
  }

  it('没有待清的记录时写“没有待发、需处理或被拒的记录”', async () => {
    show(liveProps({ queued: 0 }))
    await settle()
    fireEvent.click(screen.getByTestId('wipe'))
    expect(screen.getByTestId('forget-none')).toBeTruthy()
    expect(screen.queryByTestId('forget-queued')).toBeNull()
  })
})

describe('技术词只在版本页', () => {
  const TECH = ['网关', 'abc1234', 'd000000000001', '设备密钥']
  const pageText = () => {
    const box = screen.getByTestId('settings')
    const labels = Array.from(box.querySelectorAll('[aria-label]')).map((e) => e.getAttribute('aria-label'))
    return `${box.textContent}\n${labels.join('\n')}`
  }

  it('首页和其他二级页：没有诊断区，没有技术词和禁词', async () => {
    show(liveProps())
    await settle()
    const check = () => {
      expect(screen.getByTestId('settings').querySelector('[data-diagnostic]')).toBeNull()
      const t = pageText()
      expect(TECH.filter((w) => t.includes(w))).toEqual([])
      expect(findForbidden(t)).toEqual([])
    }
    check()
    for (const [name] of SUBS) {
      if (name === 'version') continue
      fireEvent.click(screen.getByTestId(`settings-row-${name}`))
      await settle()
      check()
      fireEvent.click(screen.getByTestId('settings-back'))
      await settle()
    }
  })

  it('版本页：技术词都在标了 data-diagnostic 的诊断区里，诊断区外面没有', async () => {
    show(liveProps())
    await settle()
    fireEvent.click(screen.getByTestId('settings-row-version'))
    await settle()
    const diag = screen.getByTestId('build-info')
    expect(diag.hasAttribute('data-diagnostic')).toBe(true)
    for (const w of TECH) expect(diag.textContent).toContain(w)
    const box = screen.getByTestId('settings').cloneNode(true) as HTMLElement
    for (const el of Array.from(box.querySelectorAll('[data-diagnostic]'))) el.remove()
    expect(TECH.filter((w) => box.textContent!.includes(w))).toEqual([])
  })
})

describe('示例场景只在示例模式的版本页里', () => {
  it('示例应用：设置首页和其他二级页没有，版本页最下面有', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle()
    expect(screen.queryByTestId('scenarios')).toBeNull()
    fireEvent.click(within(screen.getByRole('navigation')).getByText('我'))
    const st = screen.getByTestId('me-settings')
    if (st.tagName === 'BUTTON') fireEvent.click(st)
    await settle()
    expect(screen.getByTestId('settings')).toBeTruthy()
    expect(screen.queryByTestId('scenarios')).toBeNull()
    for (const [name] of SUBS) {
      fireEvent.click(screen.getByTestId(`settings-row-${name}`))
      await settle()
      if (name === 'version') {
        const sc = screen.getByTestId('scenarios')
        // 在版本页里，并且在诊断信息的后面
        expect(screen.getByTestId('settings-sub-version').contains(sc)).toBe(true)
        expect(screen.getByTestId('build-info').compareDocumentPosition(sc) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
        expect(screen.getByTestId('toggle-online')).toBeTruthy()
      } else {
        expect(screen.queryByTestId('scenarios')).toBeNull()
      }
      fireEvent.click(screen.getByTestId('settings-back'))
      await settle()
    }
  })

  it('联网模式的外壳不给 Settings 传调试区（源码断言：debug 只在示例外壳里出现一次）', () => {
    const src = readFileSync(join(__dirname, '..', 'src', 'App.tsx'), 'utf8')
    const live = src.slice(src.indexOf('export function LiveApp('), src.indexOf('export default function App('))
    const fixture = src.slice(src.indexOf('function FixtureShell('), src.indexOf('function FixtureApp('))
    expect(live.length).toBeGreaterThan(0)
    expect(fixture.length).toBeGreaterThan(0)
    expect(live).not.toMatch(/\bdebug=/)
    expect(live).not.toContain('data-testid="scenarios"')
    expect((fixture.match(/\bdebug=/g) ?? []).length).toBe(1)
    expect((src.match(/data-testid="scenarios"/g) ?? []).length).toBe(1)
  })
})

describe('P3-51：连接页只用用户的话写连接状态，地址只在版本页', () => {
  const results: SelfCheckResult[] = [
    { kind: 'gateway_down', label: '局域网', base: 'https://192.168.1.5:8443', tailscale: false, vpn: false },
    { kind: 'ok', label: 'Tailscale', base: 'https://box.tail.example:8443', tailscale: true, vpn: true },
  ]
  const TECHY = ['https://', '192.168', 'tail.example', '局域网', '网关', 'Tailscale', '地址']
  const bodyText = () => screen.getByTestId('settings').textContent!

  it('自检前后：正文没有地址和技术词；说明在 ⓘ 弹层里；结果标题写“在哪里：能不能连上”', async () => {
    show(liveProps({ selfCheck: async () => results }))
    await settle()
    fireEvent.click(screen.getByTestId('settings-row-connection'))
    expect(screen.getByTestId('connection-lead').textContent).toBe('看这台手机能不能连上家里的电脑。')
    expect(TECHY.filter((w) => bodyText().includes(w))).toEqual([])
    fireEvent.click(screen.getByTestId('connection-info'))
    const info = screen.getByTestId('connection-info-sheet')
    expect(info.textContent).toContain('有两个地址时先试局域网、再试 Tailscale，各报一条。')
    fireEvent.click(within(info).getByTestId('sheet-ok'))
    expect(screen.queryByTestId('connection-info-sheet')).toBeNull()
    fireEvent.click(screen.getByTestId('selfcheck-run'))
    await settle()
    const out = screen.getAllByTestId('selfcheck-result')
    expect(out[0].textContent!.startsWith('在家里的网络：暂时连不上')).toBe(true)
    // 连上了不写第二行
    expect(out[1].textContent).toBe('在外面：能连上')
    expect(out[0].textContent).toContain('联系不上家里的电脑')
    expect(TECHY.filter((w) => bodyText().includes(w))).toEqual([])
    expect(screen.getByTestId('settings').querySelector('[data-diagnostic]')).toBeNull()
    // 地址在版本页的诊断区里
    fireEvent.click(screen.getByTestId('settings-back'))
    fireEvent.click(screen.getByTestId('settings-row-version'))
    expect(screen.getByTestId('build-info').textContent).toContain('https://192.168.1.5:8443')
  })

  it('“Tailscale”只出现在要用户去打开它的那条说明里（VPN 没开）；没有地址时写“家里的电脑”', async () => {
    const r2: SelfCheckResult[] = [{ kind: 'vpn_off', label: 'Tailscale', base: 'https://100.101.102.103:8443', tailscale: true, vpn: false }]
    show(liveProps({ selfCheck: async () => r2 }))
    await settle()
    fireEvent.click(screen.getByTestId('settings-row-connection'))
    fireEvent.click(screen.getByTestId('selfcheck-run'))
    await settle()
    const res = screen.getByTestId('selfcheck-result')
    expect(res.textContent).toContain('在外面：暂时连不上')
    expect(res.textContent).toContain('打开 Tailscale 之后再试')
    const rest = screen.getByTestId('settings').cloneNode(true) as HTMLElement
    rest.querySelector('[data-testid="selfcheck-result"]')!.remove()
    expect(TECHY.filter((w) => rest.textContent!.includes(w))).toEqual([])
    cleanup()
    show(liveProps({ selfCheck: async () => [{ kind: 'unconfigured', label: '电脑', tailscale: false, vpn: null }] }))
    await settle()
    fireEvent.click(screen.getByTestId('settings-row-connection'))
    fireEvent.click(screen.getByTestId('selfcheck-run'))
    await settle()
    expect(screen.getByTestId('selfcheck-result').textContent).toContain('家里的电脑：暂时连不上')
  })
})

describe('P3-52：改动合并在最新交出去的那份上', () => {
  it('同一个 act 里先拨开关、再改提醒时间：交给原生的配置两项都在；之后只改一项，另一项保持', async () => {
    const r = memoryReminders(undefined, true)
    show({ reminders: r })
    await settle()
    // 同一次渲染里的两个处理函数（先取出来，中间不重画）：模拟两次改动落在同一次渲染里
    const propsOf = (el: Element) => (el as unknown as Record<string, { onChange: (e: unknown) => void }>)[Object.keys(el).find((k) => k.startsWith('__reactProps$'))!]
    const sw = propsOf(screen.getByTestId('reminders-enabled'))
    const tm = propsOf(screen.getByTestId('reminder-time'))
    act(() => {
      sw.onChange({ target: { checked: true } })
      tm.onChange({ target: { value: '07:15' } })
    })
    await settle()
    const cfg = () => r.calls.filter((c) => c.op === 'configure').map((c) => c.arg as { enabled: boolean; reminder: string; deadman: string })
    expect(cfg().pop()).toMatchObject({ enabled: true, reminder: '07:15', deadman: '09:00' })
    expect((screen.getByTestId('reminders-enabled') as HTMLInputElement).checked).toBe(true)
    expect((screen.getByTestId('reminder-time') as HTMLInputElement).value).toBe('07:15')
    fireEvent.change(screen.getByTestId('deadman-time'), { target: { value: '09:30' } })
    await settle()
    expect(cfg().pop()).toMatchObject({ enabled: true, reminder: '07:15', deadman: '09:30' })
    expect((await r.status()).reminder).toBe('07:15')
  })

  it('从系统里读回已有的设置后只改一项：其余照读回来的值交出去', async () => {
    const r = memoryReminders(undefined, true)
    await r.configure({ enabled: true, reminder: '06:50', deadman: '08:10' })
    show({ reminders: r })
    await settle()
    fireEvent.change(screen.getByTestId('deadman-time'), { target: { value: '08:40' } })
    await settle()
    expect(r.calls.filter((c) => c.op === 'configure').pop()!.arg).toMatchObject({ enabled: true, reminder: '06:50', deadman: '08:40' })
  })

  // P3-54：读回系统设置之前用户就改了：先暂存，读回后合并到读回的值上再交出去（没改的项用读回的，不用缺省值）
  async function lateRead(statusOk = true) {
    const mem = memoryReminders(undefined, true)
    await mem.configure({ enabled: true, reminder: '06:00', deadman: '08:00' })
    const before = await mem.status()
    let release!: () => void
    const late = new Promise<void>((res) => (release = res))
    const r: Reminders = {
      ...mem,
      status: async () => {
        await late
        if (!statusOk) throw new Error('读不回来')
        return before
      },
    }
    const n0 = mem.calls.filter((c) => c.op === 'configure').length
    show({ reminders: r })
    await settle()
    const configs = () => mem.calls.filter((c) => c.op === 'configure').slice(n0).map((c) => {
          const a = c.arg as { enabled: boolean; reminder: string | null; deadman: string | null }
          return { enabled: a.enabled, reminder: a.reminder, deadman: a.deadman }
        })
    return { mem, release: () => act(async () => release()), configs }
  }

  it('读回前改提醒时间：读回前不交给原生；读回后交出的配置里提醒时间是用户的，其余是读回的值', async () => {
    const t = await lateRead()
    fireEvent.change(screen.getByTestId('reminder-time'), { target: { value: '07:20' } })
    await settle()
    expect((screen.getByTestId('reminder-time') as HTMLInputElement).value).toBe('07:20')
    expect(t.configs()).toEqual([])
    expect(hits).toEqual([])
    await t.release()
    await settle()
    expect(t.configs()).toEqual([{ enabled: true, reminder: '07:20', deadman: '08:00' }])
    expect((screen.getByTestId('reminder-time') as HTMLInputElement).value).toBe('07:20')
    expect((screen.getByTestId('deadman-time') as HTMLInputElement).value).toBe('08:00')
    expect((screen.getByTestId('reminders-enabled') as HTMLInputElement).checked).toBe(true)
    expect(hits).toEqual(['light'])
    // 读回之后再改，照常合并在最新的那份上
    fireEvent.change(screen.getByTestId('deadman-time'), { target: { value: '08:30' } })
    await settle()
    expect(t.configs().pop()).toEqual({ enabled: true, reminder: '07:20', deadman: '08:30' })
  })

  it('读回前连改两项：两项都在，没改的那项用读回的值', async () => {
    const t = await lateRead()
    fireEvent.click(screen.getByTestId('reminders-enabled'))
    fireEvent.change(screen.getByTestId('deadman-time'), { target: { value: '09:40' } })
    await settle()
    expect(t.configs()).toEqual([])
    await t.release()
    await settle()
    // 页面上开关一开始是缺省的“关”，用户拨成“开”
    expect(t.configs()).toEqual([{ enabled: true, reminder: '06:00', deadman: '09:40' }])
  })

  it('读回前什么都没改：读回后不交任何配置', async () => {
    const t = await lateRead()
    await t.release()
    await settle()
    expect(t.configs()).toEqual([])
    expect((screen.getByTestId('reminder-time') as HTMLInputElement).value).toBe('06:00')
  })

  it('读设置失败：没改的项只能用缺省值，照样交出去', async () => {
    const t = await lateRead(false)
    fireEvent.change(screen.getByTestId('reminder-time'), { target: { value: '07:20' } })
    await settle()
    await t.release()
    await settle()
    expect(t.configs()).toEqual([{ enabled: false, reminder: '07:20', deadman: '09:00' }])
  })
})
