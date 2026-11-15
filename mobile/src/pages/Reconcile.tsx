import type { ReconcileCell, ReconcileSystem, SyncState } from '../contract/types'
import { RECONCILE_CELLS } from '../contract/types'
import { vReconcile } from '../contract/validate'
import { Card, DocView, Group, Note, PageHead, SecTitle } from '../components/layout'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { beijingMdhm } from '../util/time'

// 系统承诺对账（产品方案 5.8 第一栏；后端 B5 的 judge/reconcile_system.json）。
// 最近 20 个交易日每天一格。六种格子用形状加文字区分，不用红绿：按时用蓝色实心圆，其余用灰色、琥珀或深色块的不同形状。
// 只照文件里写的格子显示，不推断；"未运行"不写成"关机"。
// C10：做成日历热力格（每行 5 个交易日），底色只是辅助，靠形状和文字区分；上面一条小图例带各自的天数。

export const CELL_STYLE: Record<ReconcileCell, { glyph: string; cls: string; box: string }> = {
  按时: { glyph: '●', cls: 'text-accent', box: 'bg-accent-soft' },
  晚到: { glyph: '◐', cls: 'text-amber', box: 'bg-amber-soft' },
  补跑: { glyph: '↻', cls: 'text-amber', box: 'bg-amber-soft' },
  失败: { glyph: '✕', cls: 'font-bold text-on-strong', box: 'bg-strong text-on-strong' },
  未运行: { glyph: '–', cls: 'text-faint', box: 'bg-muted' },
  未知: { glyph: '?', cls: 'text-sub', box: 'border border-dashed border-faint bg-surface' },
}

function md(d: string): string {
  return d.slice(5)
}

export function Reconcile({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<ReconcileSystem>(bundle, clock, 'judge', 'reconcile_system.json', vReconcile)
  return (
    <div data-testid="reconcile" data-view={doc.view.kind}>
      <PageHead title="对账：系统承诺" sub="事先说过的，对实际发生的" />
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => (
          <>
            <SecTitle>承诺</SecTitle>
            <Card>
              <ul className="m-0 list-none space-y-1.5 p-0 text-body text-ink">
                {d.promise.map((p) => (
                  <li key={p} className="flex gap-2">
                    <span aria-hidden className="mt-[9px] h-1 w-1 shrink-0 rounded-full bg-accent" />
                    <span>{p}</span>
                  </li>
                ))}
              </ul>
            </Card>
            <SecTitle>
              最近 {d.n_days} 个交易日：按时 {d.on_time} / {d.n_days}
            </SecTitle>
            <Card>
              <div className="flex items-baseline gap-2">
                <span className="num text-display text-ink">
                  {d.on_time}
                  <span className="text-section font-normal text-sub">/{d.n_days}</span>
                </span>
                <span className="text-caption text-sub">天按时</span>
              </div>
              {/* 图例：形状 + 文字 + 天数 */}
              <div data-testid="cell-counts" className="num mt-3 grid grid-cols-3 gap-x-2 gap-y-1.5 text-caption text-ink">
                {RECONCILE_CELLS.map((c) => (
                  <span key={c} className="flex items-center gap-1.5">
                    <span aria-hidden className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-[6px] text-[11px] ${CELL_STYLE[c].box} ${CELL_STYLE[c].cls}`}>
                      {CELL_STYLE[c].glyph}
                    </span>{' '}
                    {c} {typeof d.by_cell[c] === 'number' ? d.by_cell[c] : '没有给出'}
                  </span>
                ))}
              </div>
              <div data-testid="cells" className="mt-3.5 grid grid-cols-5 gap-1.5" role="list" aria-label={`最近 ${d.n_days} 个交易日，每格一天`}>
                {d.days.map((x) => (
                  <div key={x.date} role="listitem" data-testid="cell" data-cell={x.cell} className={`rounded-inner px-1 py-1.5 text-center ${CELL_STYLE[x.cell].box}`}>
                    <div className={`num text-micro ${x.cell === '失败' ? 'text-on-strong' : 'text-sub'}`}>{md(x.date)}</div>
                    <div aria-hidden className={`text-[15px] leading-5 ${CELL_STYLE[x.cell].cls}`}>
                      {CELL_STYLE[x.cell].glyph}
                    </div>
                    <div className={`text-micro ${x.cell === '失败' ? 'text-on-strong' : 'text-ink'}`}>
                      <span className="sr-only">{md(x.date)} </span>
                      {x.cell}
                    </div>
                  </div>
                ))}
              </div>
            </Card>
            <SecTitle>逐日</SecTitle>
            <Group testId="cell-rows">
              {[...d.days].reverse().map((x) => {
                const at = x.arrived_at ? new Date(x.arrived_at) : null
                return (
                  <div key={x.date} className="border-b border-line px-4 py-2.5 text-caption last:border-b-0">
                    <div className="flex items-center gap-2">
                      <span className="num text-ink">{x.date}</span>{' '}
                      <span aria-hidden className={`flex h-5 w-5 items-center justify-center rounded-[6px] text-[11px] ${CELL_STYLE[x.cell].box} ${CELL_STYLE[x.cell].cls}`}>
                        {CELL_STYLE[x.cell].glyph}
                      </span>{' '}
                      <span className="font-medium text-ink">{x.cell}</span>
                      {x.reason ? <span className="text-sub">：{x.reason}</span> : null}
                    </div>
                    <div className="num mt-0.5 text-sub">
                      {at ? `到齐 北京 ${beijingMdhm(at)}` : '没有到齐时刻'} ·{' '}
                      {x.frozen_ok === null || x.frozen_sections === null ? '冻结情况没有给出' : `冻结 ${x.frozen_ok}/${x.frozen_sections} 段${x.frozen_backfilled ? `，其中 ${x.frozen_backfilled} 段补建` : ''}`}
                    </div>
                  </div>
                )
              })}
            </Group>
            {d.frozen_note ? <p className="mx-0 my-1 px-gutter text-caption text-amber">{d.frozen_note}</p> : null}
            {d.cell_note ? <Note>{d.cell_note}</Note> : null}
          </>
        )}
      </DocView>
    </div>
  )
}
