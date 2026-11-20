import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 禁止截图的原生调用换成替身（一律当作已确认打开）
vi.mock('../src/native/privacyScreen', () => ({ useSecureScreen: (): SecureState => 'ok' }))

import App from '../src/App'
import { backDepth, resetBackStack } from '../src/app/backstack'

// 设计第二轮 · 批次 3：系统返回键（批次 1 遗留 P3-5；规格 6.5、M7；批次 3 预登记第 3 节）。
// jsdom 里用 history.back() 模拟系统返回键：它异步派发 popstate，等一下再看。

/** 按一下系统返回键，等到 until 成立（按条件等，不靠固定毫秒：全量负载下 popstate 来得慢） */
const pressBack = async (until: () => void) => {
  act(() => {
    window.history.back()
  })
  await waitFor(until, { timeout: 5000 })
}
/** 不该有变化的返回键：等 popstate 真的来过（history.state 变了）再看 */
const pressBackNoop = async () => {
  const before = window.history.state
  act(() => {
    window.history.back()
  })
  await waitFor(() => expect(window.history.state).not.toBe(before), { timeout: 5000 }).catch(() => undefined)
}
const tab = (name: string) => fireEvent.click(within(screen.getByRole('navigation')).getByText(name))

beforeEach(() => {
  resetBackStack()
})

describe('P3-5：系统返回键', () => {
  it('弹层打开时按返回：弹层关闭，焦点回到原按钮（M7）', async () => {
    render(<App />)
    tab('持仓')
    const btn = screen.getByTestId('paper-info')
    btn.focus()
    fireEvent.click(btn)
    expect(screen.getByRole('dialog')).toBeTruthy()
    expect(backDepth()).toBe(1)
    await pressBack(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(backDepth()).toBe(0)
    expect(document.activeElement).toBe(screen.getByTestId('paper-info'))
  })

  it('用“知道了”关掉以后，压的那一层也消掉；之后再按返回，页面不变', async () => {
    render(<App />)
    tab('持仓')
    fireEvent.click(screen.getByTestId('paper-info'))
    fireEvent.click(within(screen.getByRole('dialog')).getByTestId('sheet-ok'))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(backDepth()).toBe(0)
    await pressBackNoop()
    expect(screen.getByTestId('paper')).toBeTruthy()
  })

  it('个股详情按返回回到原来的列表；详情里打开弹层再按返回，只关弹层，还在详情页', async () => {
    render(<App />)
    fireEvent.click(screen.getByTestId('sub-candidates'))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    expect(screen.getByTestId('stock-title')).toBeTruthy()
    expect(backDepth()).toBe(1)
    fireEvent.click(screen.getByTestId('composite-info'))
    expect(screen.getByRole('dialog')).toBeTruthy()
    expect(backDepth()).toBe(2)
    await pressBack(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.getByTestId('stock-title')).toBeTruthy()
    expect(backDepth()).toBe(1)
    await pressBack(() => expect(screen.queryByTestId('stock-title')).toBeNull())
    expect(screen.getAllByTestId('candidate').length).toBeGreaterThan(0)
    expect(backDepth()).toBe(0)
  })

  it('详情里的弹层用“知道了”关掉：只消掉弹层那一层，详情还在，历史停在详情那一层', async () => {
    render(<App />)
    fireEvent.click(screen.getByTestId('sub-candidates'))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    const stockState = window.history.state
    fireEvent.click(screen.getByTestId('composite-info'))
    expect(window.history.state).not.toEqual(stockState)
    fireEvent.click(within(screen.getByRole('dialog')).getByTestId('sheet-ok'))
    // 关弹层时自己退掉的那一格：历史回到详情那一层；这一次 back 引起的 popstate 不能把详情也关掉
    await waitFor(() => expect(window.history.state).toEqual(stockState), { timeout: 5000 })
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50))
    })
    expect(screen.getByTestId('stock-title')).toBeTruthy()
    expect(backDepth()).toBe(1)
  })

  it('用页面上的返回按钮退出详情：那一层也消掉，之后按返回不会把别的东西关掉', async () => {
    render(<App />)
    fireEvent.click(screen.getByTestId('sub-candidates'))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    fireEvent.click(screen.getByTestId('stock-back'))
    expect(backDepth()).toBe(0)
    expect(screen.getAllByTestId('candidate').length).toBeGreaterThan(0)
    await pressBackNoop()
    expect(screen.getAllByTestId('candidate').length).toBeGreaterThan(0)
  })

  it('一级页上没有压过的层：按返回 App 不做任何事（交给系统退到后台）', async () => {
    render(<App />)
    tab('记分')
    expect(backDepth()).toBe(0)
    await pressBackNoop()
    expect(screen.getByTestId('scoreboard')).toBeTruthy()
  })
})
