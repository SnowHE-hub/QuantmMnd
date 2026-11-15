import { useEffect, useRef } from 'react'
import { actionText } from '../data/action'
import type { PillarDim, StockDoc, StockOnList, SyncState } from '../contract/types'
import { vStockDoc } from '../contract/validate'
import { DivergingBar, EmptyTrack, HBar, NumbersTable } from '../components/charts'
import { FixedStatement } from '../components/FixedStatement'
import { IconChevronLeft } from '../components/icons'
import { Card, DocView, Note, PageHead, SecTitle } from '../components/layout'
import { Bar, StatusPill } from '../components/status'
import { StockName } from '../components/stock'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { stockFileOf, stockIndex } from '../data/stocks'

// 个股详情（产品方案 5.2；后端 B5 的 research/stock_<代码>.json）。
// 顺序：页头和固定声明 → 一、为什么在名单上（冻结时的版本）→ 二、四维拆解（当日评分，不是冻结版）→ 三、什么能证明这是错的（三层）。
// 四维合成分旁边固定标"等权占位，未经验证"。没有数据的层写明原因，不留空白。没有走势、没有价位、没有任何金额。
// C10：四维拆解画成横向条形（0 到 100 分，一个数轴），子项贡献也画成条形；每张图都有"查看数字"。
// C10.1（Judge C-1、C-2、建议 7）：
//   子项贡献整页用同一个刻度（所有维度里贡献绝对值的最大值），一律画正负条，用中性色，和分数条区分开；
//   贡献旁边不再标 ↑↓（那是特征的常规方向，不是贡献的正负），常规方向只写在"查看数字"表里；
//   "等权占位，未经验证"在这一页只出现一次（合成分旁的标签）；服务器的说明和它逐字相同时不再重复显示。

const PILLAR_ORDER = ['fundamental', 'price', 'flow', 'events']

/** 盘前候选卡片细节里页面认得的几项；别的键不显示 */
const DETAIL_LABELS: [string, string, (v: unknown) => string | null][] = [
  ['rank', '排名', (v) => (typeof v === 'number' ? `第 ${v}` : null)],
  ['ens_pct', 'ENS 百分位', (v) => (typeof v === 'number' ? `${Math.round(v * 100)}%` : null)],
  ['industry', '行业', (v) => (typeof v === 'string' ? v : null)],
  ['weight', '建议权重', (v) => (typeof v === 'number' ? `${(v * 100).toFixed(1)}%` : null)],
  ['confidence', '信心', (v) => (typeof v === 'string' ? v : null)],
]

/** 合成分的固定说明。页面上只用标签显示一次 */
export const EQW = '等权占位，未经验证'
/** 服务器的说明和标签说的是同一句话：不再重复显示 */
export const sameAsEqw = (t: string | null | undefined) => typeof t === 'string' && t.replace(/[。\s]/g, '') === `四维合成分是${EQW}`

function num(x: number | null, digits = 1): string {
  return x === null ? '—' : x.toFixed(digits)
}

function OnList({ x }: { x: StockOnList }) {
  const d = x.detail
  const composite = typeof d.composite === 'number' ? d.composite : null
  const rows = DETAIL_LABELS.map(([k, label, f]) => [label, f(d[k])] as const).filter(([, v]) => v !== null)
  return (
    <Card testId="on-list" className="text-body">
      <div className="flex items-center justify-between gap-2">
        <span className="text-section text-ink">{x.title}</span>
        <span className="shrink-0 rounded-full bg-muted px-2.5 py-0.5 text-caption text-sub">
          {actionText(x.action) ?? '—'} · {x.freeze_state}
        </span>
      </div>
      <p className="mb-0 mt-1.5 text-ink">{x.rationale ?? '冻结卡片上没有写理由'}</p>
      <p className="num mb-0 mt-1.5 text-caption text-sub">
        {rows.map(([l, v]) => `${l} ${v}`).join(' · ')}
        {rows.length > 0 ? ' · ' : ''}证据 {x.evidence_count} 条
      </p>
      {composite !== null ? (
        <p className="num mb-0 mt-2 flex items-center gap-1 text-caption text-ink" data-testid="list-composite">
          合成分 <b className="text-section">{num(composite)}</b> <span className="text-sub">（等权占位，见下方四维拆解）</span>
        </p>
      ) : null}
    </Card>
  )
}

const dirText = (x: number) => (x > 0 ? '正' : x < 0 ? '负' : '中性')

/** 整页子项贡献的统一刻度：所有维度里贡献绝对值的最大值 */
export function contributionScale(dims: PillarDim[]): number {
  return Math.max(0, ...dims.flatMap((d) => d.drivers.map((x) => Math.abs(x.contribution))))
}

/** 一维：名称、分数条（0 到 100）、覆盖；子项的贡献画成正负条（整页同一刻度 maxC） */
function Dim({ d, maxC, signed }: { d: PillarDim; maxC: number; signed: boolean }) {
  const cover = `覆盖 ${d.n_available ?? '—'}${d.coverage !== null ? `（${Math.round(d.coverage * 100)}%）` : ''}`
  return (
    <div data-testid="pillar" className="border-b border-line py-3 last:border-b-0">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-body font-semibold text-ink">{d.name}</span>
        <span className="num text-caption text-sub">
          <b className="mr-1 text-section text-ink">{d.score === null ? '不给分' : `${num(d.score)} 分`}</b>· {cover}
        </span>
      </div>
      <div className="mt-1.5">
        {d.score !== null ? <HBar value={d.score} max={100} label={`${d.name} ${num(d.score)} 分（满分 100）`} testId="pillar-bar" /> : <EmptyTrack label={`${d.name} 不给分`} />}
      </div>
      {d.score === null ? <p className="mb-0 mt-1.5 text-caption text-amber">{d.reason ?? '这一维没有分，电脑没有写原因'}</p> : null}
      {d.drivers.length > 0 ? (
        <div className="mt-2.5 space-y-1.5" data-testid="drivers">
          {d.drivers.map((x) => (
            <div key={x.feature} className="num grid grid-cols-[52px_1fr_auto] items-center gap-2 text-caption">
              <span className="truncate text-sub">{x.feature}</span>
              {signed ? (
                <DivergingBar value={x.contribution} maxAbs={maxC} tone="neutral" label={`${x.feature} 贡献 ${x.contribution.toFixed(1)}`} testId="driver-bar" />
              ) : (
                // C11（Judge C10.1 第 11 节 4）：整页没有负贡献时，从零开始的单向条，刻度不变（整页最大值满格）
                <HBar value={x.contribution} max={maxC} tone="neutral" thin label={`${x.feature} 贡献 ${x.contribution.toFixed(1)}`} testId="driver-bar" />
              )}
              <span className="text-right text-ink">贡献 {x.contribution.toFixed(1)}</span>
            </div>
          ))}
          <NumbersTable
            testId="driver-numbers"
            head={['子项', '子项分', '常规方向', '贡献']}
            rows={d.drivers.map((x) => [x.feature, `子项分 ${x.subscore.toFixed(2)}`, `方向 ${dirText(x.direction)}`, `贡献 ${x.contribution.toFixed(1)}`])}
          />
        </div>
      ) : d.score !== null ? (
        <p className="mb-0 mt-1.5 text-caption text-sub">没有驱动子项</p>
      ) : null}
    </div>
  )
}

function Layer({ title, testId, children }: { title: string; testId: string; children: React.ReactNode }) {
  return (
    <Card testId={testId} className="text-body">
      <div className="text-section text-ink">{title}</div>
      <div className="mt-1.5 space-y-1 text-ink">{children}</div>
    </Card>
  )
}

function Body({ d }: { d: StockDoc }) {
  const p = d.pillars
  const s = d.wrong_if.stock
  const dims = p ? [...PILLAR_ORDER.filter((k) => k in p.dims), ...Object.keys(p.dims).filter((k) => !PILLAR_ORDER.includes(k))].map((k) => p.dims[k]) : []
  const maxC = contributionScale(dims)
  // 整页有没有负贡献：有才画正负条（零在中间），没有就从零画单向条
  const signed = dims.some((x) => x.drivers.some((y) => y.contribution < 0))
  return (
    <>
      <div className="flex flex-wrap gap-1.5 px-gutter pt-1 text-caption text-sub" data-testid="stock-head">
        <span className="rounded-full bg-surface px-2.5 py-0.5 shadow-card">{p?.industry_sw_l1 ?? '行业：没有四维数据'}</span>
        <span className="rounded-full bg-surface px-2.5 py-0.5 shadow-card">{p ? '在研究池' : '研究池：见下方原因'}</span>
        <span className="num rounded-full bg-surface px-2.5 py-0.5 shadow-card">决策日 {d.decision_date}</span>
      </div>

      <div data-testid="sec-why" className="scroll-mt-16">
        <SecTitle>一、为什么在名单上</SecTitle>
      </div>
      {d.on_lists_note ? <Note>{d.on_lists_note}</Note> : null}
      {d.on_lists.length === 0 ? <Bar tone="amber">这只票今天不在任何一段名单上，电脑没有写原因。</Bar> : d.on_lists.map((x) => <OnList key={x.item_id} x={x} />)}
      {d.evidence_note ? <Note>{d.evidence_note}</Note> : null}

      <SecTitle>二、四维拆解</SecTitle>
      {d.pillars_source ? <Note>来源：{d.pillars_source}</Note> : null}
      {p === null ? (
        <Bar tone="amber" testId="pillars-missing">
          没有四维拆解：{d.pillars_reason ?? '电脑没有写原因'}
        </Bar>
      ) : (
        <div data-testid="pillars">
          <Card>
            <div className="flex items-end justify-between gap-3">
              <div>
                <div className="text-caption text-sub">四维合成分</div>
                <div className="num text-display text-ink" data-testid="composite">
                  {num(p.composite_eqw)}
                  <span className="ml-2 align-middle">
                    <StatusPill text={EQW} tone="grey" />
                  </span>
                </div>
              </div>
              <span className="pb-1.5 text-micro text-faint">满分 100</span>
            </div>
            {p.composite_note && !sameAsEqw(p.composite_note) ? <p className="mb-1 mt-1 text-caption text-sub">{p.composite_note}</p> : null}
            <div className="mt-1">
              {dims.map((x) => (
                <Dim key={x.name} d={x} maxC={maxC} signed={signed} />
              ))}
            </div>
            {maxC > 0 ? (
              <p className="mb-0 mt-2 text-micro text-sub" data-testid="driver-note">
                {signed ? '子项贡献整页同一刻度，零在中间：条形朝右是正贡献，朝左是负贡献。' : '子项贡献整页同一刻度，都从零开始（这一页没有负贡献）。'}特征的常规方向不画在条上，见各维的"查看数字"。
              </p>
            ) : null}
            <NumbersTable
              testId="pillar-numbers"
              head={['维度', '分数', '覆盖']}
              rows={dims.map((x) => [x.name, x.score === null ? '不给分' : num(x.score), `${x.n_available ?? '—'}${x.coverage !== null ? `（${Math.round(x.coverage * 100)}%）` : ''}`])}
            />
          </Card>
          {p.direction_note ? <Note>{p.direction_note}</Note> : null}
          {p.raw_value_note ? <Note>{p.raw_value_note}</Note> : null}
        </div>
      )}

      <div data-testid="sec-wrong" className="scroll-mt-16">
        <SecTitle>三、什么能证明这是错的</SecTitle>
      </div>
      <Layer title="系统层" testId="layer-system">
        {d.wrong_if.system.length === 0 ? <p className="m-0 text-amber">系统层没有给出内容，电脑没有写原因。</p> : d.wrong_if.system.map((t) => <p key={t} className="m-0">{t}</p>)}
      </Layer>
      <Layer title="个股层" testId="layer-stock">
        {s.veto === null ? (
          <p className="m-0 text-amber">否决规则：{s.veto_note ?? '给不出，电脑没有写原因'}</p>
        ) : (
          <>
            <p className="m-0">否决规则命中：{s.veto.hits.length === 0 ? '无' : s.veto.hits.map((h) => h.name).join('、')}</p>
            <p className="m-0" data-testid="veto-unknown">无法核查：{s.veto.unknown.length === 0 ? '无' : s.veto.unknown.map((h) => h.name).join('、')}</p>
            {s.veto.note ? <p className="m-0 text-caption text-sub">{s.veto.note}</p> : null}
          </>
        )}
        <p className="m-0">覆盖率不足的维度：{s.thin_pillars.length === 0 ? (p === null ? '没有四维拆解，给不出' : '无') : s.thin_pillars.join('、')}</p>
        <p className="m-0">风险标记：{s.risk_flags.length === 0 ? '无' : s.risk_flags.map((f) => f.text).join('、')}</p>
        <p className="m-0">大脑标记：{s.brain.length === 0 ? '无' : s.brain.map((b) => [actionText(b.action), b.rationale].filter(Boolean).join('：')).join('；')}</p>
      </Layer>
      <Layer title="价位层" testId="layer-price">
        {d.wrong_if.price === null || d.wrong_if.price === undefined ? <p className="m-0 text-amber">{d.wrong_if.price_note ?? '没有价位层，电脑没有写原因'}</p> : <p className="m-0">价位层有内容，但这一版手机不显示价位。</p>}
      </Layer>
      {d.wrong_if.mine_note ? <Note>我的层：{d.wrong_if.mine_note}</Note> : null}

      <SecTitle>走势</SecTitle>
      <Note>{d.prices_note ?? '没有走势'}</Note>
    </>
  )
}

/** 个股详情页。ticker 来自名单；文件名照后端的规则拼 */
export function StockDetail({
  bundle,
  clock,
  sync,
  localZone,
  ticker,
  onBack,
  focus,
}: {
  bundle: Bundle
  clock: Clock
  sync: SyncState
  localZone?: string
  ticker: string
  onBack: () => void
  /** C11：从今日卡片的"证据"进来落到"为什么在名单上"，从"反方"进来落到"什么能证明这是错的" */
  focus?: 'why' | 'wrong'
}) {
  const doc = load<StockDoc>(bundle, clock, 'research', stockFileOf(ticker), vStockDoc)
  const root = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    if (!focus) return
    const el = root.current?.querySelector(`[data-testid="sec-${focus}"]`) as HTMLElement | null
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'start' })
  }, [focus, ticker])
  const name = doc.data?.name ?? stockIndex(bundle).get(ticker)?.name ?? null
  return (
    <div ref={root} data-testid="stock-detail" data-view={doc.view.kind} data-focus={focus ?? ''}>
      {/* C11.1（Judge C11 审美 5）：返回和这只票的名称、代码吸顶；从"反方"进来滚到第三节时也看得到是哪只票（各节留 64px 的偏移） */}
      <div data-testid="stock-sticky" className="sticky top-0 z-10 flex min-h-12 items-center gap-1 border-b border-line bg-bg pr-gutter">
        <button type="button" onClick={onBack} data-testid="stock-back" className="ml-1 inline-flex min-h-11 min-w-11 shrink-0 items-center gap-0.5 rounded-full px-2.5 text-body font-medium text-accent">
          <IconChevronLeft size={18} /> 返回
        </button>
        <span aria-hidden className="min-w-0 truncate">
          <StockName name={name} ticker={ticker} />
        </span>
      </div>
      <PageHead eyebrow="个股详情" title={<StockName name={name} ticker={ticker} big />} sub="只读 · 不是买卖建议" />
      <FixedStatement />
      <DocView doc={doc} sync={sync} localZone={localZone} skipNote={sameAsEqw}>
        {(d) => <Body d={d} />}
      </DocView>
    </div>
  )
}
