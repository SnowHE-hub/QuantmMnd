import { useRef, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react'
import type { SyncState } from '../contract/types'
import { Card, DocView, Group, Note, Row, SecTitle } from '../components/layout'
import { Tag } from '../components/ui'
import { ExampleTag } from '../components/stock'
import { nearestIndex, scrubHandlers, useActiveIndex, yScale, type Gesture } from '../components/linechart'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { FIXED_NOTE, arenaAligned, plotMeta, vArena, type ArenaData } from '../data/arena'
import { md } from '../util/time'

// 记分 · 擂台（规格 C16，后端 judge/arena.json 的 ar-1）。先结论和试验次数，再一句固定说明，最后才是曲线。
// 不做排行榜：曲线全部同一种中性色、同样粗细，按后端的固定风格顺序画，不按收益排，不标名次，线尾不标数值。
// 数据截止日陈旧（后端信封标了 stale）时日期用琥珀色。judge/ 树随快照整棵同步，这一页不需要另外联网（联网接通是 C18）。

const W = 340
const H = 186
const PAD_L = 42
const PAD_R = 10
const PAD_T = 10
const PAD_B = 22

export function ArenaBody({ d, stale }: { d: ArenaData; stale: boolean }) {
  const { active, onActive, onRelease, wrap } = useActiveIndex()
  const gesture = useRef<Gesture>(null)
  const svgRef = useRef<SVGSVGElement | null>(null)
  const meta = plotMeta(d.curves, H - PAD_B)
  const aligned = arenaAligned(d.curves)
  const days = aligned.days
  const n = days.length
  const left = PAD_L
  const right = W - PAD_R
  const top = PAD_T
  const bottom = H - PAD_B
  const allVals = aligned.byStyle.flatMap((s) => s.values)
  const { y, ticks } = n > 0 ? yScale(allVals, top, bottom, [1], 2) : { y: () => bottom, ticks: [] as number[] }
  const x = (i: number) => (n <= 1 ? left : left + ((right - left) * i) / (n - 1))
  const lines = d.curves
    .filter((c) => c.points !== null)
    .map((c) => {
      const idxMap = new Map(days.map((day, i) => [day, i]))
      const path = c
        .points!.map((p, i) => `${i ? 'L' : 'M'}${x(idxMap.get(p[0]) ?? 0).toFixed(1)} ${y(p[1]).toFixed(1)}`)
        .join(' ')
      return { style: c.style, d: path }
    })
  const curIdx = active !== null && active >= 0 && active < n ? active : n - 1
  const curDay = n > 0 ? days[curIdx] : null
  const xTicks = n > 0 ? Array.from(new Set([0, Math.floor((n - 1) / 2), n - 1])) : []
  const pick = (e: ReactPointerEvent<SVGRectElement>) => {
    if (n === 0) return
    const rect = svgRef.current?.getBoundingClientRect()
    const px = rect && rect.width > 0 ? ((e.clientX - rect.left) / rect.width) * W : e.clientX - (rect?.left ?? 0)
    onActive(nearestIndex(px, n, left, right))
  }
  const scrub = scrubHandlers(gesture, pick, onActive, onRelease)
  const onKey = (e: KeyboardEvent<SVGSVGElement>) => {
    if (n === 0) return
    if (e.key === 'ArrowLeft') onActive(Math.max(0, curIdx - 1))
    else if (e.key === 'ArrowRight') onActive(Math.min(n - 1, curIdx + 1))
    else if (e.key === 'Escape') onActive(null)
    else return
    e.preventDefault()
  }
  const t = d.trials
  return (
    <>
      <SecTitle>结论</SecTitle>
      <Group testId="ar-conclusions">
        {d.conclusions.map((c) => (
          <Row
            key={c.id}
            testId="ar-conclusion"
            left={
              <span className="font-medium text-ink">
                {c.id} · {c.tier}
              </span>
            }
            right={<Tag testId="ar-status">{c.status}</Tag>}
            sub={c.text ?? c.text_note}
          />
        ))}
      </Group>
      <SecTitle>试验次数</SecTitle>
      <Card testId="ar-trials">
        <div className="num grid grid-cols-3 gap-2">
          <div className="rounded-inner bg-muted px-2.5 py-2">
            <div className="text-t5 text-faint">登记组合</div>
            <div className="mt-0.5 text-t3 font-medium text-ink">{t.registered ?? '—'}</div>
          </div>
          <div className="rounded-inner bg-muted px-2.5 py-2">
            <div className="text-t5 text-faint">实际运行</div>
            <div className="mt-0.5 text-t3 font-medium text-ink">{t.runs ?? '—'}</div>
          </div>
          <div className="rounded-inner bg-muted px-2.5 py-2">
            <div className="text-t5 text-faint">确认性检验</div>
            <div className="mt-0.5 text-t3 font-medium text-ink">{t.confirmatory} 项</div>
          </div>
        </div>
        <p className="mb-0 mt-2.5 text-t5 text-sub">{d.correction_note}</p>
      </Card>
      <p data-testid="ar-fixed" className="mx-gutter my-3 rounded-inner border border-line bg-surface px-3.5 py-2.5 text-t4 font-medium text-ink shadow-e1">
        {FIXED_NOTE}
      </p>
      <SecTitle>曲线</SecTitle>
      <Card testId="ar-chart">
        <div ref={wrap}>
          <div className="flex items-center justify-between gap-2">
            <p data-testid="ar-through" data-stale={stale ? 'yes' : 'no'} className={`num m-0 text-t5 ${stale ? 'text-warn' : 'text-sub'}`}>
              数据截止 {d.data_through}
              {stale ? '（陈旧）' : ''}
            </p>
            {curDay ? (
              <span data-testid="ar-readout-date" className="num text-t5 text-faint">
                {curDay}
                {active === null ? ' · 最新' : ''}
              </span>
            ) : null}
          </div>
          {curDay ? (
            <div data-testid="ar-readout" className="num mt-2 grid grid-cols-5 gap-1.5 rounded-inner bg-muted px-2.5 py-2 text-center">
              {aligned.byStyle.map((s) => {
                const v = s.values[curIdx]
                return (
                  <div key={s.style} data-testid={`ar-readout-${s.style}`}>
                    <div className="text-t5 text-faint">{s.style}</div>
                    <div className="text-t5 font-medium text-ink">{v === null ? '—' : v.toFixed(2)}</div>
                  </div>
                )
              })}
            </div>
          ) : null}
          <svg
            ref={svgRef}
            viewBox={`0 0 ${W} ${H}`}
            tabIndex={0}
            onKeyDown={onKey}
            className="mt-2.5 w-full touch-pan-y select-none text-sub outline-none focus-visible:outline-accent"
            role="img"
            aria-label="各风格的归一化净值，以 1 为起点，按周取样；可左右滑动或方向键查看各周数值"
          >
            {ticks.map((tk) => (
              <g key={tk}>
                <text x={left - 6} y={y(tk)} textAnchor="end" dominantBaseline="middle" className="num fill-faint text-t5">
                  {tk.toFixed(2)}
                </text>
                {Math.abs(tk - 1) > 1e-6 ? <line x1={left} x2={right} y1={y(tk)} y2={y(tk)} className="stroke-line" strokeWidth={1} /> : null}
              </g>
            ))}
            {meta ? (
              <line
                data-testid="ar-baseline"
                x1={left}
                x2={right}
                y1={y(1).toFixed(1)}
                y2={y(1).toFixed(1)}
                className="stroke-axis"
                strokeWidth={1}
                strokeDasharray="3 3"
              />
            ) : null}
            {lines.map((l) => (
              <path
                key={l.style}
                data-testid="ar-line"
                data-style={l.style}
                d={l.d}
                fill="none"
                stroke="currentColor"
                strokeWidth={1.5}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            ))}
            {active !== null && active >= 0 && active < n ? (
              <line data-testid="ar-crosshair" x1={x(active)} x2={x(active)} y1={top} y2={bottom} className="stroke-faint" strokeWidth={1} strokeDasharray="3 3" />
            ) : null}
            {xTicks.map((idx, posIdx) => (
              <text
                key={idx}
                x={x(idx)}
                y={H - 5}
                textAnchor={posIdx === 0 ? 'start' : posIdx === xTicks.length - 1 ? 'end' : 'middle'}
                className="num fill-faint text-t5"
              >
                {md(days[idx])}
              </text>
            ))}
            {n > 0 ? (
              <rect
                data-testid="ar-plot"
                x={left}
                y={top}
                width={Math.max(0, right - left)}
                height={Math.max(0, bottom - top)}
                fill="transparent"
                onPointerDown={scrub.down}
                onPointerMove={scrub.move}
                onPointerUp={scrub.up}
                onPointerCancel={scrub.cancel}
              />
            ) : null}
          </svg>
        </div>
        {meta ? (
          <p data-testid="ar-range" className="num mb-0 mt-1 text-t5 text-sub">
            {meta.firstDay} → {meta.lastDay} · 虚线为起点 1.00 · 纵轴 {meta.lo.toFixed(2)}–{meta.hi.toFixed(2)}
          </p>
        ) : null}
        <p data-testid="ar-legend" className="mb-0 mt-1.5 text-t5 text-sub">
          {d.curves.map((c) => c.style).join(' · ')}（同一种颜色，不区分高低；滑动查看各周）
        </p>
        <details data-testid="ar-numbers" className="mt-2 border-t border-line pt-1">
          <summary className="flex min-h-11 cursor-pointer items-center text-t5 text-accent">查看数字（固定顺序，不排序）</summary>
          <div className="mt-1 space-y-1.5 pb-1 text-t5 text-ink">
            {d.curves.map((c) => {
              if (c.points === null) {
                return (
                  <div key={c.style} className="flex justify-between gap-2 text-sub">
                    <span>{c.style}</span>
                    <span>{c.note}</span>
                  </div>
                )
              }
              const vs = c.points.map((p) => p[1])
              const lo = Math.min(...vs)
              const hi = Math.max(...vs)
              return (
                <div key={c.style} data-testid="ar-num-row" className="flex justify-between gap-2">
                  <span className="font-medium">{c.style}</span>
                  <span className="num text-sub">
                    {c.points.length} 周 · 区间 {lo.toFixed(2)}–{hi.toFixed(2)}
                  </span>
                </div>
              )
            })}
          </div>
        </details>
      </Card>
      {d.curves
        .filter((c) => c.points === null)
        .map((c) => (
          <Note key={c.style} testId="ar-undrawn">
            {c.style}：{c.note}
          </Note>
        ))}
      <SecTitle>说明</SecTitle>
      <Note>{d.curve_note}</Note>
      <Note>{d.order_note}</Note>
    </>
  )
}

export function Arena({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<ArenaData>(bundle, clock, 'judge', 'arena.json', vArena)
  return (
    <div data-testid="arena" data-view={doc.view.kind}>
      <div className="flex items-center gap-2 px-gutter pt-3">
        <ExampleTag />
      </div>
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => <ArenaBody d={d} stale={doc.view.kind === 'stale'} />}
      </DocView>
    </div>
  )
}
