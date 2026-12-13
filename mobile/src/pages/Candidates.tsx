import { useState } from 'react'
import type { SectionDoc, StockDoc, SyncState } from '../contract/types'
import { vSectionDoc, vStockDoc } from '../contract/validate'
import { FixedStatement } from '../components/FixedStatement'
import { DocView, Group, Lead } from '../components/layout'
import { StockName } from '../components/stock'
import { Chevron, Empty, InfoButton } from '../components/ui'
import { load, readDoc, type Bundle, type Clock } from '../data/snapshot'
import { stockFileOf, stockIndex } from '../data/stocks'

// 今日 · 候选（设计第二轮，规格 4.2）。这一页回答：今天名单上有谁，各自多少分。十行一屏。
// 读 research/candidates.json（当天定稿的卡片）。不逐条决定，没有记录按钮；有个股详情文件的行整行可点。
// 按定稿卡片的次序排，不按任何收益重排。固定声明原文在首屏，一行辅助文字。
// "未经验证"只在页头的 ⓘ 弹层里说一次，不再每行一个标签。

/** 四维的固定顺序：基本面、量价、资金、消息 */
export const PILLARS: [string, string][] = [
  ['fundamental', '基本面'],
  ['price', '量价'],
  ['flow', '资金'],
  ['events', '消息'],
]

/** 这只票四维的分数（来自它的个股详情文件）。没有详情文件、或文件里没有四维：null，不画小条，也不写"没有" */
export function pillarScores(bundle: Bundle, ticker: string | null): (number | null)[] | null {
  if (ticker === null) return null
  const d = readDoc<StockDoc>(bundle, 'research', stockFileOf(ticker), vStockDoc)?.env.data
  const dims = d?.pillars?.dims
  if (!dims) return null
  return PILLARS.map(([k]) => (dims[k] && typeof dims[k].score === 'number' ? dims[k].score : null))
}

/** 四维小条：四个 16×4 的小轨道横排；每格的填充比例 = 该维分数 ÷ 100；不给分的那一格是 faint 虚线框 */
function MiniBars({ scores }: { scores: (number | null)[] }) {
  const label = `四项评分：${PILLARS.map(([, name], i) => `${name} ${scores[i] === null ? '不给分' : scores[i]!.toFixed(1)}`).join('，')}`
  return (
    <span role="img" aria-label={label} data-testid="mini-bars" className="flex shrink-0 items-center gap-0.5">
      {scores.map((s, i) =>
        s === null ? (
          <span key={i} data-mini="none" className="h-1 w-4 rounded-[2px] border border-dashed border-faint" />
        ) : (
          <span key={i} data-mini={s} className="h-1 w-4 overflow-hidden rounded-[2px] bg-muted">
            <span className="block h-full bg-accent" style={{ width: `${Math.max(0, Math.min(100, s))}%` }} />
          </span>
        ),
      )}
    </span>
  )
}

export function Candidates({ bundle, clock, sync, localZone, onOpen }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string; onOpen: (ticker: string) => void }) {
  const doc = load<SectionDoc>(bundle, clock, 'research', 'candidates.json', vSectionDoc)
  const idx = stockIndex(bundle)
  const [query, setQuery] = useState('')
  const kw = query.trim().toLowerCase()
  return (
    <div data-testid="candidates" data-view={doc.view.kind}>
      <DocView
        doc={doc}
        sync={sync}
        localZone={localZone}
        head={
          <>
            <Lead
              info={
                <InfoButton label="候选名单说明" title="候选名单" testId="candidates-info">
                  <p className="m-0">名单是当天定稿的版本，之后不改；这里只读，不需要逐条决定。</p>
                  <p className="m-0">合成分是四项评分（基本面、量价、资金、消息）的简单平均。这个算法本身没有经过检验，所以合成分是"未经验证"的。</p>
                  <p className="m-0">名字右边的四个小条依次是这四项的分数；虚线框表示这一项数据不足，不给分。</p>
                </InfoButton>
              }
            >
              当天定稿的名单，只读，不需要逐条决定
            </Lead>
            <FixedStatement />
          </>
        }
      >
        {(d) => {
          if (d.cards.length === 0) return <Empty title="今天没有候选" />
          const indexed = d.cards.map((c, origIdx) => ({ c, origIdx }))
          const shown = kw
            ? indexed.filter(({ c }) => (c.name ?? '').toLowerCase().includes(kw) || (c.ticker ?? '').toLowerCase().includes(kw))
            : indexed
          return (
            <>
              <div className="mx-gutter mb-2.5 flex items-center gap-2">
                <input
                  type="search"
                  data-testid="candidates-search"
                  aria-label="按名称或代码筛选候选"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder={`按名称或代码筛选（共 ${d.cards.length} 只）`}
                  className="min-h-11 w-full rounded-btn border border-line bg-surface px-3 text-t5 text-ink shadow-e1 outline-none focus:border-accent"
                />
                {query ? (
                  <button
                    type="button"
                    data-testid="candidates-search-clear"
                    onClick={() => setQuery('')}
                    className="press min-h-11 min-w-11 shrink-0 rounded-btn border border-line bg-surface px-3 text-t5 text-sub"
                  >
                    清空
                  </button>
                ) : null}
              </div>
              {shown.length === 0 ? (
                <Empty title="没有匹配的候选股票" text="换个名称或代码试试">
                  <button
                    type="button"
                    data-testid="candidates-search-reset"
                    onClick={() => setQuery('')}
                    className="press mt-3 min-h-11 min-w-11 rounded-btn border border-axis bg-surface px-4 text-t5 text-ink"
                  >
                    显示全部
                  </button>
                </Empty>
              ) : (
                <Group testId="candidate-list">
                  {shown.map(({ c, origIdx }) => {
                    const det = c.detail ?? {}
                    const rank = typeof det.rank === 'number' ? det.rank : origIdx + 1
                    const composite = typeof det.composite === 'number' ? det.composite : null
                    const has = c.ticker !== null && idx.has(c.ticker)
                    const scores = has ? pillarScores(bundle, c.ticker) : null
                    const body = (
                      <>
                        <span className="num w-5 shrink-0 text-right text-t5 text-faint">{rank}</span>
                        <span className="min-w-0 flex-1">
                          <StockName name={c.name} ticker={c.ticker} stacked />
                        </span>
                        {scores ? <MiniBars scores={scores} /> : null}
                        <span className="num w-11 shrink-0 text-right text-t3 font-medium text-ink" data-testid="candidate-score">
                          {composite !== null ? (
                            <>
                              <span className="sr-only">合成分 </span>
                              {composite.toFixed(1)}
                            </>
                          ) : (
                            '—'
                          )}
                        </span>
                        {has ? <Chevron /> : <span aria-hidden className="w-[18px] shrink-0" />}
                      </>
                    )
                    // 行高 58（规格写 60）、上下内边距 6：412×790 的首屏要放下顶栏、页头两句和 10 行。60 时第 10 行会被底部导航压住（Judge P3-2）；
                    // 内边距 8 时内容（24 + 18）加边线把行撑到 59，min-h 不起作用，所以内边距也要收
                    const cls = 'flex min-h-[58px] w-full items-center gap-3 border-b border-line px-4 py-1.5 text-left last:border-b-0'
                    return has ? (
                      <button key={c.item_id} type="button" data-testid="candidate" data-detail="1" onClick={() => onOpen(c.ticker!)} className={cls + ' transition-colors hover:bg-muted active:bg-muted'}>
                        {body}
                      </button>
                    ) : (
                      <div key={c.item_id} data-testid="candidate" data-detail="0" className={cls}>
                        {body}
                      </div>
                    )
                  })}
                </Group>
              )}
            </>
          )
        }}
      </DocView>
    </div>
  )
}
