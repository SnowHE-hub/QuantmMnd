import { useEffect, useState } from 'react'
import { useBackLayer } from '../app/backstack'
import type { SyncState } from '../contract/types'
import { Card, DocView, Group, Note, Row, RowButton, SecTitle } from '../components/layout'
import { Empty, Tag } from '../components/ui'
import { ExampleTag } from '../components/stock'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { NO_SECTION, STATUSES, align, headFacts, vExperiments, type ExStatus, type Experiment, type ExperimentsData } from '../data/experiments'

// 记分 · 实验（规格 C15，后端 judge/experiments.json 的 ex-1）。预登记和结果放在一起列，失败的也在。
// 列表按后端给的顺序（登记日期），不按状态或结论排；未达标、未检测到、已偏离的和别的用同一种行，不折叠、不变灰。
// 详情页：页头三项（预登记是否早于代码、事后改动条数、有没有偏离），固定切换条“预登记 | 结果”，两边按节号对齐。
// 横屏左右并排不做（后续项）。judge/ 树随快照整棵同步，这一页不需要另外联网。

type Filter = 'all' | ExStatus
type Side = 'pre' | 'res'

function StatusTag({ e }: { e: Experiment }) {
  return (
    <span className="flex items-center gap-1">
      <Tag testId="ex-status">{e.status}</Tag>
      {e.status_note ? <Tag testId="ex-unparsed">{e.status_note}</Tag> : null}
    </span>
  )
}

function Detail({ e, onBack }: { e: Experiment; onBack: () => void }) {
  useBackLayer(onBack)
  useEffect(() => {
    const main = document.querySelector('[data-testid="shell-main"]')
    if (main) main.scrollTop = 0
  }, [e.key])
  const [side, setSide] = useState<Side>('pre')
  const f = headFacts(e)
  const rows = align(e.prereg_sections, e.result_sections)
  const resShown = e.result === 'visible'
  const matched = rows.filter((r) => r.pre !== null && r.res !== null).length
  return (
    <div data-testid="ex-detail" data-key={e.key}>
      <div className="px-gutter pb-2 pt-3">
        <button type="button" data-testid="ex-back" onClick={onBack} className="min-h-11 min-w-11 text-t4 text-accent">
          ‹ 实验列表
        </button>
        <h1 className="m-0 flex items-center gap-2 text-t2 text-ink">
          <span>
            {e.id} {e.title}
          </span>
          <ExampleTag />
        </h1>
      </div>
      <Card testId="ex-head">
        <div className="flex items-center justify-between gap-2">
          <StatusTag e={e} />
          <span className="num text-t5 text-sub">{e.registered ? `登记 ${e.registered}` : '登记日期没有写明'}</span>
        </div>
        <div className="mt-3 grid grid-cols-3 gap-2">
          <div className="rounded-inner bg-muted px-2.5 py-2">
            <div className="text-t5 text-faint">预登记早于代码</div>
            <div data-testid="ex-before" className="mt-0.5 text-t5 font-medium text-ink">
              {f.before}
            </div>
          </div>
          <div className="rounded-inner bg-muted px-2.5 py-2">
            <div className="text-t5 text-faint">事后改动</div>
            <div data-testid="ex-amend" className="num mt-0.5 text-t5 font-medium text-ink">
              {f.amendments}
            </div>
          </div>
          <div className="rounded-inner bg-muted px-2.5 py-2">
            <div className="text-t5 text-faint">偏离</div>
            <div data-testid="ex-deviated" className="mt-0.5 text-t5 font-medium text-ink">
              {f.deviated}
            </div>
          </div>
        </div>
        <div className="mt-2.5 flex items-center justify-between border-t border-line pt-2 text-t5">
          <span className="text-sub">提交号</span>
          <span className="num text-ink">{e.commit ?? '没有写明'}</span>
        </div>
        <p data-testid="ex-conclusion" className="mb-0 mt-2.5 rounded-inner bg-muted px-3 py-2 text-t4 text-ink">
          {e.conclusion ?? <span className="text-sub">{e.result_note ?? e.conclusion_note ?? '结果文件里没有结论行'}</span>}
        </p>
      </Card>
      <div data-testid="ex-seg" className="sticky top-0 z-10 mx-gutter mb-2 flex rounded-seg bg-muted p-0.5">
        {(['pre', 'res'] as Side[]).map((s) => (
          <button
            key={s}
            type="button"
            aria-pressed={s === side}
            data-side={s}
            onClick={() => setSide(s)}
            className={`seg-cell min-h-11 flex-1 rounded-inner text-t4 ${s === side ? 'bg-seg font-medium text-ink shadow-e1' : 'text-sub'}`}
          >
            {s === 'pre' ? '预登记' : '结果'}
          </button>
        ))}
      </div>
      {resShown && rows.length > 0 ? (
        <p data-testid="ex-align-summary" className="mx-gutter mb-2 mt-0 text-t5 text-sub">
          共 <span className="num">{rows.length}</span> 节，两边按节号对齐 <span className="num">{matched}</span> 节
        </p>
      ) : null}
      {side === 'res' && !resShown ? (
        <Note testId="ex-result-note">{e.result_note}</Note>
      ) : rows.length === 0 ? (
        <Group testId="ex-sections">
          <Row left={<span className="text-sub">没有章节标题</span>} />
        </Group>
      ) : (
        <Group testId="ex-sections">
          {rows.map((r, i) => {
            const s = side === 'pre' ? r.pre : r.res
            const label = r.key ? `${r.key} ` : ''
            return (
              <Row
                key={i}
                testId="ex-section"
                left={s ? <span className={s.level === 3 ? 'pl-3' : ''}>{label + s.title}</span> : <span className="text-sub">{label + NO_SECTION}</span>}
                sub={side === 'pre' && r.pre?.excerpt ? r.pre.excerpt : undefined}
              />
            )
          })}
        </Group>
      )}
      {side === 'res' && resShown ? <Note>结果一边只有章节标题；标题里的数字换成了 #，正文不导出。</Note> : null}
    </div>
  )
}

export function ExperimentsList({
  d,
  onOpen,
  filter: controlledFilter,
  onFilter,
  query: controlledQuery,
  onQuery,
}: {
  d: ExperimentsData
  onOpen: (key: string) => void
  filter?: Filter
  onFilter?: (f: Filter) => void
  query?: string
  onQuery?: (q: string) => void
}) {
  const [innerFilter, setInnerFilter] = useState<Filter>('all')
  const [innerQuery, setInnerQuery] = useState('')
  const filter = controlledFilter ?? innerFilter
  const setFilter = onFilter ?? setInnerFilter
  const query = controlledQuery ?? innerQuery
  const setQuery = onQuery ?? setInnerQuery
  const kw = query.trim().toLowerCase()
  const byStatus = filter === 'all' ? d.experiments : d.experiments.filter((e) => e.status === filter)
  const shown = kw ? byStatus.filter((e) => e.id.toLowerCase().includes(kw) || e.title.toLowerCase().includes(kw) || e.key.toLowerCase().includes(kw)) : byStatus
  const chips: { id: Filter; text: string }[] = [{ id: 'all', text: `全部 ${d.experiments.length}` }, ...STATUSES.map((s) => ({ id: s as Filter, text: `${s} ${d.counts[s]}` }))]
  return (
    <>
      <div className="mx-gutter mb-2 flex items-center gap-2">
        <input
          type="search"
          data-testid="ex-search"
          aria-label="按编号或标题搜索实验"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="按编号或标题搜索实验"
          className="min-h-11 w-full rounded-btn border border-line bg-surface px-3 text-t5 text-ink shadow-e1 outline-none focus:border-accent"
        />
        {query ? (
          <button
            type="button"
            data-testid="ex-search-clear"
            onClick={() => setQuery('')}
            className="press min-h-11 min-w-11 shrink-0 rounded-btn border border-line bg-surface px-3 text-t5 text-sub"
          >
            清空
          </button>
        ) : null}
      </div>
      <div data-testid="ex-filter" className="mx-gutter mb-2.5 flex flex-wrap gap-1.5">
        {chips.map((c) => (
          <button
            key={c.id}
            type="button"
            aria-pressed={c.id === filter}
            data-filter={c.id}
            onClick={() => setFilter(c.id)}
            className={`press min-h-11 rounded-seg border px-3 text-t5 transition-colors ${c.id === filter ? 'border-accent bg-accent-soft font-medium text-accent' : 'border-line bg-surface text-sub hover:bg-muted'}`}
          >
            {c.text}
          </button>
        ))}
      </div>
      {shown.length === 0 ? (
        kw ? (
          <Empty title="没有匹配的实验" text="换个编号或关键词试试" testId="ex-empty">
            <button
              type="button"
              data-testid="ex-search-reset"
              onClick={() => {
                setQuery('')
                setFilter('all')
              }}
              className="press mt-3 min-h-11 min-w-11 rounded-btn border border-axis bg-surface px-4 text-t5 text-ink"
            >
              显示全部
            </button>
          </Empty>
        ) : (
          <Empty title={filter === 'all' ? '预登记目录里没有实验' : `没有“${filter}”的实验`} testId="ex-empty" />
        )
      ) : (
        <Group testId="ex-list">
          {shown.map((e) => (
            <RowButton
              key={e.key}
              testId="ex-row"
              onClick={() => onOpen(e.key)}
              left={
                <span data-status={e.status}>
                  {e.id} {e.title}
                </span>
              }
              right={<StatusTag e={e} />}
              sub={`${e.registered ? `登记 ${e.registered}` : '登记日期没有写明'} · 事后改动 ${e.amendments} 条`}
            />
          ))}
        </Group>
      )}
      {d.unreadable > 0 ? <Note testId="ex-unreadable">有 {d.unreadable} 个文件读不出来或文件名不合规，没有列出</Note> : null}
      <SecTitle>说明</SecTitle>
      <Note>{d.source_note}。状态只从结果文件的结论行解析，解析不出来的写“进行中”并标“状态未解析”。</Note>
    </>
  )
}

export function Experiments({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<ExperimentsData>(bundle, clock, 'judge', 'experiments.json', vExperiments)
  const [open, setOpen] = useState<string | null>(null)
  const [filter, setFilter] = useState<Filter>('all')
  const [query, setQuery] = useState('')
  const cur = open && doc.data ? (doc.data.experiments.find((e) => e.key === open) ?? null) : null
  return (
    <div data-testid="experiments" data-view={doc.view.kind}>
      {cur ? (
        <Detail e={cur} onBack={() => setOpen(null)} />
      ) : (
        <DocView doc={doc} sync={sync} localZone={localZone}>
          {(d) => <ExperimentsList d={d} filter={filter} onFilter={setFilter} query={query} onQuery={setQuery} onOpen={setOpen} />}
        </DocView>
      )}
    </div>
  )
}
