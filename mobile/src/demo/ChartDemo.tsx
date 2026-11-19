import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { Card } from '../components/layout'
import { SeriesChart, type ChartSeries } from '../components/linechart'
import { Tag } from '../components/ui'
import { md } from '../util/time'
import '../styles/index.css'

// 图表基础件的演示页（设计第二轮批次 2.1，只用于开发和截图）。
// 数据是这里按固定公式合成的，不是任何账户的真实数据，也不是后端导出的；页面上标"示例（合成数据）"。
// 应用代码不引用这个文件，正式构建只有 index.html 一个入口，所以它不进正式包。
// 2.2 接上后端导出的序列以后，纸面页用的是导出的数据，不是这里的。

export const DEMO_MARK = '图表基础件演示（合成数据）'

/** 从 2026-08-26 起的 n 个工作日 */
function days(n: number): string[] {
  const out: string[] = []
  const d = new Date(Date.UTC(2026, 7, 26))
  while (out.length < n) {
    const w = d.getUTCDay()
    if (w !== 0 && w !== 6) out.push(d.toISOString().slice(0, 10))
    d.setUTCDate(d.getUTCDate() + 1)
  }
  return out
}
/** 合成的归一化净值：起点 1，按固定步长起伏（确定的，不用随机数） */
function walk(n: number, drift: number, wave: number, phase: number): number[] {
  return Array.from({ length: n }, (_, i) => Math.round((1 + drift * i + wave * Math.sin(i / 6 + phase) - wave * Math.sin(phase)) * 10000) / 10000)
}

const N = 60
const DATES = days(N)
const SERIES: ChartSeries[] = [
  { key: 'c1', name: '一档对照', color: 's1', style: 'dash', values: walk(N, -0.0001, 0.006, 1.2) },
  { key: 'c2', name: '二档对照', color: 's2', style: 'dash', values: walk(N, -0.00012, 0.006, 1.4) },
  { key: 'c3', name: '三档对照', color: 's3', style: 'dash', values: walk(N, -0.00008, 0.005, 1.6) },
  { key: 'bm', name: '基准', color: 's-neutral', style: 'thin', values: walk(N, -0.00015, 0.008, 2.2) },
  { key: 'a1', name: '一档', color: 's1', style: 'solid', values: walk(N, 0.0004, 0.008, 0), endDot: true },
  { key: 'a2', name: '二档', color: 's2', style: 'solid', values: walk(N, 0.0003, 0.009, 0.6), endDot: true },
  { key: 'a3', name: '三档', color: 's3', style: 'solid', values: walk(N, 0.00015, 0.007, 0.3), endDot: true },
]

function Demo() {
  return (
    // 外层的上下留白用行内样式：tailwind 不扫 src/demo/（Judge P3-4），这里的类名只能用应用里已经有的
    <div className="mx-auto max-w-[480px] bg-bg" style={{ minHeight: '100%', paddingTop: 16, paddingBottom: 16 }}>
      <div className="mx-gutter mb-2 flex items-center gap-2 px-1">
        <h1 className="m-0 text-t2 text-ink">图表基础件</h1>
        <Tag>示例</Tag>
      </div>
      <p className="mx-gutter mb-3 mt-0 px-1 text-t5 text-sub">{DEMO_MARK}：坐标、读数行、十字线、查看数字。按住图左右滑动看某一天。</p>
      <Card>
        <div className="mb-2 flex items-baseline justify-between">
          <span className="text-t3 font-medium text-ink">净值</span>
          <span className="num text-t5 text-sub">
            {md(DATES[0])} 至 {md(DATES[N - 1])} · 起点 1.00
          </span>
        </div>
        <SeriesChart
          dates={DATES}
          series={SERIES}
          baseline={1}
          head={['账户', '对照']}
          rows={[
            { key: 'r1', name: '一档', cells: ['a1', 'c1'] },
            { key: 'r2', name: '二档', cells: ['a2', 'c2'] },
            { key: 'r3', name: '三档', cells: ['a3', 'c3'] },
            { key: 'r4', name: '基准', cells: ['bm'] },
          ]}
          tableKeys={['a1', 'a2', 'a3', 'bm']}
          testId="demo"
        />
      </Card>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Demo />
  </StrictMode>,
)
