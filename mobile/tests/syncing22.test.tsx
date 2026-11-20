import { fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 禁止截图的原生调用换成替身（一律当作已确认打开）
vi.mock('../src/native/privacyScreen', () => ({ useSecureScreen: (): SecureState => 'ok' }))

import App, { Shell } from '../src/App'
import { MockGateway } from '../src/data/gateway'
import { EXAMPLE } from '../src/fixtures'
import { patchFile } from '../src/fixtures/build'
import { alwaysUnlocked } from '../src/platform/memory'
import { NOW_OK, ONLINE, P } from './helpers'

// 设计第二轮 · 批次 2.2（预登记 12.1“同步时”）：会话的“正在同步”从 LiveApp 经 Shell 传到纸面页，净值卡整体变淡到 0.5；
// App.tsx 只加这一个属性的传递。示例模式不给，恒为否。合成数据（tests/data/s1_synth）。

const root = join(__dirname, '..')
const S1 = JSON.parse(readFileSync(join(root, 'tests', 'data', 's1_synth', 's1_blocks.json'), 'utf8')) as { paper_short: unknown }
const bundle = patchFile(EXAMPLE.OK, `${P}/judge/paper_summary.json`, (d) => {
  d.data = S1.paper_short
})

function mount(syncing?: boolean) {
  return render(
    <Shell
      bundle={bundle}
      sync={ONLINE}
      now={new Date(NOW_OK)}
      gateway={new MockGateway(() => [], () => new Date(NOW_OK))}
      unlocker={alwaysUnlocked}
      notices={[]}
      mePanel={() => null}
      settings={() => null}
      initialTab="ledger"
      {...(syncing === undefined ? {} : { syncing })}
    />,
  )
}

describe('同步时净值卡变淡（Shell → Paper）', () => {
  it('Shell 的 syncing 为真：纸面页的净值卡有 opacity-50，图照常', () => {
    mount(true)
    expect(screen.getByTestId('paper-nav').className).toContain('opacity-50')
    expect(screen.getByTestId('paper-chart-svg')).toBeTruthy()
  })
  it('为假或不给（示例模式）：没有 opacity-50', () => {
    const a = mount(false)
    expect(screen.getByTestId('paper-nav').className).not.toContain('opacity-50')
    a.unmount()
    mount()
    expect(screen.getByTestId('paper-nav').className).not.toContain('opacity-50')
  })
  it('LiveApp 把会话的 state.syncing 交给 Shell（源码断言：联网会话的同步中状态在测试里挡不住，只查这一处传递）', () => {
    const src = readFileSync(join(root, 'src', 'App.tsx'), 'utf8')
    const live = src.slice(src.indexOf('export function LiveApp('))
    const shell = live.slice(live.indexOf('<Shell'), live.indexOf('/>', live.indexOf('<Shell')))
    expect(shell).toContain('syncing={state.syncing}')
    expect(src.match(/syncing=\{syncing\}/g)).toHaveLength(1)
  })
})

describe('示例模式的纸面文件（预登记 12.3）', () => {
  it('示例场景的纸面 data 就是合成导出的 paper_short（tiers、tier_note、series、series_note 一起换）', () => {
    const ex = JSON.parse(readFileSync(join(root, 'src', 'fixtures', 'paper_s1.json'), 'utf8')) as unknown
    expect(ex).toEqual(S1.paper_short)
    const doc = JSON.parse(EXAMPLE.OK.files[`${P}/judge/paper_summary.json`]) as { data: unknown }
    expect(doc.data).toEqual(S1.paper_short)
  })
  it('示例模式下净值卡标题旁有“示例”标签，图照常画', () => {
    render(<App />)
    fireEvent.click(within(screen.getByRole('navigation')).getByText('持仓'))
    const nav = screen.getByTestId('paper-nav')
    expect(within(nav).getByTestId('example-tag').textContent).toBe('示例')
    expect(screen.getByTestId('paper-chart-svg')).toBeTruthy()
    expect(nav.className).not.toContain('opacity-50')
  })
})
