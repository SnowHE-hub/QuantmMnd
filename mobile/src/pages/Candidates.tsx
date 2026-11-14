import type { SectionDoc, SyncState } from '../contract/types'
import { vSectionDoc } from '../contract/validate'
import { FixedStatement } from '../components/FixedStatement'
import { DocView, PageHead } from '../components/layout'
import { Bar, StatusPill } from '../components/status'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { stockIndex } from '../data/stocks'

// 盘前候选（research/candidates.json，冻结卡片）。不逐条决定，没有记录按钮；每只可以点进个股详情。
// 顶部固定声明。合成分旁边固定标"等权占位，未经验证"。按冻结卡片的次序排，不按任何收益重排。

export function Candidates({ bundle, clock, sync, localZone, onOpen }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string; onOpen: (ticker: string) => void }) {
  const doc = load<SectionDoc>(bundle, clock, 'research', 'candidates.json', vSectionDoc)
  const idx = stockIndex(bundle)
  return (
    <div data-testid="candidates" data-view={doc.view.kind}>
      <PageHead title="盘前候选" sub="冻结时的版本 · 只读 · 不需要逐条决定" />
      <FixedStatement />
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => (
          <>
            {d.cards.length === 0 ? <Bar tone="fix">今天的盘前候选是空的（冻结了，0 只）。</Bar> : null}
            {d.cards.map((c) => {
              const det = c.detail ?? {}
              const rank = typeof det.rank === 'number' ? det.rank : null
              const composite = typeof det.composite === 'number' ? det.composite : null
              const has = c.ticker !== null && idx.has(c.ticker)
              const body = (
                <>
                  <div className="flex justify-between">
                    <span className="font-semibold">
                      {rank !== null ? `${rank}. ` : ''}
                      {c.ticker ?? '代码缺'} {c.name ?? ''}
                    </span>
                    <span className="text-xs text-sub">{c.freeze_state}</span>
                  </div>
                  <p className="mt-1 text-[12.5px]">{c.rationale ?? '冻结卡片上没有写理由'}</p>
                  <p className="num mt-1 text-xs text-sub">
                    {composite !== null ? (
                      <>
                        合成分 {composite.toFixed(1)} <StatusPill text="等权占位，未经验证" tone="grey" /> ·{' '}
                      </>
                    ) : null}
                    证据 {c.evidence_count} 条{has ? ' · 点开看详情 ›' : ' · 没有个股详情文件'}
                  </p>
                </>
              )
              return has ? (
                <button key={c.item_id} type="button" data-testid="candidate" onClick={() => onOpen(c.ticker!)} className="mx-3 my-1.5 block w-[calc(100%-24px)] rounded-xl border border-line bg-paper px-3 py-2.5 text-left">
                  {body}
                </button>
              ) : (
                <div key={c.item_id} data-testid="candidate" className="mx-3 my-1.5 rounded-xl border border-line bg-paper px-3 py-2.5">
                  {body}
                </div>
              )
            })}
          </>
        )}
      </DocView>
    </div>
  )
}
