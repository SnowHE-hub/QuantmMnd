import { useState } from 'react'
import type { ReconcileCell, ReconcileDay, ReconcileSystem, SyncState } from '../contract/types'
import { RECONCILE_CELLS } from '../contract/types'
import { vReconcile } from '../contract/validate'
import { Card, DocView, Lead } from '../components/layout'
import { InfoButton, Sheet } from '../components/ui'
import { shown } from '../copy/display'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { beijingHm } from '../util/time'

// 记录 · 对账（规格 4.7；后端 B5 的 judge/reconcile_system.json）。这一页回答：系统最近有没有按时把东西准备好。
// 最近 20 个交易日每天一格（每行 5 天）。六种格子用形状区分，不用红绿；"失败"是 err 描边加叉，深浅两套都不整块反白。
// 只照文件里写的格子显示，不推断。状态名不写在格子里（图例里有，读屏标签里有）。
// 逐日明细默认折叠，展开后只列不是"按时"的日子。

export const CELL_STYLE: Record<ReconcileCell, { glyph: string; cls: string; box: string }> = {
  按时: { glyph: '●', cls: 'text-accent', box: 'bg-muted' },
  晚到: { glyph: '◐', cls: 'text-warn-mark', box: 'bg-warn-soft' },
  补跑: { glyph: '↻', cls: 'text-warn-mark', box: 'bg-warn-soft' },
  失败: { glyph: '✕', cls: 'text-err', box: 'border-1.5 border-err bg-surface' },
  未运行: { glyph: '–', cls: 'text-faint', box: 'bg-muted' },
  未知: { glyph: '?', cls: 'text-faint', box: 'border border-dashed border-faint bg-surface' },
}

/** 格子里的日期：只写"日"，月初那格写"11-02" */
function dayLabel(d: string, i: number, all: { date: string }[]): string {
  return i === 0 || all[i - 1].date.slice(5, 7) !== d.slice(5, 7) ? d.slice(5) : d.slice(8)
}

/** 一格（批次 3，规格 4.7）：是按钮，点开底部弹层看那一天的明细；只写文件里有的字段 */
function Cell({ x, label }: { x: ReconcileDay; label: string }) {
  const [open, setOpen] = useState(false)
  const at = x.arrived_at ? new Date(x.arrived_at) : null
  return (
    <>
      <button
        type="button"
        aria-label={`${x.date.slice(5)}，${x.cell}`}
        data-testid="cell"
        data-cell={x.cell}
        onClick={() => setOpen(true)}
        className={`press flex min-h-14 flex-col items-center justify-center rounded-inner transition-colors ${x.cell === '失败' || x.cell === '未知' ? '' : 'border border-transparent hover:border-axis '} ${CELL_STYLE[x.cell].box}`}
      >
        <span aria-hidden className={`text-t4 ${CELL_STYLE[x.cell].cls}`}>
          {CELL_STYLE[x.cell].glyph}
        </span>
        <span aria-hidden className="num text-t5 text-sub">
          {label}
        </span>
      </button>
      {open ? (
        <Sheet title={`${x.date.slice(5)} · ${x.cell}`} onClose={() => setOpen(false)} testId="cell-sheet">
          {x.cell === '未运行' ? (
            // P3-48：没有运行的日子只写一句，不写“没有到齐”和 0/0
            <p className="m-0" data-testid="cell-sheet-not-run">
              这天没有运行。
            </p>
          ) : (
            <p className="num m-0" data-testid="cell-sheet-arrived">
              {at ? `到齐：北京 ${beijingHm(at)}` : '没有到齐'}
            </p>
          )}
          {x.cell !== '未运行' && x.frozen_ok !== null && x.frozen_sections !== null ? (
            <p className="num m-0" data-testid="cell-sheet-frozen">
              定稿 {x.frozen_ok} / {x.frozen_sections} 项{x.frozen_backfilled ? `，其中 ${x.frozen_backfilled} 项是补建的` : '，没有补建'}
            </p>
          ) : null}
          {x.reason ? (
            <p className="m-0" data-testid="cell-sheet-reason">
              {shown(x.reason)}
            </p>
          ) : null}
        </Sheet>
      ) : null}
    </>
  )
}

export function Reconcile({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<ReconcileSystem>(bundle, clock, 'judge', 'reconcile_system.json', vReconcile)
  return (
    <div data-testid="reconcile" data-view={doc.view.kind}>
      <DocView
        doc={doc}
        sync={sync}
        localZone={localZone}
        raw={(d) => [d.frozen_note, d.cell_note, ...d.promise].filter((x): x is string => Boolean(x))}
        head={
          <Lead
            info={
              <InfoButton label="对账说明" title="系统事先说过的" testId="reconcile-info">
                <p className="m-0">每个交易日，数据在结果可见前到齐。</p>
                <p className="m-0">每一项当天定稿；定稿不是事后补的。</p>
                <p className="m-0">"未运行"只说明运行记录里没有这一天，说明不了原因。</p>
              </InfoButton>
            }
          >
            系统每天是否按时备好数据
          </Lead>
        }
      >
        {(d) => {
          const off = [...d.days].reverse().filter((x) => x.cell !== '按时')
          return (
            <>
              <Card>
                <div className="flex items-baseline gap-2" data-testid="on-time">
                  <span className="num text-t1 text-ink">
                    {d.on_time} / {d.n_days}
                  </span>
                  <span className="text-t4 text-sub">天按时</span>
                </div>
                {d.n_days > 0 && Number.isFinite(d.on_time) ? (
                  <div className="mt-2 h-1.5 w-full overflow-hidden rounded-[3px] bg-muted" aria-hidden="true">
                    <div
                      data-testid="reconcile-bar"
                      className="h-full rounded-[3px] bg-accent"
                      style={{ width: `${Math.max(0, Math.min(100, Math.round((d.on_time / d.n_days) * 100)))}%` }}
                    />
                  </div>
                ) : null}
                {/* 图例：形状 + 文字 + 天数 */}
                <div data-testid="cell-counts" className="num mt-3 grid grid-cols-3 gap-x-2 gap-y-1.5 text-t5 text-ink">
                  {RECONCILE_CELLS.map((c) => (
                    <span key={c} className="flex items-center gap-1.5">
                      <span aria-hidden className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-tag ${CELL_STYLE[c].box} ${CELL_STYLE[c].cls}`}>
                        {CELL_STYLE[c].glyph}
                      </span>{' '}
                      {c} {typeof d.by_cell[c] === 'number' ? d.by_cell[c] : '—'}
                    </span>
                  ))}
                </div>
                {/* P3-49：容器是 group，读屏能念出“最近 N 个交易日，每格一天” */}
                <div data-testid="cells" role="group" className="mt-3.5 grid grid-cols-5 gap-1.5" aria-label={`最近 ${d.n_days} 个交易日，每格一天`}>
                  {d.days.map((x, i) => (
                    <Cell key={x.date} x={x} label={dayLabel(x.date, i, d.days)} />
                  ))}
                </div>
                <details data-testid="cell-rows" className="mt-2">
                  <summary className="flex min-h-11 cursor-pointer items-center text-t4 text-accent">逐日明细</summary>
                  {off.length === 0 ? <p className="m-0 text-t5 text-sub">这 {d.n_days} 天都按时。</p> : null}
                  {off.map((x) => {
                    const at = x.arrived_at ? new Date(x.arrived_at) : null
                    return (
                      <div key={x.date} data-testid="cell-row" className="border-t border-line py-2.5 text-t5">
                        <div className="flex items-center gap-2">
                          <span className="num text-ink">{x.date.slice(5)}</span>
                          <span aria-hidden className={`flex h-5 w-5 items-center justify-center rounded-tag ${CELL_STYLE[x.cell].box} ${CELL_STYLE[x.cell].cls}`}>
                            {CELL_STYLE[x.cell].glyph}
                          </span>
                          <span className="text-ink">{x.cell}</span>
                          {x.reason ? <span className="text-sub">{shown(x.reason)}</span> : null}
                        </div>
                        {at || x.frozen_sections ? (
                          <div className="num mt-0.5 text-sub">
                            {at ? `到齐 ${beijingHm(at)}` : '没有到齐'}
                            {x.frozen_ok === null || x.frozen_sections === null ? '' : ` · 定稿 ${x.frozen_ok} / ${x.frozen_sections} 项${x.frozen_backfilled ? `，其中 ${x.frozen_backfilled} 项是补的` : ''}`}
                          </div>
                        ) : null}
                      </div>
                    )
                  })}
                </details>
              </Card>
            </>
          )
        }}
      </DocView>
    </div>
  )
}
