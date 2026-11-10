import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Bar, EmptyState, ErrorState, OfflineBar, SectionStateRow, StaleBar, StatusPill, StatusTag } from '../src/components/status'
import { STATUSES } from '../src/contract/types'
import { ZONE } from './helpers'

describe('状态标签', () => {
  it('只有灰色和琥珀色两种', () => {
    for (const text of ['证据不足', '待验证', '只计数', '重算版', '补建', '陈旧（截至 11-21）', '缺失（原因）', '失败', '未知', '检测到', '随便什么']) {
      const { unmount } = render(<StatusPill text={text} />)
      expect(['grey', 'amber']).toContain(screen.getByTestId('pill').dataset.tone)
      unmount()
    }
  })

  it('待验证、陈旧、缺失用琥珀色；证据不足用灰色', () => {
    render(<StatusPill text="待验证" />)
    expect(screen.getByText('待验证').dataset.tone).toBe('amber')
    render(<StatusPill text="证据不足" />)
    expect(screen.getByText('证据不足').dataset.tone).toBe('grey')
  })

  it('六种 status 都有对应显示；ok 不出标签', () => {
    for (const s of STATUSES) {
      const { container, unmount } = render(<StatusTag status={s} asOf="11-21" reason="原因甲" />)
      if (s === 'ok') expect(container.textContent).toBe('')
      else expect(container.textContent!.length).toBeGreaterThan(0)
      unmount()
    }
  })
})

describe('陈旧条', () => {
  it('写明这是哪天的内容、今天本该看到哪天', () => {
    render(<StaleBar asOf="2026-11-20" expected="2026-11-23" />)
    const t = screen.getByTestId('stale-bar').textContent!
    expect(t).toContain('以下是 11-20 的内容，不是今天的')
    expect(t).toContain('今天应该看到 11-23')
  })
  it('带上服务器给的原因', () => {
    render(<StaleBar asOf="2026-11-20" expected="2026-11-23" reason="昨夜的生产没有完成" />)
    expect(screen.getByTestId('stale-bar').textContent).toContain('昨夜的生产没有完成')
  })
})

describe('离线条', () => {
  it('在线时不出现', () => {
    const { container } = render(<OfflineBar sync={{ online: true, last_sync_at: null }} />)
    expect(container.textContent).toBe('')
  })
  it('离线时写出最后联系时刻', () => {
    render(<OfflineBar sync={{ online: false, last_sync_at: '2026-11-26T02:12:00+08:00' }} localZone={ZONE} />)
    expect(screen.getByTestId('offline-bar').textContent).toContain('联系不上家里的电脑。最后联系：本地 11-26 05:12')
  })
  it('从未联系过也说清楚', () => {
    render(<OfflineBar sync={{ online: false, last_sync_at: null }} />)
    expect(screen.getByTestId('offline-bar').textContent).toContain('还没有成功联系过')
  })
})

describe('空状态', () => {
  it('写出标题、说明和每一条原因', () => {
    render(<EmptyState title="今天没有需要你做的事" lead="系统正常，以下是原因：" reasons={['不是调仓日', '没有被触发的证伪条件']} />)
    const t = screen.getByTestId('empty-state').textContent!
    expect(t).toContain('今天没有需要你做的事')
    expect(t).toContain('不是调仓日')
    expect(t).toContain('没有被触发的证伪条件')
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
  })
})

describe('错误态', () => {
  it.each(['failed', 'missing', 'unknown'] as const)('%s：原因原样显示，写明不显示旧内容，没有任何按钮', (kind) => {
    render(<ErrorState kind={kind} reason="昨晚的生产没有完成" detail="原文：FAILED step=x rc=2" />)
    const el = screen.getByTestId('error-state')
    expect(el.dataset.kind).toBe(kind)
    expect(el.textContent).toContain('昨晚的生产没有完成')
    expect(el.textContent).toContain('不拿旧内容顶替')
    expect(el.textContent).toContain('FAILED step=x rc=2')
    expect(screen.queryAllByRole('button')).toHaveLength(0)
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

describe('横条', () => {
  it('带 status 角色，读屏能读到', () => {
    render(<Bar tone="amber">提示</Bar>)
    expect(screen.getByRole('status').textContent).toBe('提示')
  })
})
