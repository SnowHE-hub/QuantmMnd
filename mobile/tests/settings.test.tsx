import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import type { UsageLog } from '../src/app/usage'
import { FixedStatement } from '../src/components/FixedStatement'
import { ABOUT_LINES, FIXED_STATEMENT } from '../src/copy/words'
import { memoryReminders, noReminders, type Reminders } from '../src/native/reminders'
import { Settings } from '../src/pages/Settings'
import { findAmounts, findForbidden } from './helpers'

const NOW = new Date('2026-11-25T06:13:00+08:00')
const BUILD = { commit: 'abc1234', builtAt: '2026-11-14T00:00:00Z' }
const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 5))))

/** 批次 3（3.3）：进设置的二级页 */
const openSub = (name: 'how' | 'connection' | 'usage' | 'about' | 'version') => fireEvent.click(screen.getByTestId(`settings-row-${name}`))

function show(over: Partial<Parameters<typeof Settings>[0]> = {}) {
  return render(
    <Settings reminders={noReminders} dates={() => ['2026-11-26']} usage={{}} now={NOW} live={false} deviceId={null} queued={0} build={BUILD} gatewayBase={null} {...over} />,
  )
}

describe('设置页：本地提醒和死人开关', () => {
  it('没有原生薄层的环境：不给开关、钟点和保存按钮（设计第二轮：没有的功能不占位，那句说明删了），规则照样能点进去看', () => {
    show()
    expect(screen.getByTestId('reminders-unavailable').textContent).toContain('提醒是怎么工作的')
    expect(screen.getByTestId('settings-row-how')).toBeTruthy()
    expect(screen.queryByTestId('reminders-enabled')).toBeNull()
    expect(screen.queryByTestId('reminder-time')).toBeNull()
    expect(screen.queryByTestId('deadman-time')).toBeNull()
    expect(screen.queryByTestId('reminders-save')).toBeNull()
  })

  it('从没设过：开关是关的，钟点先填缺省值 07:40 和 09:00', async () => {
    show({ reminders: memoryReminders() })
    await settle()
    expect((screen.getByTestId('reminders-enabled') as HTMLInputElement).checked).toBe(false)
    expect((screen.getByTestId('reminder-time') as HTMLInputElement).value).toBe('07:40')
    expect((screen.getByTestId('deadman-time') as HTMLInputElement).value).toBe('09:00')
  })

  it('已有的设置读回来显示', async () => {
    const r = memoryReminders(undefined, true)
    await r.configure({ enabled: true, reminder: '06:50', deadman: '08:10' })
    show({ reminders: r })
    await settle()
    expect((screen.getByTestId('reminders-enabled') as HTMLInputElement).checked).toBe(true)
    expect((screen.getByTestId('reminder-time') as HTMLInputElement).value).toBe('06:50')
    expect((screen.getByTestId('deadman-time') as HTMLInputElement).value).toBe('08:10')
  })

  it('改了就保存：钟点、开关和日期名单一起交给原生薄层', async () => {
    const r = memoryReminders(undefined, true)
    show({ reminders: r, dates: () => ['2026-11-26', '2026-11-27'] })
    await settle()
    fireEvent.click(screen.getByTestId('reminders-enabled'))
    fireEvent.change(screen.getByTestId('reminder-time'), { target: { value: '07:35' } })
    fireEvent.change(screen.getByTestId('deadman-time'), { target: { value: '08:45' } })
    // 批次 3（3.3）：开关和时间即时保存，没有“保存”按钮；保存成功不出提示（规格 4.10）
    await settle()
    expect(r.calls.filter((c) => c.op === 'configure').pop()!.arg).toEqual({ enabled: true, reminder: '07:35', deadman: '08:45', dates: ['2026-11-26', '2026-11-27'] })
    expect(screen.queryByTestId('reminders-msg')).toBeNull()
    expect(r.calls.some((c) => c.op === 'requestPermission')).toBe(false)
  })

  it('死人开关不晚于提醒：不保存，写明原因', async () => {
    const r = memoryReminders(undefined, true)
    show({ reminders: r })
    await settle()
    fireEvent.change(screen.getByTestId('deadman-time'), { target: { value: '07:00' } })
    await settle()
    // 设计第二轮：界面上不出现“死人开关”，这一行叫“没收到数据时提醒我”
    expect(screen.getByTestId('reminders-msg').textContent).toContain('"没收到数据时提醒我"的时间要晚于提醒时刻')
    expect(screen.getByTestId('reminders-msg').textContent).not.toContain('死人开关')
    expect(r.calls.filter((c) => c.op === 'configure')).toHaveLength(0)
  })

  it('打开提醒而系统不允许通知：这时才问一次；没给就明说到点也不会出现', async () => {
    const r = memoryReminders(undefined, false)
    show({ reminders: r })
    await settle()
    expect(r.calls.some((c) => c.op === 'requestPermission')).toBe(false)
    fireEvent.click(screen.getByTestId('reminders-enabled'))
    await settle()
    expect(r.calls.filter((c) => c.op === 'requestPermission')).toHaveLength(1)
    expect(screen.getByTestId('reminders-blocked').textContent).toContain('系统没有允许通知，提醒到点也不会出现')
    // 用户之后点了允许
    r.allow(true)
    fireEvent.click(screen.getByTestId('reminders-allow'))
    await settle()
    expect(screen.queryByTestId('reminders-blocked')).toBeNull()
  })

  it('关着提醒时改钟点：照样保存，但不问通知权限、不出提示', async () => {
    const r = memoryReminders(undefined, false)
    show({ reminders: r })
    await settle()
    fireEvent.change(screen.getByTestId('reminder-time'), { target: { value: '07:45' } })
    await settle()
    expect(r.calls.filter((c) => c.op === 'configure').pop()!.arg).toMatchObject({ enabled: false, reminder: '07:45' })
    expect(r.calls.some((c) => c.op === 'requestPermission')).toBe(false)
    expect(screen.queryByTestId('reminders-msg')).toBeNull()
    expect(screen.queryByTestId('reminders-blocked')).toBeNull()
  })

  it('保存失败：如实说没有保存成功', async () => {
    const r: Reminders = { ...memoryReminders(undefined, true), configure: async () => Promise.reject(new Error('x')) }
    show({ reminders: r })
    await settle()
    fireEvent.change(screen.getByTestId('reminder-time'), { target: { value: '07:45' } })
    await settle()
    // C10：提示条的三角从文字换成了 SVG 图标。核对提示条的语气、三角图标本身（Judge C10 的 G-2）和原文
    const msg = screen.getByTestId('reminders-msg')
    expect(msg.dataset.tone).toBe('amber')
    const icon = msg.querySelector('[data-icon]') as HTMLElement
    expect(icon.dataset.icon).toBe('alert')
    expect(icon.querySelector('svg')!.getAttribute('data-icon-name')).toBe('alert')
    expect(msg.textContent).toBe('没有保存成功')
  })

  it('D15：保存时把补提醒的日子也交给原生薄层；页面上写明"下一个交易日早上还没决定完再提醒一次"', async () => {
    const r = memoryReminders(undefined, true)
    show({ reminders: r, dates: () => ['2026-11-28'], followups: () => ['2026-11-30:2026-11-28'] })
    await settle()
    fireEvent.click(screen.getByTestId('reminders-enabled'))
    await settle()
    expect(r.calls.filter((c) => c.op === 'configure').pop()!.arg).toMatchObject({ enabled: true, dates: ['2026-11-28'], followups: ['2026-11-30:2026-11-28'] })
    expect(r.followups()).toEqual(['2026-11-30:2026-11-28'])
    openSub('how')
    const line = screen.getByTestId('reminders-followup').textContent!
    expect(line).toContain('周五（或节前最后一个交易日）的待决定项')
    expect(line).toContain('下一个交易日早上还有没决定的，再提醒一次')
    expect(line).toContain('记完了，就不再提醒')
    expect(line).toContain('条数按手机上一次数出来的算')
    // 这一行在"什么时候提醒"下面，不带任何数字、代码、金额
    expect(line).not.toMatch(/[0-9]/)
  })

  it('P3-1：手上没有日历（算出的名单是空的）时保存：只改开关和钟点，不把空名单交给原生，原来的名单还在', async () => {
    const r = memoryReminders(undefined, true)
    await r.configure({ enabled: false, reminder: '07:40', deadman: '09:00' }, ['2026-11-28'], ['2026-11-30:2026-11-28'])
    r.calls.length = 0
    show({ reminders: r, dates: () => [], followups: () => [] })
    await settle()
    fireEvent.click(screen.getByTestId('reminders-enabled'))
    await settle()
    const arg = r.calls.filter((c) => c.op === 'configure').pop()!.arg as { enabled: boolean; dates?: string[]; followups?: string[] }
    expect(arg.enabled).toBe(true)
    expect(arg.dates).toBeUndefined()
    expect(arg.followups).toBeUndefined()
    expect(r.dates()).toEqual(['2026-11-28'])
    expect(r.followups()).toEqual(['2026-11-30:2026-11-28'])
  })

  it('C11：页面上写清规则：提醒只在有待决定时发、0 条不发、写条数、本地数不经服务器；死人开关保留', async () => {
    show({ reminders: memoryReminders() })
    await settle()
    openSub('how')
    const t = screen.getByTestId('reminders-explain').textContent!
    expect(t).toContain('有待决定才发')
    expect(t).not.toContain('死人开关')
    expect(t).toContain('0 条待决定：到点就不提醒')
    // C11.1：锁屏上只显示公开版本；拆成三个小列表
    expect(t).toContain('锁屏上只显示"QuantMind：有待决定事项"，不带条数')
    for (const id of ['reminders-when', 'reminders-when-not', 'reminders-limits']) expect(screen.getByTestId(id)).toBeTruthy()
    expect(t).toContain('"QuantMind：今天有 3 条待决定，请打开查看"')
    expect(t).toContain('本地通知不经过任何服务器')
    expect(t).toContain('没有代码、价格、金额')
    expect(t).toContain('"QuantMind：到现在还没有同步到今天的数据，系统可能缺席。请打开查看"')
    expect(t).toContain('不精确闹钟')
  })
})

describe('设置页：使用镜', () => {
  const day = (opens: number, opensTrading: number, ms = 600000, msTrading = 0) => ({ opens, opensTrading, ms, msTrading })

  it('还没有记录：写"还没有记录"，不写 0%', () => {
    show()
    openSub('usage')
    const t = screen.getByTestId('usage').textContent!
    expect(t).toContain('最近 7 天打开0 次')
    expect(t).toContain('其中在北京交易时段没有记录')
    expect(t).toContain('停留没有记录')
    expect(t).not.toContain('%')
    expect(screen.queryByTestId('usage-warn')).toBeNull()
  })

  it('次数、占比、停留分钟数', () => {
    const usage: UsageLog = { '2026-11-24': day(8, 1, 25 * 60000, 3 * 60000), '2026-11-25': day(2, 0, 5 * 60000, 0), '2026-11-10': day(99, 99) }
    show({ usage })
    openSub('usage')
    const t = screen.getByTestId('usage').textContent!
    expect(t).toContain('最近 7 天打开10 次')
    expect(t).toContain('1 次，占 10%')
    expect(t).toContain('30 分钟，其中交易时段 3 分钟')
    expect(screen.queryByTestId('usage-warn')).toBeNull()
    expect(screen.queryByTestId('usage-note')).toBeNull()
  })

  it('交易时段占比高于 20%：一行说明；刚好 20% 不提', () => {
    const { unmount } = show({ usage: { '2026-11-25': day(10, 3) } })
    openSub('usage')
    expect(screen.getByTestId('usage-note').textContent).toContain('占 30%，高于观察期的目标 20%')
    expect(screen.queryByTestId('usage-warn')).toBeNull()
    unmount()
    show({ usage: { '2026-11-25': day(10, 2) } })
    openSub('usage')
    expect(screen.queryByTestId('usage-note')).toBeNull()
  })

  it('超过 40%：提示可能在把你往盯盘的方向带；刚好 40% 只是说明', () => {
    const { unmount } = show({ usage: { '2026-11-25': day(10, 5) } })
    openSub('usage')
    const w = screen.getByTestId('usage-warn')
    expect(w.textContent).toContain('有 50% 的打开发生在交易时段，超过了 40%')
    expect(w.dataset.tone).toBe('amber')
    expect(screen.queryByTestId('usage-note')).toBeNull()
    unmount()
    show({ usage: { '2026-11-25': day(10, 4) } })
    openSub('usage')
    expect(screen.queryByTestId('usage-warn')).toBeNull()
    expect(screen.getByTestId('usage-note')).toBeTruthy()
  })

  it('写明只记在这台手机上、不上传', () => {
    show()
    openSub('usage')
    expect(screen.getByTestId('usage').textContent).toContain('只记在这台手机上，不上传')
  })
})

describe('设置页：重新配对和本机清空', () => {
  it('示例模式：没有设备，也没有清空的按钮', () => {
    show()
    expect(screen.getByTestId('device-none')).toBeTruthy()
    expect(screen.queryByTestId('wipe')).toBeNull()
    expect(screen.queryByTestId('repair')).toBeNull()
  })

  it('联网模式下没有给清空的做法：同样不出按钮', () => {
    show({ live: true, deviceId: 'd000000000001' })
    expect(screen.queryByTestId('wipe')).toBeNull()
  })

  it.each([
    ['repair', '清空并重新配对', '回到配对页'],
    ['wipe', '清空这台手机', '什么都不剩'],
  ] as const)('%s：点一下只是打开确认；确认里写明清什么、不能撤销、电脑那边还要吊销；再点才真的清', async (which, goText, tail) => {
    const calls: string[] = []
    show({ live: true, deviceId: 'd000000000001', onForget: async (w) => void calls.push(w) })
    // 批次 3（3.3）：设备编号挪到 版本 二级页（诊断信息）；重新配对、清空是两行，点开是底部弹层
    expect(screen.queryByTestId('forget-confirm')).toBeNull()
    fireEvent.click(screen.getByTestId(which))
    expect(calls).toEqual([])
    const c = screen.getByTestId('forget-confirm')
    expect(c.textContent).toContain('设备密钥、缓存、待发的记录、使用计数和提醒设置全部清掉，不能撤销')
    expect(c.textContent).toContain(tail)
    expect(c.textContent).toContain('要在电脑上吊销这台设备')
    expect(within(c).queryByTestId('forget-queued')).toBeNull()
    expect(screen.getByTestId('forget-go').textContent).toBe(goText)
    fireEvent.click(screen.getByTestId('forget-go'))
    await settle()
    expect(calls).toEqual([which])
  })

  it('可以反悔：点"不清了"什么都不发生', () => {
    const calls: string[] = []
    show({ live: true, deviceId: 'd1', onForget: async (w) => void calls.push(w) })
    fireEvent.click(screen.getByTestId('wipe'))
    fireEvent.click(screen.getByTestId('forget-cancel'))
    expect(screen.queryByTestId('forget-confirm')).toBeNull()
    expect(calls).toEqual([])
  })

  it('还有待发的记录：确认里写明这些记录会丢、账本里不会有', () => {
    show({ live: true, deviceId: 'd1', queued: 3, onForget: async () => undefined })
    fireEvent.click(screen.getByTestId('repair'))
    expect(screen.getByTestId('forget-queued').textContent).toContain('另有 3 条没有记进账本的记录：待发 3 条、需处理 0 条、被电脑拒绝 0 条')
    expect(screen.getByTestId('forget-queued').textContent).toContain('清掉之后这些都会丢失')
  })

  it('Judge C4 I-3：确认里分别写出待发、需处理、被拒的条数；三类都没有时写明没有', () => {
    show({ live: true, deviceId: 'd1', queued: 1, unfinished: { queued: 1, stuck: 2, rejected: 4 }, onForget: async () => undefined })
    fireEvent.click(screen.getByTestId('wipe'))
    expect(screen.getByTestId('forget-queued').textContent).toContain('另有 7 条没有记进账本的记录：待发 1 条、需处理 2 条、被电脑拒绝 4 条')
    cleanup()
    show({ live: true, deviceId: 'd1', queued: 0, unfinished: { queued: 0, stuck: 0, rejected: 1 }, onForget: async () => undefined })
    fireEvent.click(screen.getByTestId('repair'))
    expect(screen.getByTestId('forget-queued').textContent).toContain('被电脑拒绝 1 条')
    cleanup()
    show({ live: true, deviceId: 'd1', queued: 0, unfinished: { queued: 0, stuck: 0, rejected: 0 }, onForget: async () => undefined })
    fireEvent.click(screen.getByTestId('repair'))
    expect(screen.queryByTestId('forget-queued')).toBeNull()
    expect(screen.getByTestId('forget-none').textContent).toContain('没有待发、需处理或被拒的记录')
  })

  it('点了确认之后按钮不能再点第二次', async () => {
    let n = 0
    show({ live: true, deviceId: 'd1', onForget: () => new Promise(() => void (n += 1)) })
    fireEvent.click(screen.getByTestId('wipe'))
    fireEvent.click(screen.getByTestId('forget-go'))
    fireEvent.click(screen.getByTestId('forget-go'))
    await settle()
    expect(n).toBe(1)
    expect((screen.getByTestId('forget-go') as HTMLButtonElement).disabled).toBe(true)
  })
})

describe('设置页：版本和构建、关于和声明', () => {
  it('版本号、提交号、构建时刻、模式、网关地址', () => {
    show({ live: true, deviceId: 'd1', gatewayBase: 'https://gw.example:8443', onForget: async () => undefined })
    openSub('version')
    const t = screen.getByTestId('build-info').textContent!
    expect(t).toContain('设备编号d1')
    expect(t).toContain('版本0.1.0')
    expect(t).toContain('abc1234 · 2026-11-14T00:00:00Z')
    expect(t).toContain('联网（连家里的电脑）')
    expect(t).toContain('https://gw.example:8443')
  })

  it('示例模式：写明是示例数据、安装包里没有网关地址', () => {
    show()
    openSub('version')
    const t = screen.getByTestId('build-info').textContent!
    expect(t).toContain('示例数据')
    expect(t).toContain('这个安装包里没有')
  })

  it('固定声明逐字照产品方案，出现在关于和声明里', () => {
    show()
    openSub('about')
    expect(FIXED_STATEMENT).toBe('本系统目前没有任何前瞻证据表明它能带来超额收益。首个判定看点是 2027-03-04，届时大概率仍是证据不足。')
    // 设计第二轮：去掉了前面的 ※ 装饰，元素的文字恰好就是原文
    expect(screen.getByTestId('fixed-statement').textContent).toBe(FIXED_STATEMENT)
    expect(screen.getAllByTestId('fixed-statement')).toHaveLength(1)
    const about = screen.getByTestId('about').textContent!
    for (const l of ABOUT_LINES) expect(about).toContain(l)
    expect(about).toContain('不构成投资建议')
    expect(about).toContain('它不下单')
  })

  it('固定声明组件不接受改写：没有任何参数', () => {
    expect(FixedStatement.length).toBe(0)
    const { container } = render(<FixedStatement />)
    expect(container.textContent).toBe(FIXED_STATEMENT)
    expect(container.querySelector('[role="note"]')).not.toBeNull()
  })

  it('整页没有禁用词，没有金额', async () => {
    show({
      reminders: memoryReminders(),
      live: true,
      deviceId: 'd1',
      queued: 2,
      onForget: async () => undefined,
      usage: { '2026-11-25': { opens: 10, opensTrading: 6, ms: 1, msTrading: 1 } },
    })
    await settle()
    fireEvent.click(screen.getByTestId('wipe'))
    const t = screen.getByTestId('settings').textContent!
    expect(findForbidden(t)).toEqual([])
    expect(findAmounts(t)).toEqual([])
  })
})

describe('C4 新增的文件：不用红绿', () => {
  it('设置页和固定声明的类名里没有红、绿、涨跌色', () => {
    const root = join(__dirname, '..', 'src')
    for (const f of [join('pages', 'Settings.tsx'), join('components', 'FixedStatement.tsx')]) {
      const s = readFileSync(join(root, f), 'utf8')
      expect([f, /\b(bg|text|border)-(ok|bad|red|green|emerald|rose|lime)(-|\b)|#(f00|0f0|ff0000|00ff00)/i.test(s)]).toEqual([f, false])
    }
    expect(readdirSync(join(root, 'pages'))).toContain('Settings.tsx')
  })
})
