import type { SectionDoc, SyncState } from '../contract/types'
import { vSectionDoc } from '../contract/validate'
import { FixedStatement } from '../components/FixedStatement'
import { IconChevronRight } from '../components/icons'
import { DocView, PageHead } from '../components/layout'
import { Bar, StatusPill } from '../components/status'
import { StockName } from '../components/stock'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { stockIndex } from '../data/stocks'

// 盘前候选（research/candidates.json，冻结卡片）。不逐条决定，没有记录按钮；每只可以点进个股详情。
// 顶部固定声明。合成分旁边固定标"等权占位，未经验证"。按冻结卡片的次序排，不按任何收益重排。
// C10：每只一张卡；名次放在左边的圆里，名称为主、带后缀的代码为辅，合成分放大在右边。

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
                  <div className="flex items-start gap-3">
                    <span className="num mt-0.5 flex h-7 min-w-[28px] shrink-0 items-center justify-center rounded-full bg-muted px-1 text-caption font-semibold text-sub">
                      {rank !== null ? `${rank}. ` : '–'}
                    </span>
                    <div className="min-w-0 flex-1">
                      <StockName name={c.name} ticker={c.ticker} />
                      <div className="mt-0.5 text-micro text-faint">{c.freeze_state}</div>
                    </div>
                    {composite !== null ? (
                      <div className="shrink-0 text-right">
                        <div className="num text-[22px] font-bold leading-7 text-ink">{composite.toFixed(1)}</div>
                        <div className="text-micro text-sub">合成分</div>
                      </div>
                    ) : null}
                  </div>
                  <p className="mb-0 ml-10 mt-2 text-body text-sub">{c.rationale ?? '冻结卡片上没有写理由'}</p>
                  <div className="num ml-10 mt-2 flex flex-wrap items-center gap-y-1 text-caption text-sub">
                    {composite !== null ? (
                      <>
                        <span className="sr-only">合成分 {composite.toFixed(1)}</span>
                        <StatusPill text="等权占位，未经验证" tone="grey" />
                      </>
                    ) : null}
                    <span className="mr-auto">证据 {c.evidence_count} 条</span>
                    {has ? (
                      <span className="inline-flex items-center font-medium text-accent">
                        点开看详情 <IconChevronRight size={14} />
                      </span>
                    ) : (
                      <span className="text-faint">没有个股详情文件</span>
                    )}
                  </div>
                </>
              )
              const cls = 'mx-gutter my-2.5 block w-[calc(100%-32px)] rounded-card bg-surface p-4 text-left shadow-card'
              return has ? (
                <button key={c.item_id} type="button" data-testid="candidate" onClick={() => onOpen(c.ticker!)} className={cls + ' active:bg-muted'}>
                  {body}
                </button>
              ) : (
                <div key={c.item_id} data-testid="candidate" className={cls}>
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
