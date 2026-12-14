import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { execFileSync } from 'node:child_process'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 设计第二轮 · 批次 1 · 界面和文案（规格第 8 节的 W、L、S 各项，加 8.5 的 G8）。
// 令牌和颜色在 tests/d2tokens.test.ts。预登记见 docs/design_r2_batch1_prereg.md 第 4 节。

// 把原生的禁止截图换成可以观察的替身：记下每次要求的是开还是关
const secure = vi.hoisted(() => ({ calls: [] as boolean[], state: 'ok' as SecureState }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean): SecureState => {
    secure.calls.push(sensitive)
    return sensitive ? secure.state : 'ok'
  },
}))

import App from '../src/App'
import { segLabel, segWidths, stackParts } from '../src/components/charts'
import { HIDE_KEY } from '../src/components/money'
import { DISPLAY_REPLACE, FEATURE_NAME, hiddenLabel, shown } from '../src/copy/display'
import { DEADMAN_TEXT, FIXED_STATEMENT } from '../src/copy/words'
import { pairAmounts, parseAmounts } from '../src/data/amounts'
import { parseHoldings } from '../src/data/holdings'
import { SCENARIOS } from '../src/fixtures'
import { exampleAmounts, exampleHoldings } from '../src/fixtures/b5'
import { Holdings, pnlTotal } from '../src/pages/Holdings'
import { compactWan, sumAmounts } from '../src/util/fixed'
import { NOW_OK, P, openCard, pickScenario } from './helpers'
import { IS_SENSITIVE_BASE, cutFn } from './s2guard'
import { APP_TIMEOUT } from './timeouts'

const root = join(__dirname, '..')
const settle = () => act(async () => undefined)
const nav = () => screen.getByRole('navigation')
const tab = (name: string) => fireEvent.click(within(nav()).getByText(name))
const scenario = (label: string) => {
  // 批次 3（3.3）起示例场景在 我 › 设置 › 版本 里，走共用的 pickScenario
  pickScenario(label)
}

/** 全部页面：底部标签、顶栏上的子页（没有就是 null）、页面的测试编号 */
const PAGES: [string, string | null, string][] = [
  ['今日', 'sub-todo', 'today'],
  ['今日', 'sub-candidates', 'candidates'],
  ['持仓', 'sub-paper', 'paper'],
  ['持仓', 'sub-holdings', 'holdings'],
  ['记录', 'sub-log', 'decisions'],
  ['记录', 'sub-reconcile', 'reconcile'],
  ['记分', null, 'scoreboard'],
  ['我', 'me-health', 'health'],
  ['我', 'me-settings', 'settings'],
]
const BATCH1 = ['today', 'candidates', 'paper', 'holdings']

async function go(tabName: string, sub: string | null) {
  tab(tabName)
  if (sub) {
    const el = screen.getByTestId(sub)
    if (el.tagName === 'BUTTON') fireEvent.click(el)
  }
  await settle()
}

/** 在一个场景里把每一页都走一遍。最后再从候选进一次个股详情（有的话） */
async function eachPage(label: string, f: (page: string) => void | Promise<void>) {
  render(<App />)
  if (label !== '正常') scenario(label)
  for (const [t, sub, id] of PAGES) {
    await go(t, sub)
    await f(id)
  }
  await go('今日', 'sub-candidates')
  const first = screen.queryAllByTestId('candidate').find((c) => c.tagName === 'BUTTON')
  if (first) {
    fireEvent.click(first)
    await settle()
    await f('stock-detail')
  }
}

/** 页面上渲染出来的文字：顶栏、正文、底部导航的 textContent，加所有 aria-label。诊断信息区和"电脑上的原话"弹层不算（规格 4.14.2 的例外） */
function renderedText(): string {
  const box = document.body.cloneNode(true) as HTMLElement
  for (const el of Array.from(box.querySelectorAll('[data-diagnostic], [data-raw]'))) el.remove()
  const labels = Array.from(box.querySelectorAll('[aria-label]')).map((e) => e.getAttribute('aria-label'))
  return `${box.textContent ?? ''}\n${labels.join('\n')}`
}

/** 规格 4.14.2 的界面禁词 */
const BANNED = [
  '由字段拼出', '字段', '白名单', 'hr-1', 'hr-2', 'ha-1', '旁路', '开关没有打开', '等权占位', '占位',
  '导出', '后端', 'fixture', '快照', '网关', '哈希', '链头', '主链', '回执', '冻结', 'late',
  '原话照录', '比例版', '死人开关', '使用镜', '空着：', '还没有实现', '没有导出', '电脑没有写原因',
  '机器可读', '一次性任务', '产物',
]
const INTERNAL = /\b[a-z]{1,3}_[a-z0-9]+\b/g
const bannedIn = (text: string) => BANNED.filter((w) => text.includes(w))

const LABELS = SCENARIOS.map((s) => s.label)

beforeEach(() => {
  cleanup()
  secure.calls.length = 0
  secure.state = 'ok'
  window.localStorage.removeItem(HIDE_KEY)
})

// ============================================================================ 8.3 文案
describe('W1：渲染出来的文字里没有界面禁词（每个示例场景、每一页）', () => {
  it.each(LABELS)('%s', async (label) => {
    const seen: string[] = []
    await eachPage(label, (page) => {
      seen.push(page)
      const text = renderedText()
      expect([label, page, bannedIn(text)]).toEqual([label, page, []])
    })
    expect(seen.length).toBeGreaterThanOrEqual(PAGES.length)
    // P3-23：每个场景都渲染整个 App、走遍每一页；“正常”“含个人持仓卡”在并发负载下最长 5.4、4.4 秒（见 tests/timeouts.ts）
  }, APP_TIMEOUT)

  it('眼睛隐藏金额之后也一样', async () => {
    render(<App />)
    scenario('含持仓金额')
    await go('持仓', 'sub-holdings')
    fireEvent.click(screen.getByTestId('amounts-eye'))
    expect(bannedIn(renderedText())).toEqual([])
    await go('今日', 'sub-todo')
    expect(bannedIn(renderedText())).toEqual([])
  })

  it('弹层打开时也一样（说明类弹层；"电脑上的原话"是例外，并且只出现在标了 data-raw 的弹层里）', async () => {
    render(<App />)
    for (const [t, sub, open] of [
      ['今日', 'sub-candidates', 'candidates-info'],
      ['持仓', 'sub-paper', 'paper-info'],
      ['记录', 'sub-reconcile', 'reconcile-info'],
    ] as const) {
      await go(t, sub)
      fireEvent.click(screen.getByTestId(open))
      expect(screen.getByRole('dialog')).toBeTruthy()
      expect([open, bannedIn(renderedText())]).toEqual([open, []])
      fireEvent.click(screen.getByTestId('sheet-ok'))
    }
    // 系统状态弹层
    fireEvent.click(screen.getByTestId('status-btn'))
    expect(screen.getByTestId('status-sheet').textContent).toContain('当天定稿')
    expect(bannedIn(renderedText())).toEqual([])
    fireEvent.click(screen.getByTestId('sheet-ok'))
    // D21："不需要你做"里没有目的页的行点开的弹层、决策日志的"详情"弹层：都不是原话，不许标 data-raw，照样扫
    await go('今日', 'sub-todo')
    const noAction = (Array.from(screen.getByTestId('no-action').children) as HTMLElement[]).filter((r) => !r.textContent!.startsWith('盘前候选'))
    expect(noAction.length).toBeGreaterThanOrEqual(2)
    for (const r of noAction) {
      fireEvent.click(r)
      expect([r.textContent, screen.getByRole('dialog').getAttribute('data-raw'), bannedIn(renderedText())]).toEqual([r.textContent, null, []])
      fireEvent.click(screen.getByTestId('sheet-ok'))
    }
    await go('记录', 'sub-log')
    let details = 0
    for (const day of screen.getAllByTestId('decision-day')) {
      // 批次 3（3.1）：有记录的日子直接列出时间线，不用再点开
      for (const it of within(day).queryAllByTestId('decision-item')) {
        fireEvent.click(within(it).getByTestId('decision-detail'))
        expect([screen.getByTestId('decision-detail-sheet').getAttribute('data-raw'), bannedIn(renderedText())]).toEqual([null, []])
        fireEvent.click(screen.getByTestId('sheet-ok'))
        details++
      }
    }
    expect(details).toBeGreaterThan(0)
    // 原话弹层：有禁词是允许的，但它必须标着 data-raw
    await go('记分', null)
    fireEvent.click(screen.getByTestId('not-available-row'))
    const raw = screen.getByRole('dialog')
    expect(raw.getAttribute('data-raw')).toBe('1')
    expect(bannedIn(raw.textContent ?? '').length).toBeGreaterThan(0)
  })

  it('内部名（f_a 这类）：只出现在个股详情的子项名里（Q4：对照表缺的照原名显示，记为未完成）', async () => {
    // 对照表现在是空的：后端还没有给特征名清单。这条用例把"未完成"钉住：表补齐之后这里要跟着改成 0 处
    expect(Object.keys(FEATURE_NAME)).toHaveLength(0)
    let inDetail = 0
    await eachPage('正常', (page) => {
      const box = document.body.cloneNode(true) as HTMLElement
      for (const el of Array.from(box.querySelectorAll('[data-diagnostic], [data-raw], [data-testid="drivers"]'))) el.remove()
      const labels = Array.from(box.querySelectorAll('[aria-label]')).map((e) => e.getAttribute('aria-label'))
      expect([page, `${box.textContent}\n${labels.join('\n')}`.match(INTERNAL)]).toEqual([page, null])
      if (page === 'stock-detail') inDetail = (screen.getByTestId('stock-detail').textContent ?? '').match(INTERNAL)?.length ?? 0
    })
    expect(inDetail).toBeGreaterThan(0)
  })
})

describe('W3、W4、W5、W7、W8', () => {
  it('W3：批次 1 的四页，常驻的说明句最多一句、不超过 30 个汉字', async () => {
    for (const label of ['正常', '含持仓金额']) {
      cleanup()
      await eachPage(label, (page) => {
        if (!BATCH1.includes(page)) return
        const el = screen.getByTestId(page)
        const lines = Array.from(el.querySelectorAll('.text-sub, .text-faint'))
          .filter((e) => !e.closest('[role="dialog"], details, [data-banner], [data-testid="card-reason"], [data-testid="page-foot"], [data-testid="fixed-statement"], [data-testid="today-card"], button'))
          // 只数叶子上的句子，不把容器和它里面的字数两遍
          .filter((e) => !e.querySelector('.text-sub, .text-faint'))
          .map((e) => (e.textContent ?? '').trim())
          .filter((t) => (t.match(/[一-鿿]/g) ?? []).length >= 12)
        expect([label, page, lines.length <= 1, lines]).toEqual([label, page, true, lines])
        for (const t of lines) expect([t, (t.match(/[一-鿿]/g) ?? []).length <= 30]).toEqual([t, true])
      })
    }
  })

  // W4 按示例场景拆开（Judge P3-13）：原来一条用例走完全部场景要 2 秒左右，机器忙时超过 5 秒的默认超时；
  // 超时后没停下的循环还会接着渲染、清理页面，把紧接着的 W5 也带坏。拆开后每条约 0.1 秒，断言一条不少
  it.each(LABELS)('W4：没实现的不占位（%s）', async (label) => {
    await eachPage(label, (page) => {
      // 唯一的例外：设置页原样引用了"没收到数据"那条通知的文案（通知的三句不许改，settings.test.tsx 要求页面上逐字引用），里面有"还没有"
      const text = renderedText().split(DEADMAN_TEXT).join('')
      for (const w of ['还没有', '没有实现', '暂未', '敬请期待']) expect([label, page, w, text.includes(w)]).toEqual([label, page, w, false])
    })
  })

  it('W4：今日页的"复盘"子页（C14 做出来了才加回）；决策日志没有"过程乘结果"', async () => {
    render(<App />)
    // 规格原则 5"做出来再加"：C14 做出来了，今日页有"复盘"子页；决策日志没有"过程乘结果"
    expect(screen.getByTestId('sub-review')).toBeTruthy()
    expect(screen.getByTestId('topbar').textContent).toBe('待办候选复盘')
    await go('记录', 'sub-log')
    expect(screen.getByTestId('decisions').textContent).not.toContain('过程乘结果')
    expect(screen.queryByTestId('decision-summary')).toBeNull()
    expect(screen.queryByTestId('decision-summary-note')).toBeNull()
  })

  it('W5：固定声明在候选、个股详情、记分牌各恰好出现一次，与原文逐字相同；不再是蓝底强调块', async () => {
    const seen: string[] = []
    await eachPage('正常', (page) => {
      const n = (document.body.textContent ?? '').split(FIXED_STATEMENT).length - 1
      if (['candidates', 'stock-detail', 'scoreboard'].includes(page)) {
        seen.push(page)
        expect([page, n]).toEqual([page, 1])
        const el = screen.getByTestId('fixed-statement')
        expect(el.textContent).toBe(FIXED_STATEMENT)
        expect(el.className).toContain('text-t5')
        expect(el.className).toContain('text-sub')
        expect(el.className).not.toMatch(/\bbg-/)
      } else if (page !== 'settings') {
        expect([page, n]).toEqual([page, 0])
      }
    })
    expect(seen.sort()).toEqual(['candidates', 'scoreboard', 'stock-detail'])
  })

  it('W7：日期写成"11-25 周三"，没有"（周X）"', async () => {
    for (const label of ['正常', '陈旧（电脑标的）', '失败']) {
      cleanup()
      await eachPage(label, (page) => {
        expect([label, page, /（周[一二三四五六日]）/.test(renderedText())]).toEqual([label, page, false])
      })
    }
    cleanup()
    render(<App />)
    expect(screen.getByTestId('today-top').textContent).toMatch(/决策日 \d{2}-\d{2} 周[一二三四五六日]/)
  })

  it('W8：每个股票代码都带交易所后缀，同一个元素或紧挨着的前一个元素里有名称；页面不自己补后缀', async () => {
    for (const label of ['正常', '含个人持仓卡', '含持仓金额']) {
      cleanup()
      await eachPage(label, (page) => {
        const text = (screen.getByRole('main').textContent ?? '') + (screen.getByTestId('topbar').textContent ?? '')
        // 不带后缀的六位数字代码不出现（示例代码的号段：605、001、301、688）
        expect([label, page, text.match(/(?<![\d.])(605|001|301|688)\d{3}(?!\.(SH|SZ|BJ))(?![\d])/)]).toEqual([label, page, null])
        for (const el of screen.queryAllByTestId('stock-name')) {
          const kids = Array.from(el.children).map((c) => c.textContent ?? '')
          // 名称在前，代码在后
          expect(kids[0]).toMatch(/^示例/)
          expect(kids[1]).toMatch(/\d{6}\.(SH|SZ|BJ)/)
        }
        for (const row of screen.queryAllByTestId('holding-row')) {
          expect(within(row).getByTestId('holding-name').textContent).toMatch(/^示例/)
          expect(within(row).getByTestId('holding-code').textContent).toMatch(/^\d{6}\.(SH|SZ|BJ)$/)
        }
      })
    }
  })

  it('W8：今日卡和记录弹层里一律"名称（代码.后缀）"', () => {
    render(<App />)
    const card = screen.getAllByTestId('today-card').find((c) => c.dataset.merged === '0')!
    expect(within(card).getByTestId('card-title').textContent).toMatch(/示例\d+（\d{6}\.(SH|SZ|BJ)）/)
    openCard(card)
    fireEvent.click(within(card).getByText('照做'))
    expect(screen.getByTestId('sheet-title').textContent).toMatch(/^示例\d+（\d{6}\.(SH|SZ|BJ)） · /)
  })

  it('4.14.3 的显示替换表：只换表里的片段，表里没有的句子原样显示', () => {
    expect(shown('四维合成分靠前（由字段拼出）')).toBe('四项评分合起来排在前面')
    expect(shown('等权占位，未经验证')).toBe('未经验证')
    expect(hiddenLabel('实时冻结')).toBe(true)
    expect(hiddenLabel('陈旧（截至 2026-11-20）')).toBe(true)
    expect(hiddenLabel('晚到')).toBe(false)
    expect(shown('今天不是调仓日，纸面账户没有委托')).toBe('今天不是调仓日，纸面账户没有委托')
    expect(shown(null)).toBeNull()
    expect(DISPLAY_REPLACE.length).toBeGreaterThanOrEqual(3)
    // 这张表只被页面组件引用：进摘要、进账本、进请求的模块都不引用它
    for (const f of ['src/data/recorder.ts', 'src/app/session.ts', 'src/net/client.ts', 'src/net/sign.ts', 'src/net/sync.ts', 'src/contract/privacy.ts', 'src/data/amounts.ts', 'src/data/gateway.ts']) {
      expect([f, readFileSync(join(root, f), 'utf8').includes('copy/display')]).toEqual([f, false])
    }
  })
})

// ============================================================================ 8.4 版式和触控
describe('L1、L3、L4、L8、L9', () => {
  it('L1：每一页的 button、summary 都有不小于 44 的最小高度；图标按钮和文字按钮同时有最小宽度', async () => {
    for (const label of ['正常', '含持仓金额', '陈旧（电脑标的）', '失败']) {
      cleanup()
      await eachPage(label, (page) => {
        for (const el of Array.from(document.body.querySelectorAll('button, summary'))) {
          const cls = el.getAttribute('class') ?? ''
          const who = `${label}/${page}/${el.getAttribute('data-testid') ?? el.textContent?.slice(0, 8)}`
          expect([who, /(^|\s)min-h-(11|12|14|\[(5[2-9]|[6-9]\d)px\])(\s|$)/.test(cls)]).toEqual([who, true])
          const kind = el.getAttribute('data-btn')
          if (kind === 'icon' || kind === 'text' || kind === 'secondary') expect([who, /(^|\s)min-w-11(\s|$)/.test(cls)]).toEqual([who, true])
          if (kind === 'primary') expect([who, cls.includes('min-w-[84px]')]).toEqual([who, true])
        }
      })
    }
  })

  it('L1：底部导航每项不小于 48 高；顶栏的标题和状态按钮不小于 44×44', () => {
    render(<App />)
    for (const b of within(nav()).getAllByRole('button')) expect(b.className).toContain('min-h-12')
    for (const el of Array.from(screen.getByTestId('topbar').querySelectorAll('h1, button'))) {
      expect(el.className).toContain('min-h-11')
      expect(el.className).toContain('min-w-11')
    }
  })

  it('L1（Judge P3-4）：C14 复盘归因、C15 实验（含详情）、C16 擂台、C17 问证据的 button 与 summary 满足 44 触控尺寸', async () => {
    const check = (where: string) => {
      for (const el of Array.from(document.body.querySelectorAll('button, summary'))) {
        const cls = el.getAttribute('class') ?? ''
        const who = `${where}/${el.getAttribute('data-testid') ?? el.textContent?.slice(0, 8)}`
        expect([who, /(^|\s)min-h-(11|12|14|\[(5[2-9]|[6-9]\d)px\])(\s|$)/.test(cls)]).toEqual([who, true])
      }
    }
    render(<App />)
    scenario('复盘（含归因示例）')
    await go('今日', 'sub-review')
    check('review-attr')
    await go('记分', 'sub-experiments')
    check('experiments-list')
    fireEvent.click(screen.getAllByTestId('ex-row')[0])
    await settle()
    expect(screen.getByTestId('ex-back').className).toContain('min-w-11')
    check('experiments-detail')
    await go('记分', 'sub-arena')
    check('arena')
    await go('今日', 'sub-candidates')
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    await settle()
    fireEvent.click(screen.getByTestId('ask-open'))
    await settle()
    fireEvent.change(screen.getByTestId('ask-input'), { target: { value: '有哪些反方证据？' } })
    fireEvent.click(screen.getByTestId('ask-submit'))
    await settle()
    check('ask-evidence')
  })

  it('L3：实心按钮：今日页 = 没记过的待决定卡数；其余页是 0；记录弹层里恰好 1 个', async () => {
    for (const label of ['正常', '含持仓金额', '陈旧（电脑标的）', '失败', '机器离线', '空']) {
      cleanup()
      await eachPage(label, (page) => {
        const n = document.body.querySelectorAll('[data-btn="primary"]').length
        const filled = Array.from(document.body.querySelectorAll('button')).filter((b) => /(^|\s)bg-accent(\s|$)/.test(b.className)).length
        // 没有不经过 Button 组件的实心按钮
        expect([label, page, filled]).toEqual([label, page, n])
        if (page === 'today') expect([label, page, n]).toEqual([label, page, screen.queryAllByTestId('card-record').length])
        else expect([label, page, n]).toEqual([label, page, 0])
      })
    }
    cleanup()
    render(<App />)
    expect(document.body.querySelectorAll('[data-btn="primary"]')).toHaveLength(3)
    const card = screen.getAllByTestId('today-card')[1]
    openCard(card)
    // 展开的这张卡不再有实心按钮
    expect(card.querySelectorAll('[data-btn="primary"]')).toHaveLength(0)
    fireEvent.click(within(card).getByText('照做'))
    const sheet = screen.getByTestId('record-sheet')
    expect(sheet.querySelectorAll('[data-btn="primary"]')).toHaveLength(1)
    expect(within(sheet).getByTestId('sheet-commit').textContent).toBe('提交')
  })

  it('L4：每页 t1 字号最多 2 处', async () => {
    for (const label of ['正常', '含持仓金额', '陈旧（电脑标的）', '已过结果可见', '失败']) {
      cleanup()
      await eachPage(label, (page) => {
        const n = document.body.querySelectorAll('.text-t1').length
        // 记分牌和对账这一批没有重做版式；它们各自的大数字也不超过 2 处
        expect([label, page, n <= 2]).toEqual([label, page, true])
      })
    }
    cleanup()
    render(<App />)
    // 今日页恰好两处：倒计时和待决定条数
    expect(Array.from(document.body.querySelectorAll('.text-t1')).map((e) => e.textContent)).toEqual(['3 小时 12 分', '3'])
  })

  it('L8：每页恰好一个顶栏；没有示例条；一级页没有标题下面的分段控件', async () => {
    for (const label of ['正常', '失败']) {
      cleanup()
      await eachPage(label, (page) => {
        expect([page, screen.getAllByTestId('topbar').length]).toEqual([page, 1])
        for (const id of ['fixture-bar', 'example-chip', 'fixture-text']) expect([page, id, screen.queryByTestId(id)]).toEqual([page, id, null])
        // 页面之间的切换不再用 aria-pressed 的分段按钮
        expect([page, screen.getByRole('main').querySelectorAll('[data-testid^="sub-"], [data-testid^="me-"][aria-pressed]').length]).toEqual([page, 0])
        expect(screen.getByTestId('topbar').querySelectorAll('[aria-pressed]')).toHaveLength(0)
        // 顶栏不为"示例"留位置（个股详情的名称旁边有"示例"标签，那是代码的标签，不是页头）
        if (page !== 'stock-detail') expect(screen.getByTestId('topbar').textContent).not.toContain('示例')
      })
    }
  })

  it('L8：顶栏标题并排，当前页是 h1 加 aria-current；导航改名只改显示文字，标签 id 不变', async () => {
    render(<App />)
    expect(within(nav()).getAllByRole('button').map((b) => [b.getAttribute('data-tab'), b.textContent])).toEqual([
      ['today', '今日'],
      ['ledger', '持仓'],
      ['decisions', '记录'],
      ['judge', '记分'],
      ['me', '我'],
    ])
    const want: Record<string, string> = { 今日: '待办候选复盘', 持仓: '纸面我的持仓', 记录: '决策日志对账', 记分: '记分牌实验擂台', 我: '系统健康设置' }
    for (const [t, text] of Object.entries(want)) {
      tab(t)
      await settle()
      const bar = screen.getByTestId('topbar')
      expect(Array.from(bar.querySelectorAll('h1, button:not([data-testid="status-btn"])')).map((e) => e.textContent).join('')).toBe(text)
      expect(bar.querySelectorAll('h1[aria-current="page"]')).toHaveLength(1)
    }
  })

  it('L9：每页至多一条横幅；正常场景 0 条', { timeout: APP_TIMEOUT }, async () => {
    for (const label of LABELS) {
      cleanup()
      await eachPage(label, (page) => {
        const n = document.body.querySelectorAll('[data-banner]').length
        expect([label, page, n <= 1]).toEqual([label, page, true])
        if (label === '正常' || label === '含持仓金额') expect([label, page, n]).toEqual([label, page, 0])
      })
    }
  })
})

// ============================================================================ 8.5 G8
describe('G8：持仓构成条', () => {
  const RATIO = exampleHoldings(P, NOW_OK)
  const doc = () => {
    const p = parseHoldings(RATIO)
    if (!p.ok) throw new Error(p.reason)
    return p.doc
  }
  /** 测试环境不做布局：注入整条的宽度，和一个按字数估宽的函数（汉字 13，其余 7） */
  const measure = (t: string) => Array.from(t).reduce((a, ch) => a + (/[一-鿿]/.test(ch) ? 13 : 7), 0)

  it('分段数、宽度比例、2px 的缝、段内文字"先量再写"、色块与段同色、读屏只读占比', () => {
    render(<Holdings secure="ok" doc={doc()} view={{ kind: 'ok' }} barWidth={348} measure={measure} />)
    const bar = screen.getByTestId('holdings-stack')
    const segs = Array.from(bar.querySelectorAll('[data-seg]')) as HTMLElement[]
    const rows = doc().data!.page.holdings.filter((r) => r.weight_pct !== null)
    expect(segs).toHaveLength(Math.min(rows.length, 4) + (rows.length > 4 ? 1 : 0))
    expect(bar.className).toContain('gap-0.5')
    expect(bar.className).toContain('h-7')
    expect(bar.getAttribute('role')).toBe('img')
    const total = Number(bar.dataset.total)
    const widths = segWidths(segs.map((s) => Number(s.dataset.value)), total, 348)
    segs.forEach((s, i) => {
      // 宽度按占比：flex-grow 就是占比；注入宽度后算出的像素宽也按占比（容差 0.5%）
      expect(s.style.flexGrow).toBe(String(s.dataset.value))
      expect(Math.abs(Number(s.dataset.width) / (348 - 2 * (segs.length + (bar.querySelector('[data-seg-rest]') ? 1 : 0) - 1)) - Number(s.dataset.value) / total)).toBeLessThan(0.005)
      // 有文字的段：文字宽 + 16 ≤ 段宽；没有省略号
      const text = s.textContent ?? ''
      if (text) expect(measure(text) + 16).toBeLessThanOrEqual(widths[i])
      expect(text).not.toContain('…')
      expect(s.className).not.toContain('truncate')
      // 段内文字用配好的 on-s* 色，不用系列色当文字色
      expect(s.className).toMatch(/text-on-s(\d|-neutral)/)
    })
    // 色块与同一只的段同色
    for (const row of screen.getAllByTestId('holding-row')) {
      const seg = segs.find((s) => s.dataset.key === row.dataset.ticker)
      const sw = within(row).queryByTestId('swatch')
      if (seg) expect(sw!.dataset.cls).toBe(seg.dataset.cls)
      else expect(within(row).getByTestId('swatch-none')).toBeTruthy()
    }
    const label = bar.getAttribute('aria-label')!
    expect(label).toMatch(/^持仓构成：示例甲 46\.2%，示例乙 38\.5%$/)
  })

  it('段内文字的三档：写得下"名称 占比"就写全；只放得下名称就只写名称；再窄就不写', () => {
    expect(segLabel('示例甲', '45.0%', 200, measure)).toBe('示例甲 45.0%')
    expect(segLabel('示例甲', '45.0%', measure('示例甲') + 16, measure)).toBe('示例甲')
    expect(segLabel('示例甲', '45.0%', measure('示例甲') + 15, measure)).toBeNull()
  })

  it('多于 4 只：前 4 只各一色，第 5 只起并成"其余 N 只"用中性灰；合计不到 100% 时右端留空，不拉伸', () => {
    const parts = stackParts([50, 20, 10, 8, 4, 2].map((v, i) => ({ key: `k${i}`, label: `示例${i}`, value: v })))
    expect(parts.map((p) => p.cls)).toEqual(['bg-s1', 'bg-s2', 'bg-s3', 'bg-s4', 'bg-s-neutral'])
    expect(parts[4].label).toBe('其余 2 只')
    expect(segWidths([46.2, 38.5], 100, 348).reduce((a, x) => a + x, 0)).toBeLessThan(348 * 0.85)
  })
})

// ============================================================================ 8.6 安全和交互红线
describe('S2：isSensitive 的函数体与基线逐字相同', () => {
  const BODY = IS_SENSITIVE_BASE
  // 先把换行统一成 LF 再截取（tests/s2guard.ts；Judge P2-2）
  const cut = (src: string) => cutFn(src, 'export function isSensitive(')
  const now = readFileSync(join(root, 'src', 'App.tsx'), 'utf8')

  it('和抄在这里的基线（69040af）一字不差', () => {
    expect(cut(now)).toBe(BODY)
  })

  it('和 git 里 69040af 的那一版一字不差（仓库里有这个提交时）', () => {
    let base: string
    try {
      base = execFileSync('git', ['show', '69040af:mobile/src/App.tsx'], { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })
    } catch {
      return
    }
    expect(cut(now)).toBe(cut(base))
    // 调用关系不变：同一个 sensitive 交给禁截图和解锁门；个股详情看从哪里进来
    // C18（预登记 docs/c18_live_wiring_prereg.md）：isSensitive 函数体逐字不变，仅在 Shell 调用点把复盘页存在站长归因时纳入 todayHasPersonal
    const nowLf = now.replace(/\r\n/g, '\n')
    expect(nowLf).toContain(
      "const sensitive = stock !== null ? stockPersonal : isSensitive(tab, ledgerSub, (model.hasPersonal || todayAmountShown) && todaySub === 'todo' || (todaySub === 'review' && reviewAttr !== null), decSub)",
    )
    for (const line of [
      'const secure = useSecureScreen(sensitive)',
      'const { unlock, retry } = useUnlock(sensitive, unlocker)',
      "const gate: SecureState = secure !== 'ok' ? secure : unlock.state",
    ]) {
      expect([line, base.replace(/\r\n/g, '\n').includes(line), nowLf.includes(line)]).toEqual([line, true, true])
    }
  })

  it('S1：未在 C18 预登记中解冻的文件继续和客户端 c78aa62 逐字一致', () => {
    let out: string
    try {
      // 合入客户端 c78aa62 之后（主控 11-20）：除 D23（contract/types.ts、validate.ts）和 C18 预登记（docs/c18_live_wiring_prereg.md）
      // 明确批准解冻的 src/net/client.ts、src/app/session.ts、src/data/recorder.ts 外，其余所有 S1 冻结路径继续与 c78aa62 零差异
      out = execFileSync(
        'git',
        [
          'diff',
          '--stat',
          'c78aa62',
          '--',
          'src/contract',
          ':(exclude)src/contract/types.ts',
          ':(exclude)src/contract/validate.ts',
          'src/net',
          ':(exclude)src/net/client.ts',
          'src/native',
          'src/platform',
          'src/data/amounts.ts',
        ],
        { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] },
      )
    } catch {
      return
    }
    expect(out.trim()).toBe('')
  })
})

describe('S5：记录流程三个选项等大、没有默认项', () => {
  it('恰好三个；同一组类名；都是次按钮；无 autofocus、无 aria-pressed；展开后焦点不在其中任何一个上；三等分', () => {
    render(<App />)
    for (const card of screen.getAllByTestId('today-card')) {
      const entry = within(card).getByTestId('card-record')
      entry.focus()
      fireEvent.click(entry)
      const group = within(card).getByTestId('card-choices')
      const btns = within(group).getAllByRole('button')
      expect(btns.map((b) => b.textContent)).toEqual(['照做', '不照做', '部分照做'])
      expect(new Set(btns.map((b) => b.className)).size).toBe(1)
      expect(new Set(btns.map((b) => b.getAttribute('data-btn')))).toEqual(new Set(['secondary']))
      for (const b of btns) {
        expect(b.hasAttribute('autofocus')).toBe(false)
        expect(b.hasAttribute('aria-pressed')).toBe(false)
        expect(b.hasAttribute('aria-selected')).toBe(false)
        expect((b as HTMLButtonElement).disabled).toBe(false)
        expect(document.activeElement).not.toBe(b)
        // 三等分：同一个三列栅格里各占一格、撑满
        expect(b.className).toContain('w-full')
        expect(b.className).toContain('min-h-11')
        expect(b.parentElement).toBe(group)
        // 没有哪个是实心的
        expect(b.className).not.toMatch(/(^|\s)bg-accent(\s|$)/)
      }
      expect(group.className).toContain('grid-cols-3')
      expect(group.children).toHaveLength(3)
      fireEvent.click(within(card).getByTestId('card-collapse'))
    }
  })

  it('弹层里的补充项（比例、证伪条件、信心）也都没有默认值', () => {
    render(<App />)
    const card = screen.getAllByTestId('today-card')[1]
    openCard(card)
    fireEvent.click(within(card).getByText('部分照做'))
    const sheet = screen.getByTestId('record-sheet')
    const chips = Array.from(sheet.querySelectorAll('[aria-pressed]'))
    expect(chips.length).toBe(3 + 4 + 3)
    for (const c of chips) expect(c.getAttribute('aria-pressed')).toBe('false')
    for (const b of Array.from(sheet.querySelectorAll('button'))) expect(b.hasAttribute('autofocus')).toBe(false)
    // 没选比例之前不能提交
    expect((within(sheet).getByTestId('sheet-commit') as HTMLButtonElement).disabled).toBe(true)
    expect(within(sheet).getByText('撤回').getAttribute('data-btn')).toBe('secondary')
  })
})

describe('S6、S7、S8、S13：陈旧、失败、离线', () => {
  it('S6 陈旧：横幅 1 条写明是哪天的、今天该看到哪天、现在记录会标为补记；卡片有左边线、没有"陈旧"字样、不调透明度', async () => {
    render(<App />)
    scenario('陈旧（电脑标的）')
    await go('今日', 'sub-todo')
    const banners = Array.from(document.body.querySelectorAll('[data-banner]'))
    expect(banners).toHaveLength(1)
    expect(banners[0].textContent).toContain('这是 11-20 的内容，不是今天的')
    expect(banners[0].textContent).toContain('今天应该看到 11-23。现在记录会标为补记。')
    const cards = screen.getAllByTestId('today-card')
    expect(cards.length).toBeGreaterThan(0)
    for (const c of cards) {
      expect(c.dataset.stale).toBe('1')
      expect(c.className).toContain('border-warn-mark')
      expect(c.textContent).not.toContain('陈旧')
      for (const el of [c, ...Array.from(c.querySelectorAll('*'))]) expect(el.getAttribute('class') ?? '').not.toMatch(/opacity-/)
      // 这份示例里卡片都已过截止：入口是"补记"，可点，并写明不计入主指标
      const r = within(c).getByTestId('card-record') as HTMLButtonElement
      expect([r.textContent, r.disabled]).toEqual(['补记', false])
      expect(within(c).getByTestId('late-note').textContent).toBe('已过截止，补记不计入主指标')
    }
    // 概览卡：不是 t1 的倒计时，而是"等待今天的数据"
    expect(screen.getByTestId('today-countdown').textContent).toContain('等待今天的数据')
    expect(screen.getByTestId('today-countdown').querySelector('.text-t1')).toBeNull()
  })

  it('S6 陈旧但没过截止（电脑关机几天、手机判出来的）：按钮禁用，写"数据未更新"，点不开，没有三个灰按钮的死路', async () => {
    // "陈旧（电脑关机）"场景里 recordable.can 仍是 true 的卡走这条路；没有这种卡时这条用例不能空过
    render(<App />)
    scenario('陈旧（电脑关机）')
    await go('今日', 'sub-todo')
    const all = screen.getAllByTestId('card-record') as HTMLButtonElement[]
    expect(all.length).toBeGreaterThan(0)
    for (const r of all) {
      expect(['补记', '数据未更新']).toContain(r.textContent)
      expect(r.disabled).toBe(r.textContent === '数据未更新')
      if (r.disabled) {
        fireEvent.click(r)
        expect(screen.queryByTestId('card-choices')).toBeNull()
      }
    }
    expect(document.body.querySelectorAll('[data-banner]')).toHaveLength(1)
  })

  it('S7 失败：没有任何待决定卡、没有旧日期的内容、没有实心按钮；横幅是描边不反白；下半屏有入口', async () => {
    render(<App />)
    scenario('失败')
    await go('今日', 'sub-todo')
    const page = screen.getByTestId('today')
    expect(page.dataset.view).toBe('failed')
    expect(screen.queryAllByTestId('today-card')).toHaveLength(0)
    expect(screen.queryByTestId('today-top')).toBeNull()
    expect(document.body.querySelectorAll('[data-btn="primary"]')).toHaveLength(0)
    expect(page.textContent).not.toContain('纸面调仓')
    expect(page.textContent).not.toMatch(/示例\d/)
    const b = document.body.querySelectorAll('[data-banner]')
    expect(b).toHaveLength(1)
    expect(b[0].getAttribute('data-banner')).toBe('err')
    expect(b[0].className).toContain('border-err')
    expect(b[0].className).toContain('bg-surface')
    expect(b[0].textContent).toContain('11-23 的数据没有生成')
    expect(b[0].textContent).toContain('今天没有可记录的内容，也不显示旧内容。需要在电脑上重新运行。')
    // 电脑的原话只在弹层里
    expect(page.textContent).not.toContain('FAILED')
    fireEvent.click(screen.getByTestId('error-raw'))
    expect(screen.getByRole('dialog').textContent).toContain('FAILED')
    fireEvent.click(screen.getByTestId('sheet-ok'))
    expect(within(screen.getByTestId('today-links')).getAllByRole('button').map((x) => x.textContent)).toEqual(['系统健康', '我的持仓', '纸面'])
  })

  it('S8 离线：横幅 1 条；内容照常；记录后是"已保存，待提交"，不含"已记录"', async () => {
    vi.useFakeTimers()
    try {
      render(<App />)
      scenario('机器离线')
      tab('今日')
      const b = document.body.querySelectorAll('[data-banner]')
      expect(b).toHaveLength(1)
      expect(b[0].textContent).toContain('离线')
      expect(b[0].textContent).toContain('现在可以先记，联网后自动提交。')
      const card = screen.getAllByTestId('today-card')[1]
      openCard(card)
      fireEvent.click(within(card).getByText('照做'))
      expect(screen.getByTestId('sheet-offline').textContent).toContain('联网后自动提交')
      await act(async () => {
        fireEvent.click(screen.getByTestId('sheet-commit'))
        await vi.advanceTimersByTimeAsync(50)
      })
      const r = within(card).getByTestId('receipt')
      expect(r.dataset.state).toBe('queued')
      expect(r.textContent).toContain('已保存，待提交')
      expect(card.textContent).not.toContain('已记录')
    } finally {
      vi.useRealTimers()
    }
  })

  it('S13：状态按钮的读屏标签和图标形状，正常、陈旧、离线、失败各不相同', async () => {
    const got: Record<string, [string | null, string | null]> = {}
    for (const label of ['正常', '陈旧（电脑标的）', '机器离线', '失败']) {
      cleanup()
      render(<App />)
      if (label !== '正常') scenario(label)
      tab('今日')
      await settle()
      const b = screen.getByTestId('status-btn')
      got[label] = [b.getAttribute('aria-label'), b.querySelector('[data-icon]')!.getAttribute('data-icon')]
    }
    expect(got).toEqual({
      正常: ['系统状态：正常', 'dot'],
      '陈旧（电脑标的）': ['系统状态：数据不是今天的', 'alert'],
      机器离线: ['系统状态：离线', 'offline'],
      失败: ['系统状态：昨夜数据更新失败', 'cross'],
    })
  })

  it('三样一起表达：异常时顶栏图标、横幅、受影响的元素同时出现；别的页只有图标和横幅，内容照常', async () => {
    render(<App />)
    scenario('陈旧（电脑标的）')
    await go('今日', 'sub-candidates')
    expect(screen.getByTestId('status-btn').getAttribute('data-status')).toBe('stale')
    expect(document.body.querySelectorAll('[data-banner="warn"]')).toHaveLength(1)
    expect(screen.getAllByTestId('candidate').length).toBeGreaterThan(0)
  })
})

describe('S9、S11：金额', () => {
  const RATIO = exampleHoldings(P, NOW_OK)
  const A = parseAmounts(exampleAmounts(RATIO, NOW_OK))
  const R = parseHoldings(RATIO)
  if (!A.ok || !R.ok) throw new Error('示例金额没有通过核对')
  const paired = pairAmounts(R.doc, A.doc)
  if (!paired.ok) throw new Error(paired.reason)
  const rows = paired.paired.rows
  const total = pnlTotal(rows)!
  /** 每个示例金额的几种写法：原样、带千分位、整数部分；再加客户端算出来的盈亏合计和百分比 */
  const needles = (): string[] => {
    const vals = [paired.paired.total, total.pnl, ...rows.flatMap((r) => [r.market_value, r.cost, r.unrealized_pnl])].filter((x): x is string => x !== null && x !== '0.00')
    const out = new Set<string>()
    for (const v of vals) {
      const abs = v.replace('-', '')
      const int = abs.split('.')[0]
      out.add(abs)
      out.add(abs.replace(/\B(?=(\d{3})+(?!\d))/g, ','))
      if (int.length >= 4) {
        out.add(int)
        out.add(int.replace(/\B(?=(\d{3})+(?!\d))/g, ','))
      }
    }
    return [...out]
  }

  it('S9：眼睛隐藏后，持仓页和今日页的整页 HTML 里没有任何示例金额；没有盈亏百分比；构成条只读占比；页面仍要求禁截图', async () => {
    render(<App />)
    scenario('含持仓金额')
    await go('持仓', 'sub-holdings')
    // 先确认没隐藏时这些金额确实在页面上（否则下面的"查不到"是空过）
    const before = document.body.outerHTML
    expect(needles().filter((n) => before.includes(n)).length).toBeGreaterThan(5)
    expect(screen.getAllByTestId('amount-pct').length).toBeGreaterThan(0)
    expect(secure.calls[secure.calls.length - 1]).toBe(true)

    fireEvent.click(screen.getByTestId('amounts-eye'))
    await settle()
    const eye = screen.getByTestId('amounts-eye')
    expect(eye.getAttribute('aria-pressed')).toBe('true')
    expect(eye.getAttribute('aria-label')).toBe('显示金额')
    let html = document.body.outerHTML
    expect(needles().filter((n) => html.includes(n))).toEqual([])
    expect(screen.queryAllByTestId('amount-pct')).toHaveLength(0)
    expect(screen.queryByTestId('pnl-total-pct')).toBeNull()
    expect(html).not.toMatch(/[+−]\d+\.\d{2}%/)
    for (const m of screen.getAllByTestId(/^(amount-(total|mv|cost|pnl)|pnl-total-value)$/)) {
      expect(['****', '—']).toContain(m.textContent)
      if (m.textContent === '****') expect(m.getAttribute('aria-label')).toBe('金额已隐藏')
    }
    const bar = screen.getByTestId('holdings-stack')
    expect(bar.getAttribute('aria-label')).toMatch(/^持仓构成：(示例\S+ \d+\.\d%，?)+$/)
    // 占比和构成条照常
    expect(bar.querySelectorAll('[data-seg]').length).toBeGreaterThan(0)
    // 眼睛隐藏不解除禁截图：持仓页仍是个人页
    expect(secure.calls[secure.calls.length - 1]).toBe(true)
    expect(secure.calls.slice(-3)).not.toContain(false)

    // 今日页共用同一个状态：那一行也是 ****
    await go('今日', 'sub-todo')
    html = document.body.outerHTML
    expect(needles().filter((n) => html.includes(n))).toEqual([])
    expect(screen.getByTestId('today-amount-value').textContent).toBe('****')
    expect(screen.getByTestId('amounts-eye').getAttribute('aria-pressed')).toBe('true')
    // 回到持仓页：仍然隐藏、仍然禁截图
    await go('持仓', 'sub-holdings')
    expect(screen.getByTestId('amount-total').textContent).toBe('****')
    expect(secure.calls[secure.calls.length - 1]).toBe(true)
  })

  it('S9：今日页显示着总市值时要求禁截图；那一行高 52、不放大（合入客户端 c78aa62 后：D16 默认隐藏、隐藏时按 D19 不禁截图，点眼睛显示之后才禁）', async () => {
    render(<App />)
    scenario('含持仓金额')
    await go('今日', 'sub-todo')
    const row = screen.getByTestId('today-amount')
    expect(row.className).toContain('min-h-[52px]')
    expect(row.querySelector('.text-t1, .text-t2')).toBeNull()
    expect(row.textContent).toContain('持仓总市值')
    expect(row.textContent).toContain('示例')
    // D16：默认是 ****；屏幕上没有个人内容，按 D19 不禁截图
    expect(screen.getByTestId('today-amount-value').textContent).toBe('****')
    expect(secure.calls[secure.calls.length - 1]).toBe(false)
    // 点眼睛显示：显示着总市值时要求禁截图（原来的断言）
    fireEvent.click(within(row).getByTestId('amounts-eye'))
    await waitFor(() => expect(screen.getByTestId('today-amount-value').textContent).not.toBe('****'))
    expect(secure.calls[secure.calls.length - 1]).toBe(true)
  })

  it('S11：盈亏合计在整数"分"上相加，进位与手算一致；百分比 = 合计 ÷ 这些行的成本合计', () => {
    const t = pnlTotal([
      { ticker: 'a', market_value: '100.10', cost: '100.00', unrealized_pnl: '0.10' },
      { ticker: 'b', market_value: '200.20', cost: '200.00', unrealized_pnl: '0.20' },
      { ticker: 'c', market_value: '99.95', cost: '100.00', unrealized_pnl: '-0.05' },
      { ticker: 'd', market_value: null, cost: null, unrealized_pnl: null },
    ])
    // 0.10 + 0.20 − 0.05 = 0.25（浮点会给 0.25000000000000006 一类的数）
    expect(t).toEqual({ pnl: '0.25', pct: '0.06' })
    expect(sumAmounts(['0.10', '0.20'])).toBe('0.30')
    expect(pnlTotal([{ ticker: 'a', market_value: '999999.99', cost: '0.01', unrealized_pnl: '999999.98' }, { ticker: 'b', market_value: '0.03', cost: '0.01', unrealized_pnl: '0.02' }])!.pnl).toBe('1000000.00')
    expect(pnlTotal([{ ticker: 'd', market_value: null, cost: null, unrealized_pnl: null }])).toBeNull()
    // 示例数据：合计等于各行相加
    expect(total.pnl).toBe(sumAmounts(rows.map((r) => r.unrealized_pnl).filter((x): x is string => x !== null)))
  })

  it('S11：大数的短写法在整数上算（四舍五入到 0.01 万），不到一百万的照常写全', () => {
    expect(compactWan('1234567.89')).toBe('123.46万')
    expect(compactWan('-1234567.89', true)).toBe('−123.46万')
    expect(compactWan('1000000.00', true)).toBe('+100.00万')
    expect(compactWan('999999.99')).toBeNull()
    expect(compactWan('12345678901.23')).toBe('1,234,567.89万')
  })

  it('S11：这一批新增和改过的界面代码里，没有把金额字符串交给 Number、parseFloat', () => {
    for (const f of ['src/pages/Holdings.tsx', 'src/pages/Today.tsx', 'src/components/money.tsx', 'src/components/charts.tsx', 'src/util/fixed.ts']) {
      const code = readFileSync(join(root, f), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|\s)\/\/.*$/gm, '')
      expect([f, /parseFloat\(|parseInt\(|Number\((?!s\.dataset|bar)|\+\s*(a|r|amount|total|paired)\b[.?]*(market_value|cost|unrealized_pnl|total|pnl)/.test(code)]).toEqual([f, false])
    }
  })
})

// ============================================================================ 8.1 的 T6、8.2 的 C12（要等组件定下来才能写白名单）
describe('T6、C12：micro 字号和琥珀的使用范围', () => {
  const walk = (dir: string, out: string[] = []): string[] => {
    for (const n of readdirSync(dir)) {
      const p = join(dir, n)
      if (statSync(p).isDirectory()) walk(p, out)
      else if (/\.tsx$/.test(n)) out.push(p)
    }
    return out
  }
  const files = walk(join(root, 'src')).map((f) => ({ rel: f.replace(/\\/g, '/').split('/src/')[1], code: readFileSync(f, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|\s)\/\/.*$/gm, '') }))

  it('T6：text-micro 只出现在底部导航（App.tsx）、Tag（components/ui.tsx）和图表刻度（components/linechart.tsx，批次 2.1 起）里；2.2 起加回撤窄带的刻度和标题（components/drawdown.tsx，规格 5.2 表里写明窄带标题用 micro）；2.4 起加进度轨道的刻度（components/progress.tsx，规格 5.5）', () => {
    const users = files.filter((f) => f.code.includes('text-micro')).map((f) => [f.rel, f.code.split('text-micro').length - 1])
    expect(users).toEqual([
      ['App.tsx', 1],
      ['components/drawdown.tsx', 2],
      ['components/linechart.tsx', 1],
      // 2.4 起：记分牌进度轨道的刻度（期数、到期日）和最少期数的期数，规格 5.5 写明用 micro
      ['components/progress.tsx', 3],
      ['components/ui.tsx', 1],
    ])
  })

  it('C12：warn 类只出现在横幅、警告标签、状态图标、陈旧卡边线、对账格和"要留意"的一句话上；"示例"标签里没有 warn', () => {
    const users = files.filter((f) => /\b(text|bg|border)-warn(-mark|-soft)?\b/.test(f.code)).map((f) => f.rel)
    expect(users.sort()).toEqual(
      [
        'pages/Arena.tsx', // C16 规格：数据截止日陈旧时日期用琥珀色
        'components/RecordSheet.tsx', // 离线时"还没提交"的那一句
        'components/TodayCard.tsx', // 陈旧卡左边线；待提交的时钟图标；"不计入主指标"
        'components/status.tsx', // 页面里的警告块、状态点
        'components/ui.tsx', // Banner、警告 Tag、顶栏状态图标
        'pages/Health.tsx', // 结论卡的三角图标
        'pages/Pairing.tsx', // 配对页（不在标签页里）：配对码不对时的提示，这一批没有动
        'pages/Reconcile.tsx', // 对账格：晚到、补跑
        'pages/Settings.tsx', // 清空前"另有 N 条没记上"的提醒（批次 3 重做）
        'pages/Today.tsx', // 结果已经可见：现在记录不计入主指标
      ].sort(),
    )
    render(<App />)
    const tags = screen.getAllByTestId('example-tag')
    expect(tags.length).toBeGreaterThan(0)
    for (const t of tags) {
      expect(t.className).not.toContain('warn')
      expect(t.className).toContain('border-faint')
      expect(t.textContent).toBe('示例')
    }
  })
})
