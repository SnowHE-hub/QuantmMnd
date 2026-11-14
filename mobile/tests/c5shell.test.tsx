import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 禁止截图的原生调用换成替身（一律当作已确认打开）
vi.mock('../src/native/privacyScreen', () => ({ useSecureScreen: (): SecureState => 'ok' }))

import { Shell, type HoldingsInput } from '../src/App'
import { MockGateway } from '../src/data/gateway'
import { parseHoldings } from '../src/data/holdings'
import { EXAMPLE } from '../src/fixtures'
import { exampleHoldings } from '../src/fixtures/b5'
import { alwaysUnlocked } from '../src/platform/memory'
import { NOW_OK, ONLINE, P } from './helpers'

// 外壳在每次显示之前查持仓比例版的期限：过了 24 小时，这一次就不画，不等清缓存的那一步（Judge C3 BL-1 的同一条规矩）。

const parsed = parseHoldings(exampleHoldings(P, '2026-11-26T03:31:40+08:00'))
const doc = parsed.ok ? parsed.doc : null

function mount(holdings: () => HoldingsInput, onOverAge: () => void) {
  return render(
    <Shell
      bundle={EXAMPLE.OK}
      cacheGuard={{ overAge: () => false, onOverAge }}
      holdings={holdings}
      sync={ONLINE}
      now={new Date(NOW_OK)}
      gateway={new MockGateway(() => [], () => new Date(NOW_OK))}
      unlocker={alwaysUnlocked}
      banner={null}
      mePanel={() => null}
      settings={() => null}
      initialTab="ledger"
    />,
  )
}

describe('外壳：持仓比例版的期限在显示之前就查', () => {
  it('没过期：画出来', async () => {
    mount(() => ({ doc, note: null, overAge: false }), () => undefined)
    fireEvent.click(screen.getByText('我的持仓'))
    await act(async () => void (await new Promise((r) => setTimeout(r, 20))))
    expect(screen.getAllByTestId('holding-row')).toHaveLength(3)
  })

  it('过了 24 小时：这一次就不画（即使清缓存那一步什么也没做），并叫清缓存', async () => {
    let asked = 0
    mount(() => ({ doc, note: null, overAge: true }), () => void (asked += 1))
    fireEvent.click(within(screen.getByRole('main')).getByText('我的持仓'))
    await act(async () => void (await new Promise((r) => setTimeout(r, 20))))
    expect(screen.queryAllByTestId('holding-row')).toHaveLength(0)
    expect(screen.getByTestId('holdings').dataset.view).toBe('missing')
    expect(asked).toBeGreaterThan(0)
  })
})
