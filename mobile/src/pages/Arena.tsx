import type { SyncState } from '../contract/types'
import { Card, DocView, Group, Note, Row, SecTitle } from '../components/layout'
import { Tag } from '../components/ui'
import { ExampleTag } from '../components/stock'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { FIXED_NOTE, plot, vArena, type ArenaData } from '../data/arena'

// 记分 · 擂台（规格 C16，后端 judge/arena.json 的 ar-1）。先结论和试验次数，再一句固定说明，最后才是曲线。
// 不做排行榜：曲线全部同一种中性色、同样粗细，按后端的固定风格顺序画，不按收益排，不标名次，线尾不标数值。
// 数据截止日陈旧（后端信封标了 stale）时日期用琥珀色。judge/ 树随快照整棵同步，这一页不需要另外联网（联网接通是 C18）。

const W = 320
const H = 160

export function ArenaBody({ d, stale }: { d: ArenaData; stale: boolean }) {
  const lines = plot(d.curves, W, H)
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
              <span>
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
        <p className="m-0 text-t4 text-ink">
          登记 <span className="num">{t.registered ?? '—'}</span> 个组合，实际运行 <span className="num">{t.runs ?? '—'}</span> 次；确认性检验{' '}
          <span className="num">{t.confirmatory}</span> 项
        </p>
        <p className="mb-0 mt-2 text-t5 text-sub">{d.correction_note}</p>
      </Card>
      <p data-testid="ar-fixed" className="mx-gutter my-3 text-t4 font-medium text-ink">
        {FIXED_NOTE}
      </p>
      <SecTitle>曲线</SecTitle>
      <Card testId="ar-chart">
        <p data-testid="ar-through" data-stale={stale ? 'yes' : 'no'} className={`num m-0 text-t5 ${stale ? 'text-warn' : 'text-sub'}`}>
          数据截止 {d.data_through}
          {stale ? '（陈旧）' : ''}
        </p>
        <svg viewBox={`0 0 ${W} ${H}`} className="mt-2 w-full text-sub" role="img" aria-label="各风格的归一化净值，以 1 为起点，按周取样">
          {lines.map((l) => (
            <path key={l.style} data-testid="ar-line" data-style={l.style} d={l.d} fill="none" stroke="currentColor" strokeWidth={1.5} />
          ))}
        </svg>
        <p data-testid="ar-legend" className="mb-0 mt-2 text-t5 text-sub">
          {d.curves.map((c) => c.style).join(' · ')}（同一种颜色，不区分高低）
        </p>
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
