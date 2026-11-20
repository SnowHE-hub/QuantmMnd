import { Capacitor } from '@capacitor/core'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 禁止截图的原生调用换成替身（一律当作已确认打开）
vi.mock('../src/native/privacyScreen', () => ({ useSecureScreen: (): SecureState => 'ok' }))
// 插件本身换成替身：只记调用，不碰原生
const plugin = vi.hoisted(() => ({ calls: [] as string[], fail: false }))
vi.mock('@capacitor/haptics', () => ({
  ImpactStyle: { Light: 'LIGHT' },
  NotificationType: { Success: 'SUCCESS', Warning: 'WARNING' },
  Haptics: {
    impact: (o: { style: string }) => {
      plugin.calls.push(`impact:${o.style}`)
      return plugin.fail ? Promise.reject(new Error('no vibrator')) : Promise.resolve()
    },
    notification: (o: { type: string }) => {
      plugin.calls.push(`notification:${o.type}`)
      return plugin.fail ? Promise.reject(new Error('no vibrator')) : Promise.resolve()
    },
  },
}))

import App from '../src/App'
import { haptic, setHapticImpl, type HapticKind } from '../src/app/haptics'
import { ReceiptBlock } from '../src/components/TodayCard'
import type { RecordEntry } from '../src/data/recorder'
import { openCard, pickScenario } from './helpers'

// 设计第二轮 · 批次 3：触感反馈（规格 6.3、6.4；批次 3 预登记第 1、2 节）。

const root = join(__dirname, '..')
const calls: HapticKind[] = []

beforeEach(() => {
  calls.length = 0
  plugin.calls.length = 0
  plugin.fail = false
  setHapticImpl((k) => calls.push(k))
})
afterEach(() => {
  setHapticImpl(null)
  vi.restoreAllMocks()
})

describe('G13：依赖写死、哈希和 npm 官方一致', () => {
  it('package.json 是 8.0.2，不带 ^ ~；lock 的 integrity 等于 npm 官方登记的那串；许可 MIT', () => {
    const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8')) as { dependencies: Record<string, string> }
    expect(pkg.dependencies['@capacitor/haptics']).toBe('8.0.2')
    const lock = JSON.parse(readFileSync(join(root, 'package-lock.json'), 'utf8')) as { packages: Record<string, { version?: string; integrity?: string; license?: string; resolved?: string }> }
    const p = lock.packages['node_modules/@capacitor/haptics']
    expect(p.version).toBe('8.0.2')
    expect(p.resolved).toBe('https://registry.npmjs.org/@capacitor/haptics/-/haptics-8.0.2.tgz')
    expect(p.integrity).toBe('sha512-c2hZzRR5Fk1tbTvhG1jhh2XBAf3EhnIerMIb2sl7Mt41Gxx1fhBJFDa0/BI1IbY4loVepyyuqNC9820/GZuoWQ==')
    expect(p.license).toBe('MIT')
  })

  const walk = (d: string, out: string[] = []): string[] => {
    for (const n of readdirSync(d)) {
      const p = join(d, n)
      if (statSync(p).isDirectory()) walk(p, out)
      else if (/\.tsx?$/.test(n)) out.push(p)
    }
    return out
  }
  const rel = (f: string) => relative(join(root, 'src'), f).replace(/\\/g, '/')
  it('应用代码只在 src/app/haptics.ts 里引用这个包；调 haptic( 的只有规格 6.3 的那几处', () => {
    const files = walk(join(root, 'src'))
    expect(files.filter((f) => readFileSync(f, 'utf8').includes('@capacitor/haptics')).map(rel)).toEqual(['app/haptics.ts'])
    // P3-43：文件名单和每个文件里的调用次数都写死（TodayCard：展开、选项、确认、离线、被拒）
    const counts = files
      .filter((f) => !f.endsWith('haptics.ts'))
      .map((f) => [rel(f), (readFileSync(f, 'utf8').match(/\bhaptic\(/g) ?? []).length] as [string, number])
      .filter(([, n]) => n > 0)
      .sort((a, b) => (a[0] < b[0] ? -1 : 1))
    expect(counts).toEqual([
      // 批次 3（3.4）：下拉过阈值（规格 6.2、6.3），每次下拉一次
      ['app/pullrefresh.ts', 1],
      ['components/TodayCard.tsx', 5],
      ['components/money.tsx', 1],
      ['components/paperchart.tsx', 1],
      ['components/ui.tsx', 1],
      // 批次 3（3.3）：设置页开关和时间保存成功（规格 4.10）
      ['pages/Settings.tsx', 1],
    ])
  })
})

describe('包装函数 haptic()', () => {
  it('非原生环境（浏览器、测试）什么都不做', () => {
    setHapticImpl(null)
    haptic('success')
    haptic('light')
    expect(plugin.calls).toEqual([])
  })
  it('原生环境：light 走 impact Light，success、warning 走 notification', () => {
    setHapticImpl(null)
    vi.spyOn(Capacitor, 'isNativePlatform').mockReturnValue(true)
    haptic('light')
    haptic('success')
    haptic('warning')
    expect(plugin.calls).toEqual(['impact:LIGHT', 'notification:SUCCESS', 'notification:WARNING'])
  })
  it('P3-42：异步失败由 haptic() 自己接住：返回值的 catch 恰好被调一次、传的是函数，调这个函数也不往外抛', () => {
    const caught = vi.fn()
    setHapticImpl(() => ({ catch: caught }))
    haptic('success')
    expect(caught).toHaveBeenCalledTimes(1)
    const handler = caught.mock.calls[0][0] as unknown
    expect(typeof handler).toBe('function')
    expect(() => (handler as (e: unknown) => unknown)(new Error('no vibrator'))).not.toThrow()
  })
  it('插件失败（同步抛错或 Promise 被拒）静默忽略，不往外抛', async () => {
    setHapticImpl(null)
    vi.spyOn(Capacitor, 'isNativePlatform').mockReturnValue(true)
    plugin.fail = true
    expect(() => haptic('success')).not.toThrow()
    await Promise.resolve()
    setHapticImpl(() => {
      throw new Error('boom')
    })
    expect(() => haptic('light')).not.toThrow()
  })
})

describe('记录状态变化（规格 6.4）', () => {
  const req = { item_id: 'x', idem: 'i', did: '照做' } as unknown as RecordEntry['req']
  const at = (state: RecordEntry['state']): RecordEntry =>
    ({
      state,
      req,
      receipt: { seq: 1, hash: 'abcdef12', recorded_at: '2026-11-25T10:00:00+08:00', timing: '结果可见前', seen: true, n: 1, batch_n: 1, items: [] },
      reason: '原因',
      retry: undefined,
    }) as unknown as RecordEntry
  it('提交那一下不给；确认时给成功', () => {
    const { rerender } = render(<ReceiptBlock entry={at('sending')} />)
    expect(calls).toEqual([])
    rerender(<ReceiptBlock entry={at('sent')} />)
    expect(calls).toEqual(['success'])
  })
  it('离线记下给轻，没有成功；被拒给警告', () => {
    const { rerender } = render(<ReceiptBlock entry={at('sending')} />)
    rerender(<ReceiptBlock entry={at('queued')} />)
    expect(calls).toEqual(['light'])
    rerender(<ReceiptBlock entry={at('rejected')} />)
    expect(calls).toEqual(['light', 'warning'])
    expect(calls).not.toContain('success')
  })
  it('待提交之后重发（queued → sending）：不给成功；之后确认才给', () => {
    const { rerender } = render(<ReceiptBlock entry={at('queued')} />)
    rerender(<ReceiptBlock entry={at('sending')} />)
    expect(calls).toEqual([])
    rerender(<ReceiptBlock entry={at('sent')} />)
    expect(calls).toEqual(['success'])
  })
  it('第一次画出来就已经是“已记录”（例如重开应用）：不给', () => {
    render(<ReceiptBlock entry={at('sent')} />)
    expect(calls).toEqual([])
  })
})

describe('页面上的调用点（示例模式）', () => {
  const tab = (name: string) => fireEvent.click(within(screen.getByRole('navigation')).getByText(name))
  it('点“记录”展开、点选项：各一次轻；提交之后电脑确认：成功', async () => {
    render(<App />)
    const card = screen.getAllByTestId('today-card')[0]
    openCard(card)
    expect(calls).toEqual(['light'])
    fireEvent.click(within(card).getByText('照做'))
    expect(calls).toEqual(['light', 'light'])
    fireEvent.click(screen.getByText('提交'))
    await waitFor(() => expect(within(screen.getAllByTestId('today-card')[0]).getByTestId('receipt').dataset.state).toBe('sent'), { timeout: 8000 })
    await waitFor(() => expect(calls).toEqual(['light', 'light', 'success']))
  })
  it('眼睛切换：轻', () => {
    render(<App />)
    pickScenario('含持仓金额')
    tab('今日')
    calls.length = 0
    fireEvent.click(within(screen.getByTestId('today-amount')).getByTestId('amounts-eye'))
    expect(calls).toEqual(['light'])
  })
  it('分段控件：换到别的视图给轻，点当前视图不给', () => {
    render(<App />)
    tab('持仓')
    calls.length = 0
    const seg = within(screen.getByTestId('paper-nav-seg'))
    fireEvent.click(seg.getByText('全部'))
    expect(calls).toEqual([])
    fireEvent.click(seg.getByText('一档'))
    expect(calls).toEqual(['light'])
  })
  it('顶栏子页切换给轻，点当前子页不给；底部标签切换、十字线移动不给', () => {
    render(<App />)
    // 当前子页是标题，不是按钮：没有可点的“待办”
    expect(screen.queryByTestId('sub-todo')?.tagName).not.toBe('BUTTON')
    fireEvent.click(screen.getByTestId('sub-candidates'))
    expect(calls).toEqual(['light'])
    calls.length = 0
    tab('持仓')
    tab('记分')
    tab('今日')
    expect(calls).toEqual([])
    tab('持仓')
    act(() => {
      fireEvent.pointerDown(screen.getByTestId('paper-chart-plot'), { clientX: 100 })
      fireEvent.pointerMove(screen.getByTestId('paper-chart-plot'), { clientX: 140 })
    })
    expect(calls).toEqual([])
  })
})
