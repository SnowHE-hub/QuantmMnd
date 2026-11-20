import { fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { MAX_TICKS, dueShort } from '../src/components/progress'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { patchFile } from '../src/fixtures/build'
import { Scoreboard } from '../src/pages/Scoreboard'
import { NOW_OK, ONLINE, P, ZONE, clockOf } from './helpers'

// 设计第二轮 · 批次 2.4：记分牌进度轨道（规格 5.5；导出契约第 4 节；预登记第 19 节）。
// 样例是 S1 导出代码在合成世界里导出的 ENS20、ENS63 两行（tests/data/s1_synth），边界样例在用例里改出并写明怎么改的。

const root = join(__dirname, '..')
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type J = any
const S1 = JSON.parse(readFileSync(join(root, 'tests', 'data', 's1_synth', 's1_blocks.json'), 'utf8')) as { scoreboard_rows: { object: string; progress: J; progress_note: string }[] }
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x)) as T
const FILE = `${P}/judge/scoreboard.json`
const sample = (object: string) => clone(S1.scoreboard_rows.find((r) => r.object === object)!)

/** 记分牌的行按对象名换上 progress 和 progress_note（改出的样例由 edit 改） */
function withProgress(edit: (o: string, p: J) => J = (_, p) => p, b: Bundle = EXAMPLE.OK): Bundle {
  return patchFile(b, FILE, (d) => {
    for (const r of (d.data as J).rows as J[]) {
      const s = sample(r.object)
      r.progress = edit(r.object, s.progress)
      r.progress_note = s.progress_note
    }
  })
}
const show = (b: Bundle) => render(<Scoreboard bundle={b} clock={clockOf(b, NOW_OK)} sync={ONLINE} localZone={ZONE} />)
const card = (object: string) => screen.getAllByTestId('score-row').find((c) => c.textContent!.startsWith(object))!
const part = (c: HTMLElement, name: string) => c.querySelector(`[data-part="${name}"]`)!
const looks = (c: HTMLElement) => within(c).queryAllByTestId('progress-look')

describe('19.3：ENS20、ENS63（合成导出原样）', () => {
  it('ENS20：读数、两段、四个刻度、跨年的到期日、菱形、下一行', () => {
    show(withProgress())
    const c = card('ENS20')
    expect(within(c).getByTestId('progress-readout').textContent).toBe('第 4 期 / 共 64 期')
    expect(part(c, 'matured').getAttribute('width')).toBe('0%')
    expect(part(c, 'pending').getAttribute('x')).toBe('0%')
    expect(part(c, 'pending').getAttribute('width')).toBe(`${(4 / 64) * 100}%`)
    expect(part(c, 'pending').getAttribute('fill-opacity')).toBe('0.35')
    expect(Array.from(c.querySelectorAll('[data-part="look"]')).map((l) => l.getAttribute('x1'))).toEqual(['25%', '50%', '75%', '100%'])
    const btns = looks(c)
    expect(btns).toHaveLength(4)
    expect(btns[3].className).toContain('items-end')
    expect(btns[3].getAttribute('style')).toContain('right: 0')
    expect(btns[0].getAttribute('style')).toContain('left: 25%')
    expect(within(c).getAllByTestId('progress-due').map((x) => x.textContent)).toEqual(['27-02', '待定', '待定', '待定'])
    expect(part(c, 'min').getAttribute('x')).toBe(`${(26 / 64) * 100}%`)
    expect(within(c).getByTestId('progress-next').textContent).toBe('已到期 0 期 · 下一个看点 2027-02-24')
  })

  it('ENS63：两个刻度在 50%、100%；下一个看点日期待定', () => {
    show(withProgress())
    const c = card('ENS63')
    expect(Array.from(c.querySelectorAll('[data-part="look"]')).map((l) => l.getAttribute('x1'))).toEqual(['50%', '100%'])
    expect(within(c).getByTestId('progress-next').textContent).toBe('已到期 0 期 · 下一个看点日期待定')
  })

  it('点刻度：弹层写第几段、第几期、到期日', () => {
    show(withProgress())
    fireEvent.click(looks(card('ENS20'))[0])
    expect(screen.getByTestId('progress-sheet-text').textContent).toBe('第 4 段 · 第 16 期 · 到期日 2027-02-24')
  })

  it('读屏：ENS20 的 aria-label 原文', () => {
    show(withProgress())
    expect(within(card('ENS20')).getByTestId('progress-track').getAttribute('aria-label')).toBe(
      'ENS20 进度：第 4 期，共 64 期，已到期 0 期；看点在第 16、32、48、64 期；最少需要 26 期；下一个看点 2027-02-24',
    )
  })

  it('查看数字：现在、已到期、共、最少期数，再逐个看点', () => {
    show(withProgress())
    const rows = Array.from(within(card('ENS20')).getByTestId('progress-numbers').querySelectorAll('tbody tr')).map((r) => Array.from(r.children).map((x) => x.textContent))
    expect(rows).toEqual([
      ['现在', '第 4 期'],
      ['已到期', '0 期'],
      ['共', '64 期'],
      ['最少期数', '26 期'],
      ['第 4 段', '第 16 期 · 2027-02-24'],
      ['第 8 段', '第 32 期 · 待定'],
      ['第 12 段', '第 48 期 · 待定'],
      ['第 16 段', '第 64 期 · 待定'],
    ])
  })

  it('颜色：只有 accent、muted、ink 这类，没有红绿和警告色', () => {
    show(withProgress())
    const html = card('ENS20').querySelector('[data-testid="progress"]')!.innerHTML
    expect(html).not.toMatch(/pnl|warn|-up\b|-down\b/)
    expect(part(card('ENS20'), 'track').getAttribute('class')).toBe('fill-muted')
    expect(part(card('ENS20'), 'matured').getAttribute('class')).toBe('fill-accent')
  })
})

describe('19.3：改出的样例', () => {
  it('matured = 3、elapsed = 5：实心 3/64，半透明从 3/64 起宽 2/64', () => {
    show(withProgress((o, p) => (o === 'ENS20' ? { ...p, matured: 3, elapsed: 5 } : p)))
    const c = card('ENS20')
    expect(part(c, 'matured').getAttribute('width')).toBe(`${(3 / 64) * 100}%`)
    expect(part(c, 'pending').getAttribute('x')).toBe(`${(3 / 64) * 100}%`)
    expect(part(c, 'pending').getAttribute('width')).toBe(`${(2 / 64) * 100}%`)
    expect(within(c).getByTestId('progress-next').textContent).toBe('已到期 3 期 · 下一个看点 2027-02-24')
  })
  it('next_look 为空：看点都已过', () => {
    show(withProgress((o, p) => (o === 'ENS20' ? { ...p, next_look: null } : p)))
    expect(within(card('ENS20')).getByTestId('progress-next').textContent).toBe('已到期 0 期 · 看点都已过')
  })
  it('同年的到期日写 MM-DD', () => {
    show(withProgress((o, p) => (o === 'ENS20' ? { ...p, looks: [{ ...p.looks[0], due: '2026-12-01' }, ...p.looks.slice(1)] } : p)))
    expect(within(card('ENS20')).getAllByTestId('progress-due')[0].textContent).toBe('12-01')
    expect([dueShort('2026-12-01', '2026'), dueShort('2027-02-24', '2026'), dueShort(null, '2026')]).toEqual(['12-01', '27-02', '待定'])
  })
})

describe('19.2：P3-17 的三条', () => {
  it('P3-17：total = 0（改出：looks 只有 at 0）：不画轨道、不做除法，读数照写，页面没有 NaN、Infinity', () => {
    show(withProgress((o, p) => (o === 'ENS20' ? { ...p, elapsed: 0, matured: 0, total: 0, looks: [{ k: 1, at: 0, due: null }], next_look: null } : p)))
    const c = card('ENS20')
    expect(within(c).queryByTestId('progress-track')).toBeNull()
    expect(within(c).getByTestId('progress').querySelector('svg')).toBeNull()
    expect(within(c).getByTestId('progress-readout').textContent).toBe('第 0 期 / 共 0 期')
    expect(within(c).getByTestId('progress-next').textContent).toBe('已到期 0 期 · 看点都已过')
    expect(document.body.innerHTML).not.toMatch(/NaN|Infinity/)
  })

  const manyLooks = (n: number) => (o: string, p: J) =>
    o === 'ENS20' ? { ...p, total: n * 4, looks: Array.from({ length: n }, (_, i) => ({ k: i + 1, at: (i + 1) * 4, due: null })), next_look: { k: 1, at: 4, due: null } } : p
  it(`P3-17：${MAX_TICKS} 个看点逐个画`, () => {
    show(withProgress(manyLooks(16)))
    expect(looks(card('ENS20'))).toHaveLength(16)
    expect(card('ENS20').querySelectorAll('[data-part="look"]')).toHaveLength(16)
    expect(within(card('ENS20')).queryByTestId('progress-many')).toBeNull()
  })
  it('P3-17：17 个看点不逐个画，写“共 17 个看点”；查看数字照样逐个列', () => {
    show(withProgress(manyLooks(17)))
    const c = card('ENS20')
    expect(looks(c)).toHaveLength(0)
    expect(c.querySelectorAll('[data-part="look"]')).toHaveLength(0)
    expect(within(c).getByTestId('progress-many').textContent).toBe('共 17 个看点，下一个在第 4 期')
    expect(within(c).getByTestId('progress-numbers').querySelectorAll('tbody tr')).toHaveLength(4 + 17)
  })
  it('P3-17：k 不递增（改出：4、2、12、8）：位置仍按 at，段数原样显示', () => {
    const ks = [4, 2, 12, 8]
    show(withProgress((o, p) => (o === 'ENS20' ? { ...p, looks: p.looks.map((l: J, i: number) => ({ ...l, k: ks[i] })), next_look: { ...p.next_look, k: 4 } } : p)))
    const c = card('ENS20')
    expect(Array.from(c.querySelectorAll('[data-part="look"]')).map((l) => l.getAttribute('x1'))).toEqual(['25%', '50%', '75%', '100%'])
    fireEvent.click(looks(c)[1])
    expect(screen.getByTestId('progress-sheet-text').textContent).toBe('第 2 段 · 第 32 期 · 到期日 待定')
  })
})

describe('块是 null 或校验不过', () => {
  it('progress 为 null：不画，显示 progress_note；块校验不过（matured > elapsed）也一样', () => {
    show(withProgress((o, p) => (o === 'ENS20' ? null : { ...p, matured: 9 })))
    for (const o of ['ENS20', 'ENS63']) {
      expect(within(card(o)).queryByTestId('progress')).toBeNull()
      expect(within(card(o)).getByTestId('progress-note').textContent).toBe(S1.scoreboard_rows[0].progress_note)
    }
  })
})

describe('示例模式（预登记 19.3）', () => {
  it('示例记分牌的 ENS20、ENS63 两行带着样例的 progress（progress_note 是 null：导出原文里有禁用词，见预登记 19.4）；轨道照常，ENS20 第一个看点写“27-02”', () => {
    const rows = (JSON.parse(EXAMPLE.OK.files[FILE]) as { data: { rows: J[] } }).data.rows
    for (const o of ['ENS20', 'ENS63']) {
      const r = rows.find((x) => x.object === o)
      expect([o, r.progress, r.progress_note]).toEqual([o, sample(o).progress, null])
    }
    show(EXAMPLE.OK)
    expect(within(card('ENS20')).getAllByTestId('progress-due')[0].textContent).toBe('27-02')
    expect(within(card('ENS63')).getByTestId('progress-track')).toBeTruthy()
  })
})
