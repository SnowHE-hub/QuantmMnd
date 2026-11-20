import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { StrictMode, useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 禁止截图的原生调用换成替身（一律当作已确认打开）
vi.mock('../src/native/privacyScreen', () => ({ useSecureScreen: (): SecureState => 'ok' }))

import App from '../src/App'
import { backDepth, handleBack, hasPlaceholder, resetBackStack, useBackLayer } from '../src/app/backstack'
import { Sheet } from '../src/components/ui'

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
    // 系统返回用掉了占位；还有一层（详情），要立刻补回一格
    expect(hasPlaceholder()).toBe(true)
    await pressBack(() => expect(screen.queryByTestId('stock-title')).toBeNull())
    expect(screen.getAllByTestId('candidate').length).toBeGreaterThan(0)
    expect(backDepth()).toBe(0)
  })

  it('详情里的弹层用“知道了”关掉：只从层栈里拿掉弹层，详情还在，历史里仍是那一格占位（预登记 18）', async () => {
    render(<App />)
    fireEvent.click(screen.getByTestId('sub-candidates'))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    const len = window.history.length
    fireEvent.click(screen.getByTestId('composite-info'))
    // 再开一层不再压历史
    expect(window.history.length).toBe(len)
    expect(backDepth()).toBe(2)
    fireEvent.click(within(screen.getByRole('dialog')).getByTestId('sheet-ok'))
    await act(async () => {
      await Promise.resolve()
    })
    expect(screen.getByTestId('stock-title')).toBeTruthy()
    expect(backDepth()).toBe(1)
    expect(hasPlaceholder()).toBe(true)
    // 再按返回：退出详情
    await pressBack(() => expect(screen.queryByTestId('stock-title')).toBeNull())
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

/** 一个能在同一次渲染里把弹层 A 换成弹层 B 的小组件（Judge P2-7 的情形） */
function Swap() {
  const [which, setWhich] = useState<'A' | 'B' | null>('A')
  return (
    <>
      {which === 'A' ? (
        <Sheet key="A" title="A" onClose={() => setWhich(null)} testId="sheet-a">
          <button type="button" data-testid="to-b" onClick={() => setWhich('B')}>
            换成 B
          </button>
        </Sheet>
      ) : null}
      {which === 'B' ? <Sheet key="B" title="B" onClose={() => setWhich(null)} testId="sheet-b">
          <p>B</p>
        </Sheet> : null}
      <span data-testid="which">{which ?? 'none'}</span>
    </>
  )
}

/** 外层带着内层一起卸掉（P3-44 的情形） */
function Inner() {
  useBackLayer(() => undefined)
  return <span data-testid="inner" />
}
function Outer() {
  useBackLayer(() => undefined)
  return <Inner />
}
function Host() {
  const [on, setOn] = useState(true)
  return (
    <>
      {on ? <Outer /> : null}
      <button type="button" data-testid="unmount" onClick={() => setOn(false)}>
        卸掉
      </button>
    </>
  )
}

describe('P2-7、P3-44：历史里恰好一格占位', () => {
  it('同一次渲染里关 A 开 B，然后按返回：B 被关掉', async () => {
    render(<Swap />)
    fireEvent.click(screen.getByTestId('to-b'))
    expect(screen.getByTestId('which').textContent).toBe('B')
    await act(async () => {
      await Promise.resolve()
    })
    expect(backDepth()).toBe(1)
    expect(hasPlaceholder()).toBe(true)
    await pressBack(() => expect(screen.getByTestId('which').textContent).toBe('none'))
    expect(backDepth()).toBe(0)
  })

  it('严格模式（开发时的二次挂载）里打开弹层，按返回能关掉', async () => {
    render(
      <StrictMode>
        <App />
      </StrictMode>,
    )
    tab('持仓')
    fireEvent.click(screen.getByTestId('paper-info'))
    await act(async () => {
      await Promise.resolve()
    })
    expect(screen.getByRole('dialog')).toBeTruthy()
    expect(backDepth()).toBe(1)
    await pressBack(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(backDepth()).toBe(0)
  })

  it('非最上面的一层带着上面一层一起卸掉：层栈清空，占位只退一次，历史回到打开前那一格', async () => {
    const before = window.history.state
    render(<Host />)
    expect(backDepth()).toBe(2)
    expect(hasPlaceholder()).toBe(true)
    fireEvent.click(screen.getByTestId('unmount'))
    expect(backDepth()).toBe(0)
    await waitFor(() => expect(window.history.state).toEqual(before), { timeout: 5000 })
    expect(hasPlaceholder()).toBe(false)
  })

  it('handleBack()（给 @capacitor/app 的 backButton 用）：有层时关最上面一层、返回 true；没有层时返回 false', async () => {
    render(<Swap />)
    expect(screen.getByTestId('which').textContent).toBe('A')
    let r = false
    act(() => {
      r = handleBack()
    })
    expect(r).toBe(true)
    expect(screen.getByTestId('which').textContent).toBe('none')
    expect(backDepth()).toBe(0)
    expect(handleBack()).toBe(false)
    await waitFor(() => expect(hasPlaceholder()).toBe(false))
  })
})

/** 两个并排的层，下面那层可以单独卸掉（P3-44：非最上面一层卸载） */
function TwoLayers() {
  const [a, setA] = useState(true)
  const [b, setB] = useState(true)
  return (
    <>
      {a ? <Named name="a" onBack={() => setA(false)} /> : null}
      {b ? <Named name="b" onBack={() => setB(false)} /> : null}
      <button type="button" data-testid="drop-a" onClick={() => setA(false)}>
        卸掉 a
      </button>
    </>
  )
}
function Named({ name, onBack }: { name: string; onBack: () => void }) {
  useBackLayer(onBack)
  return <span data-testid={`layer-${name}`} />
}

describe('P2-7、P3-44：补充', () => {
  it('下面那层单独卸掉：层栈只剩上面那层，占位还在；按返回关的是上面那层', async () => {
    render(<TwoLayers />)
    expect(backDepth()).toBe(2)
    fireEvent.click(screen.getByTestId('drop-a'))
    await act(async () => {
      await Promise.resolve()
    })
    expect(backDepth()).toBe(1)
    expect(hasPlaceholder()).toBe(true)
    await pressBack(() => expect(screen.queryByTestId('layer-b')).toBeNull())
    expect(backDepth()).toBe(0)
  })

  it('关掉最后一层、自己退占位的 popstate 还没到时又开了一层：那次 popstate 不算系统返回，新开的不被关', async () => {
    render(<App />)
    tab('持仓')
    fireEvent.click(screen.getByTestId('paper-info'))
    fireEvent.click(within(screen.getByRole('dialog')).getByTestId('sheet-ok'))
    await act(async () => {
      await Promise.resolve() // 微任务里已经退了占位，popstate 还没到
    })
    fireEvent.click(screen.getByTestId('paper-info'))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 60))
    })
    expect(screen.getByRole('dialog')).toBeTruthy()
    expect(backDepth()).toBe(1)
    expect(hasPlaceholder()).toBe(true)
    // 之后真按一次返回：要关掉这个弹层（不能被前面那次自己退的记账吃掉）
    await pressBack(() => expect(screen.queryByRole('dialog')).toBeNull())
  })
})
