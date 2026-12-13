import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it } from 'vitest'

// C15 实验页（后端预登记 C15_experiments_page.md 第 6 节；D1 事后改动 32）。全部是合成的示例数据（编号 X1–X6、U16_example，标题带“示例”）。
import App from '../src/App'
import { ExampleMode } from '../src/components/stock'
import { BLINDED, NO_RESULT, NO_SECTION, align, headFacts, vExperiments, type Experiment } from '../src/data/experiments'
import type { Bundle } from '../src/data/snapshot'
import { EXAMPLE } from '../src/fixtures'
import { exampleExperiments } from '../src/fixtures/b5'
import { env, withFile, type J } from '../src/fixtures/build'
import { Experiments } from '../src/pages/Experiments'
import { NOW_OK, ONLINE, P, ZONE, clockOf, findAmounts, findForbidden } from './helpers'
import { APP_TIMEOUT } from './timeouts'

const root = join(__dirname, '..')
const OK = EXAMPLE.OK
const GEN = '2026-11-26T03:31:40+08:00'
const settle = () => act(async () => undefined)
const text = () => document.body.textContent ?? ''
const props = (b: Bundle, now = NOW_OK) => ({ bundle: b, clock: clockOf(b, now), sync: ONLINE, localZone: ZONE })
const data = (): any => JSON.parse(JSON.stringify(exampleExperiments()))
const withEx = (f: (d: any) => void): Bundle => {
  const d = data()
  f(d)
  return withFile(OK, `${P}/judge/experiments.json`, JSON.stringify(env('ok', P, P, GEN, d as J)))
}
const view = () => screen.getByTestId('experiments').dataset.view
const rowsShown = () => screen.getAllByTestId('ex-row').map((r) => r.textContent ?? '')
const open = (id: string) => fireEvent.click(screen.getAllByTestId('ex-row').find((r) => (r.textContent ?? '').startsWith(id))!)

beforeEach(() => cleanup())

describe('解析：ex-1 严格', () => {
  it('示例数据过检查', () => {
    expect(vExperiments(data(), 'data')).toBeNull()
  })
  const bad: [string, (d: any) => void][] = [
    ['条目多一个键', (d) => (d.experiments[0].extra = 1)],
    ['外层多一个键', (d) => (d.rank = [])],
    ['状态不在六种里', (d) => (d.experiments[0].status = '成功')],
    ['counts 与条目对不上', (d) => (d.counts['达标'] = 2)],
    ['blinded 却带结果章节', (d) => (d.experiments[4].result_sections = [{ key: '1', level: 2, title: '结论' }])],
    ['结果标题里有数字', (d) => (d.experiments[0].result_sections[2].title = '判定（24 个检验）')],
    ['结论里有数字', (d) => (d.experiments[1].conclusion = '未达标，p = 0.3')],
    ['已偏离却没标偏离', (d) => (d.experiments[3].deviated = null)],
    ['unparsed 对不上', (d) => (d.unparsed = 0)],
    ['标题里有金额', (d) => (d.experiments[0].title = '本金 987654.32 元')],
  ]
  for (const [label, f] of bad) {
    it(`拒收：${label}`, () => {
      const d = data()
      f(d)
      expect(vExperiments(d, 'data')).not.toBeNull()
      render(<Experiments {...props(withEx(f))} />)
      expect(view()).toBe('failed')
      cleanup()
    })
  }
})

describe('列表：筛选，失败的不折叠、不变灰', () => {
  it('全部 7 条按后端顺序；六种状态各有计数', () => {
    render(<Experiments {...props(OK)} />)
    expect(view()).toBe('ok')
    expect(rowsShown().map((t) => t.split(' ')[0])).toEqual(['X1', 'X2', 'X3', 'X4', 'U16', 'X5', 'X6'])
    const chips = within(screen.getByTestId('ex-filter')).getAllByRole('button').map((b) => b.textContent)
    expect(chips).toEqual(['全部 7', '进行中 2', '达标 1', '未达标 1', '未检测到 1', '未揭盲 1', '已偏离 1'])
  })

  it('按状态筛选', () => {
    render(<Experiments {...props(OK)} />)
    fireEvent.click(screen.getByText('未达标 1'))
    expect(rowsShown().map((t) => t.split(' ')[0])).toEqual(['X2'])
    fireEvent.click(screen.getByText('进行中 2'))
    expect(rowsShown().map((t) => t.split(' ')[0])).toEqual(['X5', 'X6'])
    expect(screen.getByTestId('ex-unparsed').textContent).toBe('状态未解析')
    fireEvent.click(screen.getByText('全部 7'))
    expect(rowsShown()).toHaveLength(7)
  })

  it('失败的行和达标的行用同一种样式，没有灰、没有折叠', () => {
    const { container } = render(<Experiments {...props(OK)} />)
    const rows = screen.getAllByTestId('ex-row')
    const cls = (id: string) => rows.find((r) => (r.textContent ?? '').startsWith(id))!.className
    expect(cls('X2')).toBe(cls('X1'))
    expect(cls('X3')).toBe(cls('X1'))
    expect(cls('X4')).toBe(cls('X1'))
    expect(container.querySelector('details')).toBeNull()
    expect(container.innerHTML).not.toMatch(/opacity-|line-through|grayscale/)
    // 状态标签都是同一种（描边），左边的标题没有任何变灰的类
    expect(new Set(screen.getAllByTestId('ex-status').map((t) => t.dataset.tag))).toEqual(new Set(['outline']))
    expect(rows.every((r) => r.querySelector('[data-status]')!.className === '')).toBe(true)
  })
})

describe('详情页：页头三项、切换条按节号对齐', () => {
  it('页头：预登记早于代码、事后改动条数、偏离', () => {
    render(<Experiments {...props(OK)} />)
    open('X4')
    expect(screen.getByTestId('ex-before').textContent).toBe('文件头自述是')
    expect(screen.getByTestId('ex-amend').textContent).toBe('3 条')
    expect(screen.getByTestId('ex-deviated').textContent).toBe('有')
    fireEvent.click(screen.getByTestId('ex-back'))
    open('X3')
    expect(screen.getByTestId('ex-before').textContent).toBe('文件头没有写明')
    expect(screen.getByTestId('ex-deviated').textContent).toBe('没有写明')
    expect(screen.getByTestId('ex-conclusion').textContent).toBe('未检测到正向差异')
  })

  it('切换条：两边按节号对齐，没有的那一边写固定句', () => {
    render(<Experiments {...props(OK)} />)
    open('X3')
    const seg = screen.getByTestId('ex-seg')
    expect(within(seg).getAllByRole('button').map((b) => b.textContent)).toEqual(['预登记', '结果'])
    const lines = () => screen.getAllByTestId('ex-section').map((r) => r.textContent)
    expect(lines()).toEqual(['1 问题', '2 样本', '3 判定规则', '4 事后改动规则', NO_SECTION])
    fireEvent.click(within(seg).getByText('结果'))
    expect(lines()).toEqual([`1 ${NO_SECTION}`, '2 样本', '3 判定', `4 ${NO_SECTION}`, '附：口径说明'])
  })

  it('align 按节号，不按下标', () => {
    const e = data().experiments[2] as Experiment
    const rows = align(e.prereg_sections, e.result_sections)
    expect(rows.map((r) => [r.key, r.pre?.title ?? null, r.res?.title ?? null])).toEqual([
      ['1', '问题', null],
      ['2', '样本', '样本'],
      ['3', '判定规则', '判定'],
      ['4', '事后改动规则', null],
      [null, null, '附：口径说明'],
    ])
    expect(headFacts({ ...e, deviated: false }).deviated).toBe('没有')
  })

  it('U16 未揭盲、没有结果文件：结果栏是固定句', () => {
    render(<Experiments {...props(OK)} />)
    open('U16')
    expect(screen.getByTestId('ex-conclusion').textContent).toBe(BLINDED)
    fireEvent.click(within(screen.getByTestId('ex-seg')).getByText('结果'))
    expect(screen.getByTestId('ex-result-note').textContent).toBe(BLINDED)
    expect(screen.queryAllByTestId('ex-section')).toHaveLength(0)
    fireEvent.click(screen.getByTestId('ex-back'))
    open('X5')
    fireEvent.click(within(screen.getByTestId('ex-seg')).getByText('结果'))
    expect(screen.getByTestId('ex-result-note').textContent).toBe(NO_RESULT)
  })

  it('示例模式有"示例"标签；没有金额、没有禁用词', () => {
    render(
      <ExampleMode.Provider value={true}>
        <Experiments {...props(OK)} />
      </ExampleMode.Provider>,
    )
    expect(findAmounts(text())).toEqual([])
    expect(findForbidden(text())).toEqual([])
    open('X1')
    expect(screen.getByTestId('example-tag').textContent).toBe('示例')
    expect(findForbidden(text())).toEqual([])
  })
})

describe('入口和状态', () => {
  it('"记分"标签下有"实验"子页', { timeout: APP_TIMEOUT }, async () => {
    render(<App />)
    await settle()
    fireEvent.click(within(screen.getByRole('navigation')).getByText('记分'))
    await settle()
    expect(screen.getByTestId('topbar').textContent).toBe('记分牌实验擂台')
    fireEvent.click(screen.getByTestId('sub-experiments'))
    await settle()
    expect(view()).toBe('ok')
    expect(rowsShown()).toHaveLength(7)
  })

  it('系统返回键从实验详情回到实验列表（Judge P3-1），且保留原有筛选状态并显示对齐摘要', () => {
    render(<Experiments {...props(OK)} />)
    fireEvent.click(within(screen.getByTestId('ex-filter')).getByText(/^达标/))
    expect(rowsShown()).toHaveLength(1)
    open('X1')
    expect(screen.getByTestId('ex-detail')).toBeTruthy()
    expect(screen.getByTestId('ex-align-summary').textContent).toContain('共')
    fireEvent(window, new PopStateEvent('popstate'))
    expect(screen.queryByTestId('ex-detail')).toBeNull()
    expect(screen.getByTestId('ex-list')).toBeTruthy()
    expect(rowsShown()).toHaveLength(1)
  })

  it('搜索框按编号或标题过滤实验，支持清空、无匹配重置，且进详情返回后保留搜索词', () => {
    render(<Experiments {...props(OK)} />)
    expect(rowsShown()).toHaveLength(7)
    const input = screen.getByTestId('ex-search') as HTMLInputElement
    fireEvent.change(input, { target: { value: 'u16' } })
    expect(rowsShown()).toHaveLength(1)
    open('U16')
    expect(screen.getByTestId('ex-detail')).toBeTruthy()
    fireEvent.click(screen.getByTestId('ex-back'))
    expect((screen.getByTestId('ex-search') as HTMLInputElement).value).toBe('u16')
    expect(rowsShown()).toHaveLength(1)

    fireEvent.change(screen.getByTestId('ex-search'), { target: { value: '不存在的关键词' } })
    expect(screen.queryAllByTestId('ex-row')).toHaveLength(0)
    expect(screen.getByTestId('ex-empty').textContent).toContain('没有匹配的实验')
    expect(screen.getByTestId('ex-empty').textContent).not.toContain('预登记目录里没有实验')
    fireEvent.click(screen.getByTestId('ex-search-reset'))
    expect((screen.getByTestId('ex-search') as HTMLInputElement).value).toBe('')
    expect(rowsShown()).toHaveLength(7)

    fireEvent.change(screen.getByTestId('ex-search'), { target: { value: 'U16' } })
    expect(rowsShown()).toHaveLength(1)
    fireEvent.click(screen.getByTestId('ex-search-clear'))
    expect(rowsShown()).toHaveLength(7)
  })

  it('快照里没有这份文件：缺失，不拿别的顶替', () => {
    render(<Experiments {...props(withFile(OK, `${P}/judge/experiments.json`, null))} />)
    expect(view()).toBe('missing')
    expect(screen.queryAllByTestId('ex-row')).toHaveLength(0)
  })
})

describe('源码约束', () => {
  it('实验页和数据模块不碰联网（session.ts、src/net 不改）', () => {
    for (const f of ['src/pages/Experiments.tsx', 'src/data/experiments.ts']) {
      const src = readFileSync(join(root, f), 'utf8')
      expect([f, /from '\.\.\/net\/|from '\.\.\/app\/session'|fetch\(/.test(src)]).toEqual([f, false])
    }
  })
})
