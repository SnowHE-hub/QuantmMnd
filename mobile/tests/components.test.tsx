import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Bar, EmptyState, ErrorState, SectionStateRow, StatusPill, StatusTag, errorSpec, offlineSpec, staleSpec } from '../src/components/status'
import { Banner, Empty, PageBanner, RANK, ShellBanners, pickBanner, type BannerSpec } from '../src/components/ui'
import { STATUSES } from '../src/contract/types'
import { ZONE } from './helpers'

// 设计第二轮（规格 3.8–3.10）：陈旧条、离线条换成"横幅的候选"（staleSpec、offlineSpec、errorSpec），
// 一页由 PageBanner 只画最重的一条；错误态的原因收进弹层"电脑上的原话"；空状态不列原因清单。

describe('状态标签', () => {
  it('只有灰色和琥珀色两种', () => {
    for (const text of ['证据不足', '待验证', '只计数', '重算版', '补建', '陈旧（截至 11-21）', '缺失（原因）', '失败', '未知', '检测到', '随便什么']) {
      const { unmount } = render(<StatusPill text={text} />)
      expect(['grey', 'amber']).toContain(screen.getByTestId('pill').dataset.tone)
      unmount()
    }
  })

  it('琥珀只给真的需要留意的状态（晚到、补建、缺失、失败）；证据不足、待验证是浅底', () => {
    for (const [text, tone, tag] of [
      ['晚到', 'amber', 'warn'],
      ['补建', 'amber', 'warn'],
      ['缺失（原因）', 'amber', 'warn'],
      ['失败', 'amber', 'warn'],
      ['证据不足', 'grey', 'fill'],
      ['待验证', 'grey', 'fill'],
      ['只计数', 'grey', 'fill'],
    ] as const) {
      const { unmount } = render(<StatusPill text={text} />)
      const pill = screen.getByTestId('pill')
      expect([text, pill.dataset.tone]).toEqual([text, tone])
      expect([text, pill.querySelector('[data-tag]')!.getAttribute('data-tag')]).toEqual([text, tag])
      expect(pill.textContent).toBe(text)
      unmount()
    }
    // 可以指定
    render(<StatusPill text="随便什么" tone="amber" />)
    expect(screen.getByTestId('pill').dataset.tone).toBe('amber')
  })

  it('六种 status：ok 不出标签；陈旧也不出（横幅已经说了，同一件事只说一遍）；其余都有', () => {
    for (const s of STATUSES) {
      const { container, unmount } = render(<StatusTag status={s} asOf="11-21" reason="原因甲" />)
      if (s === 'ok' || s === 'stale') expect([s, container.textContent]).toEqual([s, ''])
      else expect(container.textContent!.length).toBeGreaterThan(0)
      unmount()
    }
  })
})

describe('陈旧横幅', () => {
  it('写明这是哪天的内容、今天本该看到哪天；是警告（琥珀），带三角图标', () => {
    render(<Banner spec={staleSpec('2026-11-20', '2026-11-23')} />)
    const el = screen.getByTestId('stale-bar')
    expect(within(el).getByTestId('banner-title').textContent).toBe('这是 11-20 的内容，不是今天的')
    expect(el.textContent).toContain('今天应该看到 11-23。')
    expect(el.dataset.banner).toBe('warn')
    expect(el.querySelector('[data-icon]')!.getAttribute('data-icon')).toBe('alert')
    expect(el.getAttribute('role')).toBe('status')
    // 没说"更新后才能记录"：那句只给今日页
    expect(el.textContent).not.toContain('才能记录')
  })
  it('今日页的陈旧横幅多一句，跟着卡上的入口走（D21）：没过截止的等更新，已过截止的是补记', () => {
    render(<Banner spec={staleSpec('2026-11-20', '2026-11-23', 'wait')} />)
    expect(screen.getByTestId('stale-bar').textContent).toContain('今天应该看到 11-23。更新后才能记录。')
    cleanup()
    render(<Banner spec={staleSpec('2026-11-20', '2026-11-23', 'late')} />)
    expect(screen.getByTestId('stale-bar').textContent).toContain('今天应该看到 11-23。现在记录会标为补记。')
    expect(screen.getByTestId('stale-bar').textContent).not.toContain('更新后才能记录')
    cleanup()
    render(<Banner spec={staleSpec('2026-11-20', '2026-11-23', 'both')} />)
    expect(screen.getByTestId('stale-bar').textContent).toContain('没过截止的更新后才能记录，已过截止的现在记录会标为补记。')
  })
  it('不知道今天该看到哪天：只说这是哪天的内容', () => {
    render(<Banner spec={staleSpec('2026-11-20', null)} />)
    expect(screen.getByTestId('stale-bar').textContent).toBe('这是 11-20 的内容，不是今天的')
  })
})

describe('离线横幅', () => {
  it('在线时没有', () => {
    expect(offlineSpec({ online: true, last_sync_at: null })).toBeNull()
    const { container } = render(<PageBanner own={[offlineSpec({ online: true, last_sync_at: null })]} />)
    expect(container.textContent).toBe('')
  })
  it('离线时写出最后同步时刻；是警告，图标和陈旧的不同', () => {
    render(<Banner spec={offlineSpec({ online: false, last_sync_at: '2026-11-26T02:12:00+08:00' }, ZONE)!} />)
    const el = screen.getByTestId('offline-bar')
    expect(within(el).getByTestId('banner-title').textContent).toBe('离线')
    expect(el.textContent).toContain('最后同步 11-26 05:12。')
    expect(el.dataset.banner).toBe('warn')
    expect(el.querySelector('[data-icon]')!.getAttribute('data-icon')).toBe('offline')
  })
  it('今日页的离线横幅多一句：现在可以先记，联网后自动提交', () => {
    render(<Banner spec={offlineSpec({ online: false, last_sync_at: '2026-11-26T02:12:00+08:00' }, ZONE, true)!} />)
    expect(screen.getByTestId('offline-bar').textContent).toContain('最后同步 11-26 05:12。现在可以先记，联网后自动提交。')
  })
  it('从未同步过也说清楚', () => {
    render(<Banner spec={offlineSpec({ online: false, last_sync_at: null })!} />)
    expect(screen.getByTestId('offline-bar').textContent).toContain('从来没有同步成功过')
  })
})

describe('一页最多一条横幅：错误 > 陈旧 > 离线 > 其他', () => {
  const err = errorSpec('failed')
  const stale = staleSpec('2026-11-20', '2026-11-23')
  const off = offlineSpec({ online: false, last_sync_at: null })!
  const other: BannerSpec = { id: 'other-bar', kind: 'warn', rank: RANK.other, title: '别的事' }

  it('pickBanner 按轻重挑，同级取先给的；空的候选跳过', () => {
    // D30：错误 < 手机时间不准 < 数据不是今天的 < 离线 < 其他
    expect(RANK.error < RANK.clock && RANK.clock < RANK.stale && RANK.stale < RANK.offline && RANK.offline < RANK.other).toBe(true)
    expect(pickBanner([other, off, stale, err])!.id).toBe('error-bar')
    expect(pickBanner([other, off, stale])!.id).toBe('stale-bar')
    expect(pickBanner([other, off, null, false, undefined])!.id).toBe('offline-bar')
    expect(pickBanner([other])!.id).toBe('other-bar')
    expect(pickBanner([null, false, undefined])).toBeNull()
    expect(pickBanner([])).toBeNull()
    const other2: BannerSpec = { ...other, id: 'other-2' }
    expect(pickBanner([other, other2])!.id).toBe('other-bar')
  })

  it('PageBanner 只画一条；外壳给的候选和页面自己的并在一起比', () => {
    const { unmount } = render(<PageBanner own={[other, off, stale]} />)
    expect(document.querySelectorAll('[data-banner]')).toHaveLength(1)
    expect(screen.getByTestId('stale-bar')).toBeTruthy()
    unmount()
    const shellErr: BannerSpec = { id: 'save-failed', kind: 'err', rank: RANK.error, title: '记录没能保存到手机上' }
    render(
      <ShellBanners.Provider value={[shellErr]}>
        <PageBanner own={[stale, off]} />
      </ShellBanners.Provider>,
    )
    expect(document.querySelectorAll('[data-banner]')).toHaveLength(1)
    expect(screen.getByTestId('save-failed').dataset.banner).toBe('err')
  })

  it('没有候选时什么都不画', () => {
    const { container } = render(<PageBanner own={[null]} />)
    expect(container.innerHTML).toBe('')
  })
})

describe('空状态', () => {
  it('一个图标、一句标题、最多一句说明；不列原因清单', () => {
    render(<EmptyState title="今天没有需要你做的事" lead="系统正常，下一次更新在明早。" reasons={['不是调仓日', '没有被触发的证伪条件']} />)
    const el = screen.getByTestId('empty-state')
    expect(el.textContent).toBe('今天没有需要你做的事系统正常，下一次更新在明早。')
    expect(screen.queryAllByRole('listitem')).toHaveLength(0)
    expect(el.querySelectorAll('svg')).toHaveLength(1)
  })
  it('Empty 可以在下面带一个入口（"查看原因"）', () => {
    render(
      <Empty title="今天没有候选">
        <span data-testid="extra">x</span>
      </Empty>,
    )
    expect(within(screen.getByTestId('empty-state')).getByTestId('extra')).toBeTruthy()
  })
})

describe('错误态', () => {
  it.each(['failed', 'missing', 'unknown'] as const)('%s：横幅写明不显示旧内容；原因原样留着，在"电脑上的原话"弹层里；没有执行按钮', (kind) => {
    render(
      <>
        <PageBanner own={[errorSpec(kind)]} />
        <ErrorState kind={kind} reason="昨晚的生产没有完成" detail="原文：FAILED step=x rc=2" />
      </>,
    )
    const bar = screen.getByTestId('error-bar')
    expect(bar.textContent).toContain('不显示旧内容')
    // 失败是错误（err 描边加叉），缺失和未知是警告；都不整块反白
    expect(bar.dataset.banner).toBe(kind === 'failed' ? 'err' : 'warn')
    expect(bar.querySelector('[data-icon]')!.getAttribute('data-icon')).toBe(kind === 'failed' ? 'cross' : 'alert')
    const el = screen.getByTestId('error-state')
    expect(el.dataset.kind).toBe(kind)
    // 页面上不写电脑的原话
    expect(el.textContent).not.toContain('昨晚的生产没有完成')
    expect(el.textContent).not.toContain('FAILED')
    // 唯一的按钮是"查看电脑上的原话"，不是执行按钮
    const buttons = screen.getAllByRole('button')
    expect(buttons.map((b) => b.getAttribute('data-testid'))).toEqual(['error-raw'])
    expect(document.querySelectorAll('[data-btn="primary"]')).toHaveLength(0)
    fireEvent.click(buttons[0])
    const sheet = screen.getByTestId('error-raw-sheet')
    expect(sheet.getAttribute('role')).toBe('dialog')
    expect(sheet.getAttribute('aria-modal')).toBe('true')
    expect(sheet.dataset.raw).toBe('1')
    expect(sheet.textContent).toContain('电脑上的原话')
    expect(within(sheet).getByTestId('error-reason').textContent).toBe('昨晚的生产没有完成')
    expect(sheet.textContent).toContain('原文：FAILED step=x rc=2')
    // 能关掉
    fireEvent.click(within(sheet).getByTestId('sheet-ok'))
    expect(screen.queryByTestId('error-raw-sheet')).toBeNull()
  })

  it('errorSpec 的标题和说明可以换（今日页写成"11-23 的数据没有生成"），轻重不变', () => {
    const s = errorSpec('failed', '11-23 的数据没有生成', '今天没有可记录的内容，也不显示旧内容。需要在电脑上重新运行。')
    expect([s.kind, s.rank, s.title]).toEqual(['err', RANK.error, '11-23 的数据没有生成'])
    expect(s.text).toContain('不显示旧内容')
  })
})

describe('某一段的状态行', () => {
  it('正常时不出现', () => {
    const { container } = render(<SectionStateRow name="大脑标记" status="ok" reason={null} />)
    expect(container.textContent).toBe('')
  })
  it('缺失时写出原因', () => {
    render(<SectionStateRow name="大脑标记" status="missing" reason="当天没有生成备忘" />)
    expect(screen.getByTestId('section-state').textContent).toBe('大脑标记：缺失（当天没有生成备忘）')
  })
})

describe('横幅和页面里的提示', () => {
  it('横幅带 status 角色，读屏能读到', () => {
    render(<Banner spec={{ id: 'x-bar', kind: 'warn', rank: RANK.other, title: '提示', text: '说明' }} />)
    expect(screen.getByRole('status').textContent).toBe('提示说明')
  })
  it('页面里的提示（Bar）不算横幅：没有 data-banner；fix 只是一行辅助文字', () => {
    render(
      <>
        <Bar tone="fix" testId="a">
          提示
        </Bar>
        <Bar tone="amber" testId="b">
          留意
        </Bar>
        <Bar tone="strong" testId="c">
          出错
        </Bar>
      </>,
    )
    expect(document.querySelectorAll('[data-banner]')).toHaveLength(0)
    expect(screen.getByTestId('a').textContent).toBe('提示')
    expect(screen.getByTestId('a').tagName).toBe('P')
    expect(screen.getByTestId('b').querySelector('[data-icon]')!.getAttribute('data-icon')).toBe('alert')
    expect(screen.getByTestId('c').querySelector('[data-icon]')!.getAttribute('data-icon')).toBe('cross')
  })
})
