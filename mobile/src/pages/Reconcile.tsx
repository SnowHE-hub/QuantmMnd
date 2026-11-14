import type { ReconcileCell, ReconcileSystem, SyncState } from '../contract/types'
import { RECONCILE_CELLS } from '../contract/types'
import { vReconcile } from '../contract/validate'
import { DocView, PageHead, SecTitle } from '../components/layout'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { beijingMdhm } from '../util/time'

// 系统承诺对账（产品方案 5.8 第一栏；后端 B5 的 judge/reconcile_system.json）。
// 最近 20 个交易日每天一格。六种格子用图标加文字区分，不用红绿：按时用蓝色实心，其余用灰色或琥珀色的不同图形。
// 只照文件里写的格子显示，不推断；"未运行"不写成"关机"。

export const CELL_STYLE: Record<ReconcileCell, { glyph: string; cls: string }> = {
  按时: { glyph: '●', cls: 'text-accent' },
  晚到: { glyph: '◐', cls: 'text-amber' },
  补跑: { glyph: '↻', cls: 'text-amber' },
  失败: { glyph: '✕', cls: 'font-bold text-ink' },
  未运行: { glyph: '–', cls: 'text-sub' },
  未知: { glyph: '?', cls: 'text-sub' },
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
            {d.promise.map((p) => (
              <p key={p} className="px-[14px] text-[12.5px]">
                · {p}
              </p>
            ))}
            <SecTitle>
              最近 {d.n_days} 个交易日：按时 {d.on_time} / {d.n_days}
            </SecTitle>
            <div data-testid="cell-counts" className="flex flex-wrap gap-x-3 gap-y-1 px-[14px] text-xs">
              {RECONCILE_CELLS.map((c) => (
                <span key={c}>
                  <span aria-hidden className={CELL_STYLE[c].cls}>
                    {CELL_STYLE[c].glyph}
                  </span>{' '}
                  {c} {typeof d.by_cell[c] === 'number' ? d.by_cell[c] : '没有给出'}
                </span>
              ))}
            </div>
            <div data-testid="cells" className="mx-3 mt-2 grid grid-cols-5 gap-1">
              {d.days.map((x) => (
                <div key={x.date} data-testid="cell" data-cell={x.cell} className="rounded-md border border-line px-1 py-1 text-center text-[11px]">
                  <div className="num text-sub">{md(x.date)}</div>
                  <div>
                    <span aria-hidden className={CELL_STYLE[x.cell].cls}>
                      {CELL_STYLE[x.cell].glyph}
                    </span>{' '}
                    {x.cell}
                  </div>
                </div>
              ))}
            </div>
            <SecTitle>逐日</SecTitle>
            <div data-testid="cell-rows">
              {[...d.days].reverse().map((x) => {
                const at = x.arrived_at ? new Date(x.arrived_at) : null
                return (
                  <div key={x.date} className="mx-3 border-b border-line py-1.5 text-xs">
                    <span className="num">{x.date}</span>{' '}
                    <span aria-hidden className={CELL_STYLE[x.cell].cls}>
                      {CELL_STYLE[x.cell].glyph}
                    </span>{' '}
                    {x.cell}
                    {x.reason ? <span className="text-sub">：{x.reason}</span> : null}
                    <div className="num text-sub">
                      {at ? `到齐 北京 ${beijingMdhm(at)}` : '没有到齐时刻'} ·{' '}
                      {x.frozen_ok === null || x.frozen_sections === null ? '冻结情况没有给出' : `冻结 ${x.frozen_ok}/${x.frozen_sections} 段${x.frozen_backfilled ? `，其中 ${x.frozen_backfilled} 段补建` : ''}`}
                    </div>
                  </div>
                )
              })}
            </div>
            {d.frozen_note ? <p className="px-[14px] pt-2 text-xs text-amber">{d.frozen_note}</p> : null}
            {d.cell_note ? <p className="px-[14px] pt-2 text-xs text-sub">{d.cell_note}</p> : null}
          </>
        )}
      </DocView>
    </div>
  )
}
