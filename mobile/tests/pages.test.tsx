import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE, SCENARIOS } from '../src/fixtures'
import { patchFile, withFile } from '../src/fixtures/build'
import { Decisions } from '../src/pages/Decisions'
import { Health } from '../src/pages/Health'
import { Paper } from '../src/pages/Paper'
import { NOW_OK, ONLINE, OFFLINE, P, ZONE, clockOf, findAmounts, findForbidden, receipt } from './helpers'

// 设计第二轮（批次 1）之后：页面上只有人话；电脑写的原因和说明收进弹层"电脑上的原话"。
// 原来直接在页面上查原话的断言，改成先点开对应的弹层再查。

const props = (b: Bundle, now = NOW_OK, sync = ONLINE) => ({ bundle: b, clock: clockOf(b, now), sync, localZone: ZONE })
/** 点开一个入口，取弹层里的文字，再关掉 */
function sheetText(openTestId: string, within_: HTMLElement = document.body): string {
  fireEvent.click(within(within_).getByTestId(openTestId))
  const dialog = screen.getByRole('dialog')
  const t = dialog.textContent ?? ''
  fireEvent.click(within(dialog).getByTestId('sheet-ok'))
  expect(screen.queryByRole('dialog')).toBeNull()
  return t
}
/** 表里某一行某一档的那一格 */
const cell = (row: string, tier: string) => screen.getByTestId('paper-table').querySelector(`[data-row="${row}"] [data-tier="${tier}"]`)!.textContent

describe('纸面账本（读 judge/paper_summary.json）', () => {
  it('三档合成一张表：账户、对照、差、回撤、平均仓位、窗口天数；用化名，没有资金规模', () => {
    render(<Paper {...props(EXAMPLE.OK)} />)
    const table = screen.getByTestId('paper-table')
    expect(within(table).getAllByRole('columnheader').map((x) => x.textContent)).toEqual(['指标', '一档', '二档', '三档'])
    // 批次 2.2 起示例的纸面文件是 S1 导出代码在合成世界里导出的（src/fixtures/paper_s1.json）：数跟着换
    expect(cell('账户收益', 'paper_a')).toBe('−5.00%')
    expect(cell('对照收益', 'paper_a')).toBe('+0.27%')
    // 预登记 28（Judge P3-28）：样例换成 S1 定稿导出，账户减对照 = 账户收益 − 对照收益（旧样例写死的是 −4.80%）
    expect(cell('账户减对照', 'paper_a')).toBe('−5.27%')
    // 负号用 −（U+2212）
    expect(cell('账户最大回撤', 'paper_a')).toBe('−6.16%')
    // 预登记 28：平均仓位也改由 paper_control.summarize 算（旧样例写死 0.5），一档 0.4153 → 42%
    expect(cell('平均仓位', 'paper_a')).toBe('42%')
    // 主控 D25：示例文件带 full_hs300_ret，多一行“满仓沪深 300”（在对照收益下面）
    expect(table.querySelectorAll('tbody tr')).toHaveLength(7)
    expect(cell('满仓沪深 300', 'paper_a')).toBe('+1.04%')
    expect(cell('满仓沪深 300', 'paper_c')).toBe('—')
    expect(screen.getByTestId('paper-compare').textContent).toContain('8 个交易日')
    // 全页唯一的常驻说明：短窗口只作描述
    expect(screen.getByTestId('paper-note').textContent).toBe('时间还短，这些数只作描述，不用来下结论。')
    const t = screen.getByTestId('paper').textContent!
    expect(findAmounts(t)).toEqual([])
    expect(t).not.toMatch(/万|aum/)
    // 其余说明收进 ⓘ
    const info = sheetText('paper-info')
    expect(info).toContain('不能当成三份独立的证据')
    expect(info).toContain('纸面账户是模拟账户，不是任何人的真实账户')
    expect(findAmounts(info)).toEqual([])
    // 没有执行按钮：页面上只有 ⓘ 和页脚的“数据说明”两个看说明的入口，加上批次 2.2 净值卡的分段控件（只切视图，带 aria-pressed）
    const buttons = screen.getAllByRole('button')
    expect(buttons.map((b) => b.getAttribute('data-testid')).filter((x) => x !== null)).toEqual(['paper-info', 'raw-words'])
    const seg = buttons.filter((b) => b.getAttribute('data-testid') === null)
    expect(seg.map((b) => b.textContent)).toEqual(['全部', '一档', '二档', '三档'])
    for (const b of seg) expect(b.hasAttribute('aria-pressed')).toBe(true)
    expect(document.querySelectorAll('[data-btn="primary"]')).toHaveLength(0)
  })

  it('陈旧：带陈旧横幅显示', () => {
    render(<Paper {...props(EXAMPLE.OK, '2026-12-01T10:00:00+08:00')} />)
    expect(screen.getByTestId('paper').dataset.view).toBe('stale')
    expect(screen.getByTestId('stale-bar').textContent).toContain('这是 11-25 的内容，不是今天的')
    expect(screen.getByTestId('stale-bar').dataset.banner).toBe('warn')
    expect(screen.getByTestId('paper-table').querySelectorAll('tbody tr')).toHaveLength(7)
  })

  it('缺失、失败、内层不合结构：只有横幅和"电脑上的原话"，不显示数字', () => {
    for (const b of [
      withFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, null),
      patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
        d.status = 'missing'
        d.reason = '没有这一天的纸面对照（最近一次是 2026-11-24）'
        d.data = null
      }),
      patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
        d.data = { tiers: { paper_a: { account_ret: 'x' } } }
      }),
    ]) {
      document.body.innerHTML = ''
      render(<Paper {...props(b)} />)
      expect(screen.queryByTestId('paper-table')).toBeNull()
      expect(screen.queryByTestId('paper-compare')).toBeNull()
      expect(screen.getByTestId('error-state')).toBeTruthy()
      expect(screen.getByTestId('error-bar').textContent).toContain('不显示旧内容')
      expect(screen.getByTestId('paper').textContent).not.toContain('−5.00%')
      cleanup()
    }
  })

  it('缺失的原因原样留着，在"电脑上的原话"弹层里', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
      d.status = 'missing'
      d.reason = '没有这一天的纸面对照（最近一次是 2026-11-24）'
      d.data = null
    })
    render(<Paper {...props(b)} />)
    expect(screen.getByTestId('paper').textContent).not.toContain('没有这一天的纸面对照')
    expect(sheetText('error-raw')).toContain('没有这一天的纸面对照（最近一次是 2026-11-24）')
  })

  it('数字为空时写横线，不写 0', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
      ;(d.data as { tiers: Record<string, Record<string, unknown>> }).tiers.paper_a.account_ret = null
    })
    render(<Paper {...props(b)} />)
    expect(cell('账户收益', 'paper_a')).toBe('—')
    expect(cell('账户收益', 'paper_b')).toBe('−10.00%')
  })

  it('离线：写明最后同步时刻', () => {
    render(<Paper {...props(EXAMPLE.OK, NOW_OK, OFFLINE)} />)
    expect(screen.getByTestId('offline-bar').textContent).toContain('最后同步 11-26 05:12')
  })
})

describe('服务器标了 stale 的单个文件，和"数据还没到"的提示（Judge C2 的 K-1）', () => {
  // 纸面账本停在 11-24，被导出任务单独标了 stale；其余文件正常
  const STUCK = patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
    d.status = 'stale'
    d.as_of = '2026-11-24'
    d.reason = '纸面账本停在 2026-11-24，不是 2026-11-25'
  })

  it('悉尼 06:40（应到时刻之前）打开纸面页：显示陈旧；电脑写的原因在"电脑上的原话"里', () => {
    render(<Paper {...props(STUCK, '2026-11-26T03:40:00+08:00')} />)
    expect(screen.getByTestId('paper').dataset.view).toBe('stale')
    const bar = screen.getByTestId('stale-bar').textContent!
    expect(bar).toContain('这是 11-24 的内容，不是今天的')
    expect(bar).toContain('今天应该看到 11-25')
    expect(sheetText('raw-words')).toContain('纸面账本停在 2026-11-24')
    expect(screen.queryByTestId('pending-bar')).toBeNull()
  })

  it('同一时刻健康页不受影响（它自己的文件是好的）', () => {
    render(<Health {...props(STUCK, '2026-11-26T03:40:00+08:00')} />)
    expect(screen.getByTestId('health').dataset.view).toBe('ok')
  })

  it('收盘后、应到时刻之前：纸面、健康、决策三页都提示数据还没到，不显示陈旧', () => {
    const pr = props(EXAMPLE.OK, '2026-11-26T19:00:00+08:00')
    render(
      <>
        <Paper {...pr} />
        <Health {...pr} />
        <Decisions {...pr} secure="ok" records={{}} />
      </>,
    )
    expect(screen.queryAllByTestId('stale-bar')).toHaveLength(0)
    const bars = screen.getAllByTestId('pending-bar')
    expect(bars).toHaveLength(3)
    // 设计第二轮：这句从灰色说明条挪到页脚，跟在"数据日 11-25"后面
    for (const b of bars) {
      expect(b.textContent).toContain('11-26 的数据预计 11-27 07:30 前到')
      expect(b.closest('[data-testid="page-foot"]')!.textContent).toContain('数据日 11-25')
    }
  })

  it('不落后时没有这条提示', () => {
    render(<Paper {...props(EXAMPLE.OK)} />)
    expect(screen.queryByTestId('pending-bar')).toBeNull()
  })
})

describe('系统健康（读 ops/health.json 和 ops/ledger.json）', () => {
  it('结论卡、各环节、账本、额度；没有任何执行按钮', () => {
    render(<Health {...props(EXAMPLE.OK)} />)
    expect(screen.getByTestId('health-count').textContent).toBe('10 / 10 正常')
    expect(screen.getByTestId('health-overall').dataset.tone).toBe('normal')
    // 全部正常：十个环节都收在"查看各环节"里，结论卡外面不逐行列
    expect(screen.getAllByTestId('health-step')).toHaveLength(10)
    expect(within(screen.getByTestId('health-steps')).getAllByTestId('health-step')).toHaveLength(10)
    expect(screen.queryByTestId('health-bad')).toBeNull()
    const t = screen.getByTestId('health').textContent!
    expect(t).toContain('夜间生产')
    expect(t).toContain('态势 v4（影子运行）')
    expect(t).toContain('待验证')
    expect(t).toContain('账本校验通过')
    expect(screen.getByTestId('quota-row').textContent).toBe('外部模型额度已用 1.25 / 5.00 美元 · 到期 2026-11-14')
    // 没实现的不占位
    expect(t).not.toContain('链头锚')
    // 电脑写的结论在"电脑上的原话"里
    expect(sheetText('health-raw')).toContain('电脑写的结论：完整')
    // 账本的四个数在弹层里
    const ledger = sheetText('ledger-row')
    expect(ledger).toContain('记录条数21')
    expect(ledger).toContain('7f2a91c0…')
    expect(ledger).toContain('来源变动次数1')
    // 没有执行按钮：只有看原话和看账本的入口
    expect(screen.getAllByRole('button').map((b) => b.getAttribute('data-testid'))).toEqual(['ledger-row', 'health-raw', 'raw-words'])
    expect(document.querySelectorAll('[data-btn="primary"]')).toHaveLength(0)
  })

  it('大脑标记缺失：单列，不把结论拖下来；原因在"电脑上的原话"里', () => {
    render(<Health {...props(EXAMPLE.EMPTY, '2026-11-20T04:45:00+08:00')} />)
    expect(screen.getByTestId('health-exempt').textContent).toContain('大脑标记不正常，单列在这里，不计入上面的数')
    // 不正常的环节直接列在结论卡里
    expect(within(screen.getByTestId('health-bad')).getAllByTestId('health-step').map((x) => x.dataset.step)).toContain('brain')
    const raw = sheetText('health-raw')
    expect(raw).toContain('电脑写的结论：仅核心')
    expect(raw).toContain('没有当日的大脑备忘')
    expect(raw).toContain('4/5 段冻结')
    // 页面上不出现电脑的原话
    expect(screen.getByTestId('health').textContent).not.toContain('没有当日的大脑备忘')
  })

  it('电脑标的陈旧：写出落后几天，并写出应到那一夜没有完成', () => {
    render(<Health {...props(EXAMPLE.STALE, '2026-11-24T05:30:00+08:00')} />)
    expect(screen.getByTestId('health').dataset.view).toBe('stale')
    expect(screen.getByTestId('health-overall').dataset.tone).not.toBe('normal')
    expect(screen.getByTestId('health-overall').textContent).toContain('落后 1 个交易日')
    expect(screen.getByTestId('health-expected-day').textContent).toContain('应到的 11-23 那一夜没有正常完成')
    const raw = sheetText('health-raw')
    expect(raw).toContain('电脑写的结论：部分陈旧')
    expect(raw).toContain('那一夜：夜间生产失败（原话：FAILED）')
  })

  it('电脑关机：健康摘要自己写着完整，手机照样标陈旧', () => {
    render(<Health {...props(EXAMPLE.OK, '2026-12-01T10:00:00+08:00')} />)
    expect(screen.getByTestId('health').dataset.view).toBe('stale')
    expect(screen.getByTestId('stale-bar').textContent).toContain('今天应该看到 11-30')
  })

  it('查不到、缺失、结构不对：显示为未知或失败，不显示为正常', () => {
    for (const [b, kind] of [
      [withFile(EXAMPLE.OK, `${P}/ops/health.json`, null), 'missing'],
      [
        patchFile(EXAMPLE.OK, `${P}/ops/health.json`, (d) => {
          d.status = 'unknown'
          d.reason = '查不到单元状态'
          d.data = null
        }),
        'unknown',
      ],
      [
        patchFile(EXAMPLE.OK, `${P}/ops/health.json`, (d) => {
          ;(d.data as { steps: unknown }).steps = 'x'
        }),
        'failed',
      ],
    ] as const) {
      document.body.innerHTML = ''
      render(<Health {...props(b)} />)
      expect(screen.getByTestId('health').dataset.view).toBe(kind)
      expect(screen.queryByTestId('health-overall')).toBeNull()
      expect(screen.queryByTestId('health-count')).toBeNull()
      expect(screen.getByTestId('health').textContent).not.toContain('完整')
      expect(screen.getByTestId('health').textContent).not.toMatch(/\d+ \/ \d+ 正常/)
      cleanup()
    }
  })

  it('账本链哈希对不上：账本一行写"没有显示"，原因在"电脑上的原话"里，不显示任何账本的数', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/ops/ledger.json`, (d) => {
      d.status = 'failed'
      d.reason = '账本链的哈希复核没有通过：第 12 条'
      d.data = null
    })
    render(<Health {...props(b)} />)
    expect(screen.getByTestId('ledger-missing').textContent).toBe('账本校验没有显示')
    expect(screen.queryByTestId('ledger-row')).toBeNull()
    const t = screen.getByTestId('health').textContent!
    expect(t).not.toContain('账本校验通过')
    expect(t).not.toContain('记录条数')
    expect(sheetText('health-raw')).toContain('账本链的哈希复核没有通过')
  })
})

describe('决策日志（读 me/decisions.json）', () => {
  const p = (b: Bundle) => ({ ...props(b), secure: 'ok' as const, records: {} })

  it('列表按决策日一行：待决定、已记录、结果可见前、结果可见后', () => {
    render(<Decisions {...p(EXAMPLE.OK)} />)
    const days = screen.getAllByTestId('decision-day')
    expect(days).toHaveLength(2)
    expect(days[0].textContent).toContain('11-24 周二 · 待决定 2 · 已记录 2 · 结果可见前 2 · 结果可见后 0')
    // 界面上不出现 late 这个词
    expect(screen.getByTestId('decisions').textContent).not.toMatch(/\blate\b/)
  })

  it('有记录的日子直接列出（批次 3 时间线）：每条一行动作、名称、证伪条件；序号和校验码只在"详情"弹层里', () => {
    render(<Decisions {...p(EXAMPLE.OK)} />)
    const items = screen.getAllByTestId('decision-item')
    expect(items).toHaveLength(2)
    const a = items[0].textContent!
    expect(a).toContain('不照做')
    expect(a).toContain('跌破 20 日均线就算我错')
    // 批次 3（3.1）：信心改成三个点，读屏读“信心：中”
    expect(within(items[0]).getByTestId('confidence-dots').getAttribute('aria-label')).toBe('信心：中')
    expect(a).not.toContain('7f2a91c0')
    expect(a).not.toContain('第 143 条')
    const d0 = sheetText('decision-detail', items[0])
    expect(d0).toContain('记录的时点：结果可见前')
    expect(d0).toContain('记录时看到的是当时的版本')
    expect(d0).toContain('序号 143 · 校验码 7f2a91c0 · 记在系统账本')
    expect(d0).not.toContain('不参与打分')
    const b = items[1].textContent!
    expect(b).toContain('没写什么情况算错')
    expect(within(items[1]).queryByTestId('confidence-dots')).toBeNull()
    expect(b).toContain('部分照做 50%')
    expect(sheetText('decision-detail', items[1])).toContain('没能确认看到的版本')
    // 结果栏：没到期就不显示，也不写"未到期"
    expect(screen.queryByTestId('decision-result')).toBeNull()
    expect(screen.getByTestId('decisions').textContent).not.toContain('到期后才有')
  })

  it('没实现的"过程乘结果"不占位：不显示 0，没有四格；服务器写的说明在"电脑上的原话"里', () => {
    render(<Decisions {...p(EXAMPLE.OK)} />)
    expect(screen.queryByTestId('decision-summary')).toBeNull()
    expect(screen.queryByTestId('decision-summary-note')).toBeNull()
    const all = screen.getByTestId('decisions').textContent!
    expect(all).not.toContain('过程乘结果')
    for (const name of ['好过程好结果', '好过程坏结果', '坏过程好结果', '坏过程坏结果']) expect(all).not.toContain(name)
    expect(sheetText('raw-words')).toContain('过程与结果的二乘二表还没有实现，这里不给数，也不给 0')
  })

  it('summary 和 summary_note 都为空：照样没有四格，不显示 0', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      ;(d.data as Record<string, unknown>).summary_note = null
    })
    render(<Decisions {...p(b)} />)
    expect(screen.queryByTestId('decision-summary')).toBeNull()
    const all = screen.getByTestId('decisions').textContent!
    expect(all).not.toContain('过程乘结果')
    for (const name of ['好过程好结果', '好过程坏结果', '坏过程好结果', '坏过程坏结果']) expect(all).not.toContain(name)
  })

  it('时间窗写在列表下面；来源在"电脑上的原话"里；没有"示例数据"的标记', () => {
    render(<Decisions {...p(EXAMPLE.OK)} />)
    expect(screen.getByTestId('decisions-window').textContent).toBe('最近 30 个交易日')
    expect(sheetText('raw-words')).toContain('来源：主链加网关日志')
    expect(screen.queryByTestId('decisions-example')).toBeNull()
    expect(screen.getByTestId('decisions').textContent).not.toContain('示例数据')
  })

  it('没写完的批、作废的批：有才显示，写出个数', () => {
    render(<Decisions {...p(EXAMPLE.OK)} />)
    expect(screen.queryByTestId('decisions-incomplete')).toBeNull()
    expect(screen.queryByTestId('decisions-voided')).toBeNull()
    cleanup()
    const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      const x = d.data as Record<string, unknown>
      x.incomplete_batches = 2
      x.voided_batches = { n: 1, n_actions: 30 }
      x.mode = '用户链'
    })
    render(<Decisions {...p(b)} />)
    expect(screen.getByTestId('decisions-incomplete').textContent).toContain('有 2 批记录只记上了一部分')
    expect(screen.getByTestId('decisions-voided').textContent).toContain('已作废 1 批，共 30 条')
    expect(sheetText('raw-words')).toContain('来源：用户链')
  })

  it('缺了后端 B3 的字段（比如 summary_note、chain）：按结构不对处理，不显示', () => {
    for (const drop of ['summary_note', 'window', 'incomplete_batches', 'voided_batches', 'mode']) {
      const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
        delete (d.data as Record<string, unknown>)[drop]
      })
      render(<Decisions {...p(b)} />)
      expect(screen.getByTestId('decisions').dataset.view).toBe('failed')
      expect(screen.queryAllByTestId('decision-day')).toHaveLength(0)
      cleanup()
    }
    const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      const days = (d.data as { days: { items: Record<string, unknown>[] }[] }).days
      delete days[0].items[0].chain
    })
    render(<Decisions {...p(b)} />)
    expect(screen.getByTestId('decisions').dataset.view).toBe('failed')
  })

  it('服务器以后给了二乘二表：这一版照样不画（做出来以后再加），不出现比率', () => {
    const withSummary = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      ;(d.data as Record<string, unknown>).summary = { good_good: 3, good_bad: 1, bad_good: 0, bad_bad: 2 }
    })
    render(<Decisions {...p(withSummary)} />)
    expect(screen.getByTestId('decisions').dataset.view).toBe('ok')
    expect(screen.queryByTestId('decision-summary')).toBeNull()
    const s = screen.getByTestId('decisions').textContent!
    for (const name of ['好过程好结果', '好过程坏结果', '坏过程好结果', '坏过程坏结果']) expect(s).not.toContain(name)
    // 批次 3（3.1）起条目直接列出，“部分照做 50%”这个动作标签会出现；除此之外不出现比率
    expect(s.replace(/部分照做 \d+%/g, '')).not.toContain('%')
  })

  it('没有任何记录', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      d.data = { ...(d.data as object), days: [] }
    })
    render(<Decisions {...p(b)} />)
    expect(screen.getByTestId('empty-state').textContent).toContain('这段时间没有记录')
    expect(screen.queryAllByTestId('decision-day')).toHaveLength(0)
  })

  it('文件还没有（后端下一阶段才产出）：缺失，不白屏', () => {
    render(<Decisions {...p(withFile(EXAMPLE.OK, `${P}/me/decisions.json`, null))} />)
    expect(screen.getByTestId('decisions').dataset.view).toBe('missing')
    expect(screen.getByTestId('error-state')).toBeTruthy()
  })

  it('这次在手机上记的并进当天时间线（批次 3，预登记第 19 节）、排在日子的最前面；序号和校验码不上页面', () => {
    const c = { item_id: 'pv:3fa9c1d2e4b5a6f7:r01', view_ref: { ref_kind: 'view', ref: '3fa9c1d2e4b5a6f7' } }
    render(
      <Decisions
        {...p(EXAMPLE.OK)}
        records={{
          [c.item_id]: [
            {
              state: 'sent',
              req: { idem: 'a', ...c, did: '照做', client: 'x' },
              // 序号用日志里没有的 999：日志里已有的那条会按 P3-46 去重、以日志为准
              receipt: receipt({ seq: 999 }),
            },
          ],
        }}
      />,
    )
    const page = screen.getByTestId('decisions')
    expect(page.textContent).not.toContain('刚在手机上记的')
    const r = screen.getByTestId('session-record')
    expect(r.dataset.state).toBe('sent')
    expect(r.textContent).toContain('照做')
    expect(within(r).getByTestId('session-tag').textContent).toBe('已记录')
    expect(page.textContent).not.toContain('7f2a91c0')
    // pv: 开头的编号分到日志里最新的那一天（11-24），排在那一天时间线的最上面
    const day0 = screen.getAllByTestId('decision-day')[0]
    expect(day0.contains(r)).toBe(true)
    expect(within(day0).getByTestId('day-timeline').firstElementChild).toBe(r)
  })
})

describe('三个新页面：各场景都没有禁用词，纸面和健康页没有金额', () => {
  it.each(SCENARIOS.map((s) => [s.id, s] as const))('%s', (_id, s) => {
    const pr = props(s.bundle, s.now, s.sync)
    render(
      <>
        <Paper {...pr} />
        <Health {...pr} />
        <Decisions {...pr} secure="ok" records={{}} />
      </>,
    )
    const t = document.body.textContent ?? ''
    expect(findForbidden(t)).toEqual([])
    expect(findAmounts(screen.getByTestId('paper').textContent ?? '')).toEqual([])
    expect(findAmounts(screen.getByTestId('health').textContent ?? '')).toEqual([])
    expect(findAmounts(screen.getByTestId('decisions').textContent ?? '')).toEqual([])
  })
})
