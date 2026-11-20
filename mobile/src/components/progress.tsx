import { useState } from 'react'
import type { ProgressLook, ScoreProgress } from '../contract/types'
import { md } from '../util/time'
import { Sheet } from './ui'

// 记分牌进度轨道（设计第二轮批次 2.4；规格 5.5，导出契约第 4 节，预登记第 19 节）。
// 只画 rowProgressOf 给的块（已经过 2.0 的校验：期数是整数、matured ≤ elapsed、looks 的 at 严格递增且最后一个等于 total）。
// 轨道用 svg 按百分比画，不量容器；已到期 accent 实心，已过未到期 accent 35%（svg 的 fill-opacity，T8 白名单里的图表填充）。
// P3-17：total = 0 不画轨道、不做除法；looks 超过 16 个不逐个画刻度；k 只当序号，位置只按 at。

/** 超过这么多个看点就不逐个画刻度 */
export const MAX_TICKS = 16
/** 已过未到期那一段的填充不透明度 */
export const PENDING_OPACITY = 0.35

/** 到期日：和数据日同年写 MM-DD，跨年写 YY-MM；没有写“待定” */
export function dueShort(due: string | null, year: string | null): string {
  if (!due) return '待定'
  return year && due.slice(0, 4) === year ? md(due) : `${due.slice(2, 4)}-${due.slice(5, 7)}`
}

/** 轨道下面那一行 */
export function nextText(p: ScoreProgress): string {
  const head = `已到期 ${p.matured} 期`
  if (p.next_look === null) return `${head} · 看点都已过`
  return p.next_look.due ? `${head} · 下一个看点 ${p.next_look.due}` : `${head} · 下一个看点日期待定`
}

/** 读屏的一句话（规格 5.5） */
export function progressLabel(object: string, p: ScoreProgress): string {
  const looks = p.looks.map((l) => l.at).join('、')
  const next = p.next_look === null ? '看点都已过' : p.next_look.due ? `下一个看点 ${p.next_look.due}` : '下一个看点日期待定'
  return `${object} 进度：第 ${p.elapsed} 期，共 ${p.total} 期，已到期 ${p.matured} 期；看点在第 ${looks} 期；最少需要 ${p.min_periods} 期；${next}`
}

const pct = (v: number, total: number) => `${(v / total) * 100}%`
const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

/** 360 宽下轨道最窄的宽度（像素）：刻度文字疏密按它换算，不量容器（P3-40） */
export const TRACK_MIN_PX = 296

/**
 * 刻度文字怎么写（P3-39、P3-40）：相邻看点的最小间距 g（按 TRACK_MIN_PX 换算成像素）
 *   g ≥ 32：期数、到期日两行；16 ≤ g < 32：只写期数；g < 16：期数隔一个写一个（最后一个总写），不写到期日。
 *   g < 32 时倒数第二个不写（最后一个右对齐，会和它贴在一起）。
 * 最少期数离最近的看点不到 16 像素（含相等）时不写它的数字，菱形照画。
 */
export function labelPlan(p: ScoreProgress): { due: boolean; showAt: (i: number) => boolean; minText: boolean } {
  const px = (d: number) => (d / p.total) * TRACK_MIN_PX
  const gaps = p.looks.slice(1).map((l, i) => px(l.at - p.looks[i].at))
  const g = gaps.length ? Math.min(...gaps) : Infinity
  const last = p.looks.length - 1
  const near = p.looks.some((l) => px(Math.abs(l.at - p.min_periods)) < 16)
  // 浏览器实测（预登记 21.1）：最后一个右对齐，挤的时候和它前一个会贴在一起（“6064”），所以 g < 32 时倒数第二个不写
  return { due: g >= 32, showAt: (i) => i === last || (i !== last - 1 || g >= 32) && (g >= 16 || i % 2 === 0), minText: !near }
}

export function ProgressTrack({ object, p, year }: { object: string; p: ScoreProgress; /** 记分牌文件 as_of 的年份，用来判断跨年 */ year: string | null }) {
  const [open, setOpen] = useState<ProgressLook | null>(null)
  const drawable = p.total > 0
  const ticks = drawable && p.looks.length <= MAX_TICKS
  const last = p.looks.length - 1
  // P2-5：画图用夹过的值，两段都在轨道里、已到期段不超过已过段；读数照写原始期数
  const m = clamp(p.matured, 0, p.total)
  const e = clamp(p.elapsed, m, p.total)
  const plan = drawable ? labelPlan(p) : null
  return (
    <div data-testid="progress" className="mt-2">
      <div data-testid="progress-readout" className="num text-t5 text-sub">
        第 {p.elapsed} 期 / 共 {p.total} 期
      </div>
      {drawable ? (
        <div role="img" aria-label={progressLabel(object, p)} data-testid="progress-track" className="mt-1">
          <svg width="100%" height="14" className="block overflow-visible" aria-hidden>
            <rect data-part="track" x="0" y="3" width="100%" height="8" rx="4" className="fill-muted" />
            {/* P3-41：半透明的“已过”段从 0 画起、带圆角，实心的“已到期”段叠在上面；已到期为 0 时左端照样是圆角 */}
            <rect data-part="pending" x="0" y="3" width={pct(e, p.total)} height="8" rx="4" className="fill-accent" fillOpacity={PENDING_OPACITY} />
            <rect data-part="matured" x="0" y="3" width={pct(m, p.total)} height="8" rx="4" className="fill-accent" />
            {ticks
              ? p.looks.map((l) => <line key={l.at} data-part="look" data-at={l.at} x1={pct(l.at, p.total)} x2={pct(l.at, p.total)} y1="0" y2="14" className="stroke-ink" strokeWidth="1.5" />)
              : null}
            {p.min_periods <= p.total ? (
              <svg data-part="min" x={pct(p.min_periods, p.total)} y="3" overflow="visible">
                <path d="M0,0L4,4L0,8L-4,4Z" fill="none" className="stroke-ink" strokeWidth="1.5" />
              </svg>
            ) : null}
          </svg>
          {ticks ? (
            <div className="num relative h-11">
              {p.looks.map((l, i) => {
                const end = i === last
                return (
                  <button
                    key={l.at}
                    type="button"
                    data-testid="progress-look"
                    data-at={l.at}
                    aria-label={`第 ${l.k} 段，第 ${l.at} 期，到期日 ${l.due ?? '待定'}`}
                    onClick={() => setOpen(l)}
                    style={end ? { right: 0 } : { left: pct(l.at, p.total) }}
                    className={`absolute top-0 flex min-h-11 min-w-11 flex-col ${end ? 'items-end' : '-translate-x-1/2 items-center'}`}
                  >
                    <span data-testid="progress-at" className="text-micro text-faint">
                      {plan?.showAt(i) ? l.at : ''}
                    </span>
                    {plan?.due ? (
                      <span data-testid="progress-due" className="text-micro text-sub">
                        {dueShort(l.due, year)}
                      </span>
                    ) : null}
                  </button>
                )
              })}
              {p.min_periods <= p.total && plan?.minText ? (
                // 最少期数：和看点的期数写在同一行（规格 5.5 的示意），菱形在它正上方
                <span data-testid="progress-min" className="pointer-events-none absolute top-0 -translate-x-1/2 text-micro text-faint" style={{ left: pct(p.min_periods, p.total) }}>
                  {p.min_periods}
                </span>
              ) : null}
            </div>
          ) : (
            <p data-testid="progress-many" className="mb-0 mt-1 text-t5 text-sub">
              共 {p.looks.length} 个看点，{p.next_look === null ? '都已过' : `下一个在第 ${p.next_look.at} 期`}
            </p>
          )}
        </div>
      ) : null}
      <p data-testid="progress-next" className="mb-0 mt-1 text-t4 text-ink">
        {nextText(p)}
      </p>
      <details data-testid="progress-numbers" className="mt-1">
        <summary className="inline-flex min-h-11 min-w-11 cursor-pointer select-none items-center text-t4 text-accent">查看数字</summary>
        <table className="num w-full border-collapse text-t5">
          <thead>
            <tr>
              <th className="py-1 text-left font-normal text-sub">项目</th>
              <th className="py-1 text-right font-normal text-sub">值</th>
            </tr>
          </thead>
          <tbody>
            {[
              ['现在', `第 ${p.elapsed} 期`],
              ['已到期', `${p.matured} 期`],
              ['共', `${p.total} 期`],
              ['最少期数', `${p.min_periods} 期`],
              ...p.looks.map((l) => [`第 ${l.k} 段`, `第 ${l.at} 期 · ${l.due ?? '待定'}`]),
            ].map(([a, b], i) => (
              <tr key={`${i}-${a}`} className="border-t border-line">
                <td className="py-1.5 text-left text-sub">{a}</td>
                <td className="py-1.5 text-right text-ink">{b}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
      {open ? (
        <Sheet title={`${object} 看点`} onClose={() => setOpen(null)} testId="progress-sheet">
          <p className="m-0" data-testid="progress-sheet-text">
            第 {open.k} 段 · 第 {open.at} 期 · 到期日 {open.due ?? '待定'}
          </p>
        </Sheet>
      ) : null}
    </div>
  )
}
