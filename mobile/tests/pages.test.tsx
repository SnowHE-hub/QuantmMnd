import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE, SCENARIOS } from '../src/fixtures'
import { patchFile, withFile } from '../src/fixtures/build'
import { Decisions } from '../src/pages/Decisions'
import { Health } from '../src/pages/Health'
import { Paper } from '../src/pages/Paper'
import { NOW_OK, ONLINE, OFFLINE, P, ZONE, clockOf, findAmounts, findForbidden, receipt } from './helpers'

const props = (b: Bundle, now = NOW_OK, sync = ONLINE) => ({ bundle: b, clock: clockOf(b, now), sync, localZone: ZONE })

describe('纸面账本（读 judge/paper_summary.json）', () => {
  it('三档各一行：账户、对照、差、回撤、平均仓位、窗口天数；用化名，没有资金规模', () => {
    render(<Paper {...props(EXAMPLE.OK)} />)
    const tiers = screen.getAllByTestId('paper-tier')
    expect(tiers).toHaveLength(3)
    expect(tiers[0].textContent).toContain('纸面一档')
    expect(tiers[0].textContent).toContain('+1.23%')
    expect(tiers[0].textContent).toContain('+1.01%')
    expect(tiers[0].textContent).toContain('+0.22%')
    expect(tiers[0].textContent).toContain('-2.10%')
    expect(tiers[0].textContent).toContain('62%')
    expect(tiers[0].textContent).toContain('窗口 12 个交易日，是描述，不进入判定')
    const t = screen.getByTestId('paper').textContent!
    expect(t).toContain('三档不是三份证据')
    expect(t).toContain('纸面账户是模拟账户，不是任何人的真实账户')
    expect(findAmounts(t)).toEqual([])
    expect(t).not.toMatch(/万|aum/)
    expect(screen.queryAllByRole('button')).toHaveLength(0)
  })

  it('陈旧：带陈旧条显示', () => {
    render(<Paper {...props(EXAMPLE.OK, '2026-12-01T10:00:00+08:00')} />)
    expect(screen.getByTestId('paper').dataset.view).toBe('stale')
    expect(screen.getByTestId('stale-bar').textContent).toContain('以下是 11-25 的内容，不是今天的')
    expect(screen.getAllByTestId('paper-tier')).toHaveLength(3)
  })

  it('缺失、失败、内层不合结构：只显示原因，不显示数字', () => {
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
      expect(screen.queryAllByTestId('paper-tier')).toHaveLength(0)
      expect(screen.getByTestId('error-state')).toBeTruthy()
      expect(screen.getByTestId('paper').textContent).not.toContain('+1.23%')
    }
  })

  it('数字为空时写横线，不写 0', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
      ;(d.data as { tiers: Record<string, Record<string, unknown>> }).tiers.paper_a.account_ret = null
    })
    render(<Paper {...props(b)} />)
    expect(screen.getAllByTestId('paper-tier')[0].textContent).toContain('账户—')
  })

  it('离线：写明最后联系时刻', () => {
    render(<Paper {...props(EXAMPLE.OK, NOW_OK, OFFLINE)} />)
    expect(screen.getByTestId('offline-bar')).toBeTruthy()
  })
})

describe('服务器标了 stale 的单个文件，和"数据还没到"的提示（Judge C2 的 K-1）', () => {
  // 纸面账本停在 11-24，被导出任务单独标了 stale；其余文件正常
  const STUCK = patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
    d.status = 'stale'
    d.as_of = '2026-11-24'
    d.reason = '纸面账本停在 2026-11-24，不是 2026-11-25'
  })

  it('悉尼 06:40（应到时刻之前）打开纸面页：显示陈旧，写明原因', () => {
    render(<Paper {...props(STUCK, '2026-11-26T03:40:00+08:00')} />)
    expect(screen.getByTestId('paper').dataset.view).toBe('stale')
    const bar = screen.getByTestId('stale-bar').textContent!
    expect(bar).toContain('以下是 11-24 的内容，不是今天的')
    expect(bar).toContain('纸面账本停在 2026-11-24')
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
    for (const b of bars) expect(b.textContent).toBe('11-26 的数据还没到，应在 本地 11-27 07:30 前到齐。以下是 11-25 的内容。')
  })

  it('不落后时没有这条提示', () => {
    render(<Paper {...props(EXAMPLE.OK)} />)
    expect(screen.queryByTestId('pending-bar')).toBeNull()
  })
})

describe('系统健康（读 ops/health.json 和 ops/ledger.json）', () => {
  it('整体结论、各环节原话、账本、额度；没有任何按钮', () => {
    render(<Health {...props(EXAMPLE.OK)} />)
    expect(screen.getByTestId('health-overall').textContent).toContain('完整')
    expect(screen.getAllByTestId('health-step')).toHaveLength(10)
    const t = screen.getByTestId('health').textContent!
    expect(t).toContain('夜间生产')
    expect(t).toContain('态势 v4（影子运行）')
    expect(t).toContain('待验证')
    expect(t).toContain('链的哈希复核通过')
    expect(t).toContain('主链条数21')
    expect(t).toContain('7f2a91c0…')
    expect(t).toContain('漂移事件1')
    expect(t).toContain('当日已用 1.25 / 上限 5.00 美元 · 到期 2026-11-14')
    expect(t).toContain('手机保存的链头锚还没有做')
    expect(screen.queryAllByRole('button')).toHaveLength(0)
  })

  it('大脑标记缺失：单列原因，不把整体结论拖下来', () => {
    render(<Health {...props(EXAMPLE.EMPTY, '2026-11-20T04:45:00+08:00')} />)
    expect(screen.getByTestId('health-overall').textContent).toContain('仅核心')
    const t = screen.getByTestId('health').textContent!
    expect(t).toContain('大脑标记不正常，单列在这里，不计入整体结论')
    expect(t).toContain('原话：没有当日的大脑备忘')
    expect(t).toContain('原话：4/5 段冻结')
  })

  it('电脑标的陈旧：整体结论是部分陈旧，并写出应到那一夜的状态', () => {
    render(<Health {...props(EXAMPLE.STALE, '2026-11-24T05:30:00+08:00')} />)
    expect(screen.getByTestId('health').dataset.view).toBe('stale')
    expect(screen.getByTestId('health-overall').textContent).toContain('部分陈旧')
    expect(screen.getByTestId('health-overall').textContent).toContain('落后 1 个交易日')
    expect(screen.getByTestId('health-expected-day').textContent).toContain('应到的 11-23 那一夜：夜间生产失败（原话：FAILED）')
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
      expect(screen.getByTestId('health').textContent).not.toContain('完整')
    }
  })

  it('账本链哈希对不上：账本一块显示失败原因', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/ops/ledger.json`, (d) => {
      d.status = 'failed'
      d.reason = '账本链的哈希复核没有通过：第 12 条'
      d.data = null
    })
    render(<Health {...props(b)} />)
    const t = screen.getByTestId('health').textContent!
    expect(t).toContain('账本状态没有显示')
    expect(t).toContain('账本链的哈希复核没有通过')
    expect(t).not.toContain('主链条数')
  })
})

describe('决策日志（读 me/decisions.json）', () => {
  const p = (b: Bundle) => ({ ...props(b), secure: 'ok' as const, records: {} })

  it('列表按决策日一行：待决定、已记录、结果可见前、late', () => {
    render(<Decisions {...p(EXAMPLE.OK)} />)
    const days = screen.getAllByTestId('decision-day')
    expect(days).toHaveLength(2)
    expect(days[0].textContent).toContain('11-24（周二） · 待决定 2 · 已记录 2 · 结果可见前 2 · late 0')
  })

  it('点开一天：过程栏在前，结果栏默认折叠', () => {
    render(<Decisions {...p(EXAMPLE.OK)} />)
    fireEvent.click(within(screen.getAllByTestId('decision-day')[0]).getAllByRole('button')[0])
    const items = screen.getAllByTestId('decision-item')
    expect(items).toHaveLength(2)
    const a = items[0].textContent!
    expect(a).toContain('时点结果可见前')
    expect(a).toContain('所见看到了当前冻结版')
    expect(a).toContain('理由写了证伪条件：跌破 MA20')
    expect(a).toContain('信心中')
    expect(a).toContain('动作不照做')
    expect(a).toContain('第 143 条 · 7f2a91c0 · 记在主链')
    expect(a).not.toContain('个人持仓的动作')
    expect(items[1].textContent).toContain('所见没有看到回执')
    expect(items[1].textContent).toContain('没写证伪条件')
    expect(items[1].textContent).toContain('信心没填')
    expect(items[1].textContent).toContain('部分照做（50%）')
    expect(screen.queryByTestId('decision-result')).toBeNull()
    fireEvent.click(within(items[0]).getByText(/结果（到期后才有）/))
    expect(screen.getByTestId('decision-result').textContent).toContain('1 日结果要打折')
  })

  it('后端 B3：summary 为空时显示服务器写的 summary_note，不显示 0，也没有四格', () => {
    render(<Decisions {...p(EXAMPLE.OK)} />)
    expect(screen.queryByTestId('decision-summary')).toBeNull()
    const n = screen.getByTestId('decision-summary-note').textContent!
    expect(n).toContain('过程与结果的二乘二表还没有实现，这里不给数，也不给 0')
    const all = screen.getByTestId('decisions').textContent!
    for (const name of ['好过程好结果', '好过程坏结果', '坏过程好结果', '坏过程坏结果']) expect(all).not.toContain(name)
  })

  it('summary 和 summary_note 都为空：写明没有算，不显示 0', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      ;(d.data as Record<string, unknown>).summary_note = null
    })
    render(<Decisions {...p(b)} />)
    expect(screen.getByTestId('decision-summary-note').textContent).toContain('不是 0，是没有算')
    expect(screen.queryByTestId('decision-summary')).toBeNull()
  })

  it('时间窗和模式写在列表上面；没有"示例数据"的标记', () => {
    render(<Decisions {...p(EXAMPLE.OK)} />)
    const w = screen.getByTestId('decisions-window').textContent!
    expect(w).toContain('10-14 到 11-25')
    expect(w).toContain('最近 30 个交易日')
    expect(w).toContain('来源：主链加网关日志')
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
    expect(screen.getByTestId('decisions-incomplete').textContent).toContain('有 2 批记录没有写完（部分写入）')
    expect(screen.getByTestId('decisions-voided').textContent).toContain('已作废 1 批，共 30 条动作')
    expect(screen.getByTestId('decisions-window').textContent).toContain('来源：用户链')
  })

  it('缺了后端 B3 的字段（比如 summary_note、chain）：按结构不对处理，不显示', () => {
    for (const drop of ['summary_note', 'window', 'incomplete_batches', 'voided_batches', 'mode']) {
      const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
        delete (d.data as Record<string, unknown>)[drop]
      })
      render(<Decisions {...p(b)} />)
      expect(screen.getByTestId('decisions').dataset.view).toBe('failed')
      cleanup()
    }
    const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      const days = (d.data as { days: { items: Record<string, unknown>[] }[] }).days
      delete days[0].items[0].chain
    })
    render(<Decisions {...p(b)} />)
    expect(screen.getByTestId('decisions').dataset.view).toBe('failed')
  })

  it('二乘二表（以后服务器给了才有）只写个数，四格的名字直说，没有比率', () => {
    const withSummary = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      ;(d.data as Record<string, unknown>).summary = { good_good: 3, good_bad: 1, bad_good: 0, bad_bad: 2 }
    })
    render(<Decisions {...p(withSummary)} />)
    expect(screen.queryByTestId('decision-summary-note')).toBeNull()
    const s = screen.getByTestId('decision-summary').textContent!
    for (const name of ['好过程好结果', '好过程坏结果', '坏过程好结果', '坏过程坏结果']) expect(s).toContain(name)
    expect(s).not.toContain('%')
    expect(screen.getByTestId('decisions').textContent).toContain('只计数')
  })

  it('没有任何记录', () => {
    const b = patchFile(EXAMPLE.OK, `${P}/me/decisions.json`, (d) => {
      d.data = { ...(d.data as object), days: [] }
    })
    render(<Decisions {...p(b)} />)
    expect(screen.getByTestId('empty-state').textContent).toContain('还没有记录')
    expect(screen.getByTestId('empty-state').textContent).toContain('不从任何数据推断你做了什么')
  })

  it('文件还没有（后端下一阶段才产出）：缺失，不白屏', () => {
    render(<Decisions {...p(withFile(EXAMPLE.OK, `${P}/me/decisions.json`, null))} />)
    expect(screen.getByTestId('decisions').dataset.view).toBe('missing')
    expect(screen.getByTestId('error-state')).toBeTruthy()
  })

  it('在手机上记下、还没有进快照的排在最上面', () => {
    const c = { item_id: 'pv:3fa9c1d2e4b5a6f7:r01', view_ref: { ref_kind: 'view', ref: '3fa9c1d2e4b5a6f7' } }
    render(
      <Decisions
        {...p(EXAMPLE.OK)}
        records={{
          [c.item_id]: [
            {
              state: 'sent',
              req: { idem: 'a', ...c, did: '照做', client: 'x' },
              receipt: receipt(),
            },
          ],
        }}
      />,
    )
    expect(screen.getByTestId('decisions').textContent).toContain('在手机上记下、还没有进快照的')
    expect(screen.getByTestId('receipt').textContent).toContain('已记录 · 第 143 条')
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
    expect(findAmounts(screen.getByTestId('decisions').textContent ?? '')).toEqual([])
  })
})
