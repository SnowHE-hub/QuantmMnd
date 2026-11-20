import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { openCard, pickScenario } from './helpers'
import type { SecureState } from '../src/native/privacyScreen'

// 把原生的禁止截图换成可以观察的替身：记下每次要求的是开还是关，并且可以让它"确认不了"。
const secure = vi.hoisted(() => ({ calls: [] as boolean[], state: 'ok' as SecureState }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean): SecureState => {
    secure.calls.push(sensitive)
    return sensitive ? secure.state : 'ok'
  },
}))

import App, { isSensitive } from '../src/App'
import { ErrorBoundary } from '../src/components/ErrorBoundary'
import { APP_TIMEOUT } from './timeouts'

const last = () => secure.calls[secure.calls.length - 1]
// 个人层的页面还要过一道解锁确认（示例模式下总是通过，但结果是异步回来的）
const settle = () => act(async () => undefined)
const tab = (name: string) => fireEvent.click(within(screen.getByRole('navigation')).getByText(name))
/** 示例模式的调试区（批次 3 的 3.3 起在 我 › 设置 › 版本 的最下面） */
const openDebug = () => {
  if (screen.queryByTestId('scenarios')) return
  tab('我')
  const st = screen.getByTestId('me-settings')
  if (st.tagName === 'BUTTON') fireEvent.click(st)
  fireEvent.click(screen.getByTestId('settings-row-version'))
}
const scenario = (label: string) => {
  // 批次 3（3.3）起示例场景在 我 › 设置 › 版本 里，走共用的 pickScenario
  pickScenario(label)
}

beforeEach(() => {
  secure.calls.length = 0
  secure.state = 'ok'
})

describe('Judge C-4：哪些页面要求禁止截图', () => {
  it('今日页有个人持仓卡时要求禁止截图', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    scenario('含个人持仓卡')
    await settle()
    expect(screen.getByTestId('today').textContent).toContain('示例甲')
    expect(last()).toBe(true)
  })

  it('今日页只有公开卡片时不要求（后端 v1 的快照就是这样）', () => {
    render(<App />)
    expect(screen.getByTestId('today').textContent).toContain('合并 30 条')
    expect(last()).toBe(false)
  })

  it('我的持仓页要求禁止截图；纸面账本不要求', () => {
    render(<App />)
    tab('持仓')
    expect(screen.getByTestId('paper')).toBeTruthy()
    expect(last()).toBe(false)
    fireEvent.click(screen.getByTestId('sub-holdings'))
    expect(screen.getByTestId('holdings')).toBeTruthy()
    expect(last()).toBe(true)
  })

  it('决策日志要求禁止截图；裁判、我不要求', () => {
    render(<App />)
    tab('记录')
    expect(last()).toBe(true)
    tab('记分')
    expect(last()).toBe(false)
    tab('我')
    expect(last()).toBe(false)
  })

  it('今日页没有个人持仓卡时不要求（空场景）', () => {
    render(<App />)
    scenario('空')
    expect(screen.getByTestId('today').textContent).toContain('今天没有需要你做的事')
    expect(last()).toBe(false)
  })

  it('规则表：没有列为安全的页面一律要求保护', () => {
    expect(isSensitive('today', 'paper', true)).toBe(true)
    expect(isSensitive('today', 'paper', false)).toBe(false)
    expect(isSensitive('ledger', 'holdings', false)).toBe(true)
    expect(isSensitive('ledger', 'paper', true)).toBe(false)
    expect(isSensitive('decisions', 'paper', false)).toBe(true)
    expect(isSensitive('judge', 'paper', true)).toBe(false)
    expect(isSensitive('me', 'holdings', true)).toBe(false)
    expect(isSensitive('not-a-tab' as never, 'paper', false)).toBe(true)
  })
})

describe('Judge C-4：禁止截图确认不了时，不显示个人层内容', () => {
  it.each(['failed', 'pending'] as const)('%s', (state) => {
    secure.state = state
    render(<App />)
    scenario('含个人持仓卡')
    const today = screen.getByTestId('today').textContent!
    expect(today).not.toContain('示例甲')
    expect(today).not.toContain('605168.SH')
    // 设计第二轮：这句改成横幅“有 N 项个人内容没显示”（规格 4.14.1）；并且页面上有“需要解锁/个人内容没有显示”的块
    expect(screen.getByTestId('secure-hidden').textContent).toContain('有 1 项个人内容没显示')
    expect(screen.getByTestId('gate-bar')).toBeTruthy()
    expect(today).toContain('合并 30 条')

    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    expect(screen.getByTestId('holdings').dataset.view).toBe('hidden')
    expect(screen.getByTestId('holdings').textContent).not.toContain('比例版')
    // 加：隐藏时没有任何持仓行、名称、构成条
    expect(screen.queryAllByTestId('holding-row')).toHaveLength(0)
    expect(screen.queryByTestId('holdings-stack')).toBeNull()
    expect(screen.getByTestId('holdings').textContent).not.toContain('示例甲')

    tab('记录')
    expect(screen.getByTestId('decisions').dataset.view).toBe('hidden')
    expect(screen.getByTestId('decisions').textContent).not.toContain('示例乙')
  })

  it('确认打开之后才显示', async () => {
    render(<App />)
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    await settle()
    expect(screen.getByTestId('holdings').dataset.view).toBe('shown')
    tab('记录')
    await settle()
    expect(screen.getByTestId('decisions').dataset.view).toBe('ok')
  })
})

describe('Judge C-3：错误边界', () => {
  it('页面渲染抛错时换成失败态，不白屏，不把错误内容放到屏幕上', () => {
    const Boom = (): never => {
      throw new Error('SECRET-STACK-TEXT')
    }
    const spy = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    render(
      <ErrorBoundary name="今日">
        <Boom />
      </ErrorBoundary>,
    )
    spy.mockRestore()
    const el = screen.getByTestId('page-crashed')
    // 设计第二轮：页名不再写成大标题（顶栏已有），记在 data-page 上；失败态是一条错误横幅（err 描边加叉）
    expect(el.dataset.page).toBe('今日')
    expect(el.textContent).toContain('这一页的内容出了错，没有显示')
    expect(el.textContent).not.toContain('SECRET-STACK-TEXT')
    expect(el.innerHTML).not.toContain('SECRET-STACK-TEXT')
    const bar = within(el).getByTestId('error-bar')
    expect(bar.dataset.banner).toBe('err')
    expect(bar.querySelector('[data-icon]')!.getAttribute('data-icon')).toBe('cross')
  })
})

describe('各场景各标签都不白屏', () => {
  const labels = ['正常', '含个人持仓卡', '空', '产物晚到', '已过结果可见', '收盘后数据未到', '陈旧（电脑标的）', '陈旧（电脑关机）', '失败', '缺失', '未知', '机器离线', '从未同步', '没写日期', '没有日历', '内层缺字段', '用户树缺字段', '坏响应']
  it.each(labels)('%s', (label) => {
    render(<App />)
    scenario(label)
    for (const t of ['今日', '持仓', '记录', '记分', '我']) {
      tab(t)
      expect(screen.queryByTestId('page-crashed')).toBeNull()
      // 设计第二轮：页面标题移到顶栏（不在 main 里），正文里也删掉了成段的说明，所以把顶栏和正文合起来量
      expect(screen.getAllByTestId('topbar')).toHaveLength(1)
      expect((screen.getByTestId('topbar').textContent ?? '').length).toBeGreaterThan(0)
      expect((screen.getByTestId('topbar').textContent ?? '').length + (screen.getByRole('main').textContent ?? '').length).toBeGreaterThan(20)
      expect((screen.getByRole('main').textContent ?? '').length).toBeGreaterThan(8)
    }
    tab('持仓')
    fireEvent.click(screen.getByTestId('sub-holdings'))
    expect(screen.queryByTestId('page-crashed')).toBeNull()
  })
})

describe('离线待发队列：恢复联网后自动补发', () => {
  it('离线时记一条是待发；恢复联网后变成已记录，带显示回执', async () => {
    vi.useFakeTimers()
    render(<App />)
    scenario('机器离线')
    const card = screen.getAllByTestId('today-card')[1]
    openCard(card)
    fireEvent.click(within(card).getByText('不照做'))
    await act(async () => {
      fireEvent.click(screen.getByTestId('sheet-commit'))
      await vi.advanceTimersByTimeAsync(10)
    })
    const q = within(screen.getAllByTestId('today-card')[1]).getByTestId('receipt')
    expect(q.dataset.state).toBe('queued')
    // 没被电脑确认之前不出现“已记录”（规格 6.4）
    expect(q.textContent).toContain('已保存，待提交')
    expect(q.textContent).not.toContain('已记录')
    openDebug()
    expect(screen.getByTestId('queue-count').textContent).toContain('待提交 2 条')
    await act(async () => {
      fireEvent.click(screen.getByTestId('toggle-online'))
      await vi.advanceTimersByTimeAsync(50)
    })
    expect(screen.getByTestId('queue-count').textContent).toContain('待提交 0 条')
    tab('今日')
    const r = within(screen.getAllByTestId('today-card')[1]).getByTestId('receipt')
    expect(r.dataset.state).toBe('sent')
    // 设计第二轮：“已有显示回执”不上页面（规格 4.14.1），卡片上是“已记录：不照做 · 结果可见前”
    expect(r.textContent).toContain('已记录：不照做')
    expect(r.textContent).toContain('结果可见前')
    vi.useRealTimers()
  })
})

describe('设备被吊销：清空本地缓存', () => {
  it('网关回 401 revoked 之后，手机上的内容和待发记录都清掉，各页都没有旧内容', async () => {
    vi.useFakeTimers()
    render(<App />)
    expect(screen.getByTestId('today').textContent).toContain('合并 30 条')
    openDebug()
    fireEvent.click(screen.getByTestId('simulate-revoke'))
    tab('今日')
    openCard(screen.getAllByTestId('today-card')[0])
    fireEvent.click(within(screen.getAllByTestId('today-card')[0]).getByText('照做'))
    await act(async () => {
      fireEvent.click(screen.getByTestId('sheet-commit'))
      await vi.advanceTimersByTimeAsync(50)
    })
    expect(screen.getByTestId('revoked-bar').textContent).toContain('设备已被吊销')
    expect(screen.getByTestId('revoked-bar').dataset.banner).toBe('err')
    const today = screen.getByTestId('today')
    expect(today.dataset.view).toBe('missing')
    expect(today.textContent).not.toContain('合并 30 条')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
    tab('持仓')
    expect(screen.getByTestId('paper').dataset.view).toBe('missing')
    expect(screen.queryByTestId('paper-compare')).toBeNull()
    expect(screen.queryByTestId('paper-table')).toBeNull()
    tab('记录')
    expect(screen.getByTestId('decisions').textContent).not.toContain('示例乙')
    tab('我')
    fireEvent.click(screen.getByTestId('me-health'))
    expect(screen.getByTestId('health').dataset.view).toBe('missing')
    openDebug()
    expect(screen.getByTestId('queue-count').textContent).toContain('待提交 0 条')
    vi.useRealTimers()
  })
})
