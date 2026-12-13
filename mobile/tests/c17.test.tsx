import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'

// C17 问证据（后端预登记 C17_assistant_ask.md 第 3、6 节；D1 事后改动 34）。全部是合成的示例数据，示例模式不联网。
import App from '../src/App'
import { ExampleMode } from '../src/components/stock'
import {
  HISTORY_KEY,
  MAX_HISTORY,
  PRIVACY_HISTORY_REDACTED,
  addHistory,
  banners,
  pct,
  readHistory,
  vAsk,
  type AskView,
} from '../src/data/assistant'
import { FAMOUS_CODES } from '../src/fixtures/famous'
import { EXAMPLE } from '../src/fixtures'
import { withFile } from '../src/fixtures/build'
import { demoAsk, exampleAnswer } from '../src/fixtures/ask'
import { AskEvidence, AskHistory, AskResult } from '../src/pages/AskEvidence'
import { StockDetail } from '../src/pages/StockDetail'
import { ONLINE, P, ZONE, clockOf, findAmounts, findForbidden } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const root = join(__dirname, '..')
const CODE = '001950.SZ'
const DATE = '2026-11-25'
const text = () => document.body.textContent ?? ''
const data = (): any => JSON.parse(JSON.stringify(exampleAnswer('最近一期利润怎么样？', CODE, DATE)))
const ans = (f: (d: any) => void = () => undefined): AskView => {
  const d = data()
  f(d)
  return { kind: 'answer', d }
}

beforeEach(() => {
  cleanup()
  window.localStorage.clear()
})

describe('解析：as-1 严格', () => {
  it('示例回答过检查', () => {
    expect(vAsk(data())).toBeNull()
  })
  const bad: [string, (d: any) => void][] = [
    ['多一个键（持仓）', (d) => (d.holdings = [])],
    ['多一个键（钱数）', (d) => (d.budget.cost_rmb = 0.03)],
    ['少一个键', (d) => delete d.sent],
    ['状态不认识', (d) => (d.state = 'ok')],
    ['徽章不认识', (d) => (d.claims[0].badge = '可能对')],
    ['已删除的句子带证据', (d) => (d.claims[4].evidence_ids = ['x'])],
    ['删掉的句数对不上', (d) => (d.removed_count = 2)],
    ['比例超出 0 到 1', (d) => (d.budget.remaining_share = 1.5)],
    ['代码不带后缀', (d) => (d.code = '001950')],
  ]
  for (const [name, f] of bad) {
    it(`拒收：${name}`, () => {
      const d = data()
      f(d)
      expect(vAsk(d)).not.toBeNull()
    })
  }
})

describe('回答页', () => {
  it('按顺序显示：回答、徽章、删掉的句子、工具和证据、费用（比例）、实际发出的请求', () => {
    render(<AskResult v={ans()} />)
    const ids = ['ask-answer', 'ask-claims', 'ask-removed', 'ask-tools', 'ask-budget', 'ask-sent']
    const els = ids.map((i) => screen.getByTestId(i))
    for (let i = 1; i < els.length; i++) expect(els[i - 1].compareDocumentPosition(els[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getAllByTestId('ask-badge').map((b) => b.textContent)).toEqual(['已核实', '已核实', '已核实', '与证据不符', '已删除'])
    expect(screen.getByTestId('ask-removed').textContent).toContain('删掉 1 句')
    expect(screen.getAllByTestId('ask-removed-line')).toHaveLength(1)
    expect(screen.getByTestId('ask-tools').textContent).toContain('financials')
    expect(screen.getByTestId('ask-budget').textContent).toBe('本次用了今日预算的 1%，今日还剩 87%')
    expect(screen.getByTestId('ask-budget-bar')).toBeTruthy()
    expect(screen.getByTestId('ask-copy').textContent).toBe('复制回答')
    expect(pct(0.004)).toBe('0.4%')
    expect(pct(0.0001)).toBe('<0.1%')
    expect(pct(0.01)).toBe('1%')
    expect(pct(0)).toBe('0%')
    expect(pct(null)).toBe('—')
    expect(screen.getByTestId('ask-sent-user').textContent).toContain(`允许研究的股票：${CODE}`)
    expect(screen.getByTestId('ask-sent-system').textContent).toContain('反方证据')
    expect(screen.queryByTestId('ask-state-withheld')).toBeNull()
  })

  it('五种状态（方案 5.10）：弃答、预算用完、隐私拦下、模型不可达、证据被扣留', () => {
    const cases: [AskView, string][] = [
      [ans((d) => (d.state = 'abstain')), 'abstain'],
      [{ kind: 'refused', code: 'budget', reason: 'r' }, 'budget'],
      [{ kind: 'refused', code: 'privacy', reason: 'r' }, 'privacy'],
      [{ kind: 'refused', code: 'unreachable', reason: 'r' }, 'unreachable'],
      [ans((d) => (d.withheld = ['tushare:forecast:x'])), 'withheld'],
    ]
    for (const [v, s] of cases) {
      cleanup()
      render(<AskResult v={v} />)
      expect(screen.getByTestId(`ask-state-${s}`)).toBeTruthy()
      expect(banners(v)).toContain(s)
    }
    expect(screen.getByTestId('ask-withheld').textContent).toContain('tushare:forecast:x')
  })

  it('没有钱数、没有禁用字、不含知名股票代码（Judge P2-2）', () => {
    render(
      <ExampleMode.Provider value={true}>
        <AskEvidence code={CODE} name="示例甲" date={DATE} onBack={() => undefined} ask={demoAsk} />
      </ExampleMode.Provider>,
    )
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '该不该买？' } })
    fireEvent.click(screen.getByTestId('ask-submit'))
    expect(screen.getByTestId('ask-result').dataset.state).toBe('answered')
    expect(findAmounts(text())).toEqual([])
    expect(findForbidden(text())).toEqual([])
    const own = readFileSync(join(root, 'tests/c17.test.tsx'), 'utf8') + readFileSync(join(root, 'src/fixtures/ask.ts'), 'utf8') + text()
    for (const c of FAMOUS_CODES) expect(own).not.toContain(c)
  })

  it('预算余量进度条宽度与 remaining_share 一致；空值时不画进度条', () => {
    const v = ans((d) => {
      d.budget.remaining_share = 0.64
    })
    render(<AskResult v={v} />)
    expect((screen.getByTestId('ask-budget-bar') as HTMLElement).style.width).toBe('64%')
    cleanup()
    const vNull = ans((d) => {
      d.budget.remaining_share = null
    })
    render(<AskResult v={vNull} />)
    expect(screen.queryByTestId('ask-budget-bar')).toBeNull()
  })

  it('复制回答：成功显示已复制并在切换回答后复位；无剪贴板、拒绝或同步抛错时绝不假报已复制', async () => {
    const origClip = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const origExec = (document as unknown as { execCommand?: unknown }).execCommand
    try {
      // 1) 无剪贴板且无 execCommand：报复制失败，不假报已复制
      Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined })
      Object.defineProperty(document, 'execCommand', { configurable: true, value: undefined })
      const v1 = ans((d) => (d.answer = '回答一'))
      const v2 = ans((d) => (d.answer = '回答二'))
      const { rerender } = render(<AskResult v={v1} />)
      fireEvent.click(screen.getByTestId('ask-copy'))
      expect(screen.getByTestId('ask-copy').textContent).toBe('复制失败')

      // 2) navigator.clipboard getter 同步抛 SecurityError：不崩溃，报复制失败
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        get() {
          throw new Error('SecurityError')
        },
      })
      rerender(<AskResult v={v2} />)
      expect(screen.getByTestId('ask-copy').textContent).toBe('复制回答')
      fireEvent.click(screen.getByTestId('ask-copy'))
      expect(screen.getByTestId('ask-copy').textContent).toBe('复制失败')

      // 3) writeText 异步拒绝：报复制失败
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
      })
      rerender(<AskResult v={v1} />)
      await act(async () => {
        fireEvent.click(screen.getByTestId('ask-copy'))
        await Promise.resolve()
      })
      expect(screen.getByTestId('ask-copy').textContent).toBe('复制失败')

      // 4) writeText 成功：显示已复制；切新回答立刻复位
      const writeOk = vi.fn().mockResolvedValue(undefined)
      Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: writeOk } })
      rerender(<AskResult v={v2} />)
      await act(async () => {
        fireEvent.click(screen.getByTestId('ask-copy'))
        await Promise.resolve()
      })
      expect(writeOk).toHaveBeenCalledWith('回答二')
      expect(screen.getByTestId('ask-copy').textContent).toBe('已复制')
      rerender(<AskResult v={v1} />)
      expect(screen.getByTestId('ask-copy').textContent).toBe('复制回答')
    } finally {
      if (origClip) Object.defineProperty(navigator, 'clipboard', origClip)
      else delete (navigator as unknown as Record<string, unknown>).clipboard
      Object.defineProperty(document, 'execCommand', { configurable: true, value: origExec })
    }
  })
})

describe('提问和本机历史', () => {
  it('示例模式：带上代码和日期；隐私拦下的问题原文绝不落盘也不展示（Judge P2-1）', () => {
    render(<AskEvidence code={CODE} name={null} date={DATE} onBack={() => undefined} ask={demoAsk} />)
    expect(screen.getByTestId('ask-sub').textContent).toBe(`${CODE} · ${DATE}`)
    expect((screen.getByTestId('ask-submit') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByTestId('ask-count').textContent).toBe('0/500')
    fireEvent.click(screen.getAllByTestId('ask-quick-btn')[0])
    expect((screen.getByTestId('ask-input') as HTMLTextAreaElement).value).toContain('反方证据')
    expect(screen.getByTestId('ask-count').textContent).not.toBe('0/500')
    fireEvent.click(screen.getByTestId('ask-clear'))
    expect((screen.getByTestId('ask-input') as HTMLTextAreaElement).value).toBe('')
    expect(screen.getByTestId('ask-count').textContent).toBe('0/500')
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '我买了 1000 股 56.78 成本还要拿吗' } })
    fireEvent.click(screen.getByTestId('ask-submit'))
    expect(screen.getByTestId('ask-result').dataset.state).toBe('privacy')
    expect(screen.queryByTestId('ask-answer')).toBeNull()
    const rawSaved = window.localStorage.getItem(HISTORY_KEY) ?? ''
    expect(rawSaved).not.toContain('1000 股')
    expect(rawSaved).not.toContain('56.78')
    expect(rawSaved).not.toContain('成本')
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '最近一期利润怎么样？' } })
    fireEvent.click(screen.getByTestId('ask-submit'))
    expect(screen.getByTestId('ask-sent-user').textContent).toContain(`as_of = ${DATE}`)
    const h = readHistory()
    expect(h.map((r) => r.outcome)).toEqual(['已回答', '隐私拦下'])
    expect(h[0]).toMatchObject({ code: CODE, date: DATE, question: '最近一期利润怎么样？' })
    expect(h[1]).toMatchObject({ code: CODE, date: DATE, question: PRIVACY_HISTORY_REDACTED })
    cleanup()
    render(<AskHistory />)
    expect(text()).not.toContain('1000 股')
    expect(text()).not.toContain('56.78')
    fireEvent.click(screen.getByTestId('ask-history-clear'))
    expect(readHistory()).toEqual([])
    expect(screen.getByTestId('ask-history-empty')).toBeTruthy()
  })

  it('历史只留最近 MAX_HISTORY 条，坏数据当没有', () => {
    for (let i = 0; i < MAX_HISTORY + 5; i++) addHistory({ at: 't', code: CODE, date: DATE, question: `问题 ${i}`, outcome: '已回答' })
    expect(readHistory()).toHaveLength(MAX_HISTORY)
    expect(readHistory()[0].question).toBe(`问题 ${MAX_HISTORY + 4}`)
    window.localStorage.setItem(HISTORY_KEY, '{坏')
    expect(readHistory()).toEqual([])
    render(<AskHistory />)
    expect(screen.getByTestId('ask-history-empty')).toBeTruthy()
  })

  it('从个股详情底部进入问证据，返回回到个股详情；“我”标签里能看到历史', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    fireEvent.click(screen.getByTestId('sub-candidates'))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    const code = screen.getByTestId('stock-code').textContent ?? ''
    fireEvent.click(screen.getByTestId('ask-open'))
    expect(screen.getByTestId('ask-page')).toBeTruthy()
    expect(screen.getByTestId('ask-sub').textContent).toContain(code)
    expect(screen.getByTestId('ask-title').textContent).toContain('示例')
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '有哪些反方证据？' } })
    fireEvent.click(screen.getByTestId('ask-submit'))
    expect(screen.getByTestId('ask-result').dataset.state).toBe('answered')
    fireEvent.click(screen.getByTestId('stock-back'))
    expect(screen.getByTestId('stock-detail')).toBeTruthy()
    fireEvent.click(screen.getByTestId('stock-back'))
    fireEvent.click(within(screen.getByRole('navigation')).getByText('我'))
    expect(within(screen.getByTestId('ask-history')).getAllByTestId('ask-history-row')[0].textContent).toContain('有哪些反方证据？')
  })

  it('从问证据页切底部标签清掉 ask 状态，进入问证据滚回顶部（Judge P3-2）', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    fireEvent.click(screen.getByTestId('sub-candidates'))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    const main = screen.getByTestId('shell-main')
    main.scrollTop = 420
    fireEvent.click(screen.getByTestId('ask-open'))
    expect(screen.getByTestId('ask-page')).toBeTruthy()
    expect(main.scrollTop).toBe(0)
    fireEvent.click(within(screen.getByRole('navigation')).getByText('我'))
    expect(screen.queryByTestId('ask-page')).toBeNull()
    fireEvent.click(within(screen.getByRole('navigation')).getByText('今日'))
    fireEvent.click(screen.getByTestId('sub-candidates'))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    expect(screen.getByTestId('stock-detail')).toBeTruthy()
    expect(screen.queryByTestId('ask-page')).toBeNull()
  })

  it('StockDetail 缺 as_of 回退日期按北京时间而非 UTC（Judge P3-3）', () => {
    const miss = withFile(EXAMPLE.OK, `${P}/research/stock_001950_sz.json`, null)
    let gotDate = ''
    render(
      <StockDetail
        bundle={miss}
        clock={clockOf(miss, '2026-11-25T18:00:00Z')}
        sync={ONLINE}
        localZone={ZONE}
        ticker="001950.SZ"
        onBack={() => undefined}
        onAsk={(d) => (gotDate = d)}
      />,
    )
    fireEvent.click(screen.getByTestId('ask-open'))
    expect(gotDate).toBe('2026-11-26')
  })
})

describe('不碰冻结文件，不联网', () => {
  it('问证据的代码里没有联网、会话、记录器', () => {
    for (const f of ['src/pages/AskEvidence.tsx', 'src/data/assistant.ts', 'src/fixtures/ask.ts']) {
      const s = readFileSync(join(root, f), 'utf8')
      const imports = s.split('\n').filter((l) => l.startsWith('import '))
      expect(imports.join('\n')).not.toMatch(/\/net|session|recorder|gateway/)
      expect(s).not.toMatch(/fetch\(|XMLHttpRequest|WebSocket/)
    }
  })
})
