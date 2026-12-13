import { useEffect, useRef } from 'react'
import { actionText } from '../data/action'
import type { PillarDim, StockDoc, StockOnList, SyncState, TradingCalendar } from '../contract/types'
import { stockPricesOf, vCalendar, vStockDoc } from '../contract/validate'
import { NumbersTable } from '../components/charts'
import { FixedStatement } from '../components/FixedStatement'
import { Card, DocView, RawWords, SecTitle } from '../components/layout'
import { Bar } from '../components/status'
import { ExampleTag } from '../components/stock'
import { InfoButton, ScoreBar, Tag, TopBar, type SysStatus } from '../components/ui'
import { featureName, shown } from '../copy/display'
import { load, readDoc, type Bundle, type Clock } from '../data/snapshot'
import { StockPricesCard } from '../components/stockchart'
import { stockFileOf, stockIndex } from '../data/stocks'
import { useBackLayer } from '../app/backstack'

// 个股详情（产品方案 5.2；后端 B5 的 research/stock_<代码>.json）。
// 批次 1 只做三件事：固定的二级页顶栏（返回、名称、第二行代码）、新令牌、按规格 4.14.1 换文字。
// 批次 2.3：固定声明下面加涨跌幅卡（规格 5.3）；"摘要加折叠"的整页改版不在 2.3 里。顺序仍是：涨跌幅 → 为什么在名单上 → 评分拆解 → 什么能证明这是错的。
// 条形只留一种（ScoreBar）：四维分数用强调色，子项贡献用中性色、整页同一把尺；负贡献数值带 −。
// 电脑写的各种说明不上页面，收进页脚的"电脑上的原话"。没有走势数据时整块不出现。

const PILLAR_ORDER = ['fundamental', 'price', 'flow', 'events']

/** 合成分的固定说明（后端的原话）。页面上只用"未经验证"标签显示一次 */
export const EQW = '等权占位，未经验证'
/** 服务器的说明和标签说的是同一句话：不再重复显示 */
export const sameAsEqw = (t: string | null | undefined) => typeof t === 'string' && t.replace(/[。\s]/g, '') === `四维合成分是${EQW}`

function num(x: number | null, digits = 1): string {
  return x === null ? '—' : x.toFixed(digits)
}
/** 带符号的数：负号用 −（U+2212） */
const signed = (x: number, digits = 1) => `${x < 0 ? '−' : ''}${Math.abs(x).toFixed(digits)}`

function OnList({ x }: { x: StockOnList }) {
  const d = x.detail
  const rank = typeof d.rank === 'number' ? `第 ${d.rank} 名` : null
  const industry = typeof d.industry === 'string' ? d.industry : null
  return (
    <Card testId="on-list">
      <div className="flex items-center justify-between gap-2">
        <span className="text-t4 text-ink">
          {shown(x.title)}
          {rank ? ` · ${rank}` : ''}
        </span>
        <span className="flex shrink-0 items-center gap-2 text-t5 text-sub">
          {industry}
          {actionText(x.action) ? <Tag kind="fill">{actionText(x.action)}</Tag> : null}
        </span>
      </div>
      {x.rationale ? <p className="mb-0 mt-1 text-t4 text-sub">{shown(x.rationale)}</p> : null}
    </Card>
  )
}

const dirText = (x: number) => (x > 0 ? '正' : x < 0 ? '负' : '中性')

/** 整页子项贡献的统一刻度：所有维度里贡献绝对值的最大值 */
export function contributionScale(dims: PillarDim[]): number {
  return Math.max(0, ...dims.flatMap((d) => d.drivers.map((x) => Math.abs(x.contribution))))
}

/** 一维：名称、分数条（0 到 100）、分数；下面是子项的贡献条（整页同一把尺 maxC） */
function Dim({ d, maxC }: { d: PillarDim; maxC: number }) {
  return (
    <div data-testid="pillar" className="border-t border-line py-3">
      <div className="grid grid-cols-[72px_1fr_56px] items-center gap-2.5 text-t4">
        <span className="text-ink">{d.name}</span>
        <ScoreBar value={d.score} max={100} label={d.score === null ? `${d.name} 不给分` : `${d.name} ${num(d.score)} 分（满分 100）`} testId="pillar-bar" />
        <span className="num text-right text-ink">{d.score === null ? '不给分' : num(d.score)}</span>
      </div>
      {d.score === null ? <p className="mb-0 mt-1 text-t5 text-sub">{d.reason ? shown(d.reason) : '可用的子项不到一半。'}</p> : null}
      {d.drivers.length > 0 ? (
        <div className="mt-2 space-y-1.5" data-testid="drivers">
          {d.drivers.map((x) => (
            <div key={x.feature} className="num grid grid-cols-[72px_1fr_56px] items-center gap-2.5 text-t5">
              <span className="truncate text-sub">{featureName(x.feature)}</span>
              <ScoreBar value={x.contribution} max={maxC} tone="neutral" label={`${featureName(x.feature)} 贡献 ${signed(x.contribution)}`} testId="driver-bar" />
              <span className="text-right text-ink">{signed(x.contribution)}</span>
            </div>
          ))}
          <NumbersTable
            testId="driver-numbers"
            head={['子项', '子项分', '常规方向', '贡献']}
            rows={d.drivers.map((x) => [featureName(x.feature), x.subscore.toFixed(2), dirText(x.direction), signed(x.contribution)])}
          />
        </div>
      ) : null}
    </div>
  )
}

function Layer({ title, testId, children }: { title: string; testId: string; children: React.ReactNode }) {
  return (
    <Card testId={testId}>
      <div className="text-t4 text-ink">{title}</div>
      <div className="mt-1 space-y-1 text-t4 text-sub">{children}</div>
    </Card>
  )
}

function Body({
  d,
  calendar,
  onJump,
  onOpenAsk,
}: {
  d: StockDoc
  calendar: readonly string[] | null
  onJump: (id: string) => void
  onOpenAsk?: () => void
}) {
  const p = d.pillars
  const s = d.wrong_if.stock
  const dims = p ? [...PILLAR_ORDER.filter((k) => k in p.dims), ...Object.keys(p.dims).filter((k) => !PILLAR_ORDER.includes(k))].map((k) => p.dims[k]) : []
  const maxC = contributionScale(dims)
  const raw = [
    d.on_lists_note,
    d.evidence_note,
    d.pillars_source ? `来源：${d.pillars_source}` : null,
    p === null ? d.pillars_reason : null,
    p?.composite_note,
    p?.direction_note,
    p?.raw_value_note,
    s.veto === null ? s.veto_note : null,
    d.wrong_if.price_note,
    d.wrong_if.mine_note,
    d.prices_note,
  ].filter((x): x is string => Boolean(x))
  // 涨跌幅块（2.0 的块校验）：没有或校验不过时整张卡不出现（规格 4.3）
  const prices = stockPricesOf(d).block
  const jumps: { id: string; text: string }[] = [
    ...(prices ? [{ id: 'sec-prices', text: '涨跌幅' }] : []),
    { id: 'sec-why', text: '名单' },
    { id: 'sec-pillars', text: '评分' },
    { id: 'sec-wrong', text: '反方' },
  ]
  return (
    <>
      <div data-testid="stock-jumps" className="mx-gutter mb-3 flex gap-1.5 overflow-x-auto pb-0.5">
        {jumps.map((j) => (
          <button
            key={j.id}
            type="button"
            data-testid={`jump-${j.id}`}
            onClick={() => onJump(j.id)}
            className="press min-h-11 min-w-11 shrink-0 rounded-seg border border-line bg-surface px-3 text-t5 text-sub transition-colors hover:bg-muted hover:text-ink"
          >
            {j.text}
          </button>
        ))}
        {onOpenAsk ? (
          <button
            type="button"
            data-testid="jump-ask"
            onClick={onOpenAsk}
            className="press min-h-11 min-w-11 shrink-0 rounded-seg border border-accent bg-accent-soft px-3 text-t5 font-medium text-accent"
          >
            问证据
          </button>
        ) : null}
      </div>
      {prices ? (
        <div data-testid="sec-prices" className="scroll-mt-14">
          <StockPricesCard block={prices} calendar={calendar} />
        </div>
      ) : null}
      <div data-testid="sec-why" className="scroll-mt-14">
        <SecTitle>为什么在名单上</SecTitle>
      </div>
      {d.on_lists.length === 0 ? <Bar tone="fix">这只票今天不在任何一份名单上。</Bar> : d.on_lists.map((x) => <OnList key={x.item_id} x={x} />)}

      <div data-testid="sec-pillars" className="scroll-mt-14">
        <SecTitle>评分拆解</SecTitle>
      </div>
      {p === null ? (
        <Bar tone="amber" testId="pillars-missing">
          这只票今天没有评分拆解。
        </Bar>
      ) : (
        <div data-testid="pillars">
          <Card>
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-2 text-t5 text-sub">
                合成分 <Tag testId="eqw-tag">未经验证</Tag>
              </span>
              <InfoButton label="合成分说明" title="合成分" testId="composite-info">
                <p className="m-0">合成分是四项评分的简单平均，满分 100。这个算法本身没有经过检验，所以标"未经验证"。</p>
                <p className="m-0">名单是当天定稿时的版本；评分是夜里算的。所以名单上的分数和这里的分数可能不同。</p>
                <p className="m-0">子项的方向是常规解读，不是已经检验过的预测方向。</p>
              </InfoButton>
            </div>
            <div className="num text-t1 text-ink" data-testid="composite" aria-label={`合成分 ${num(p.composite_eqw)}，满分 100`}>
              {num(p.composite_eqw)}
            </div>
            <div className="mt-2">
              {dims.map((x) => (
                <Dim key={x.name} d={x} maxC={maxC} />
              ))}
            </div>
            {maxC > 0 ? (
              <p className="mb-0 mt-1 text-t5 text-sub" data-testid="driver-note">
                条的长度是这一项对分数的贡献，整页用同一把尺。
              </p>
            ) : null}
            <NumbersTable
              testId="pillar-numbers"
              head={['维度', '分数', '覆盖']}
              rows={dims.map((x) => [x.name, x.score === null ? '不给分' : num(x.score), `${x.n_available ?? '—'}${x.coverage !== null ? `（${Math.round(x.coverage * 100)}%）` : ''}`])}
            />
          </Card>
        </div>
      )}

      <div data-testid="sec-wrong" className="scroll-mt-14">
        <SecTitle>什么能证明这是错的</SecTitle>
      </div>
      {d.wrong_if.system.length > 0 ? (
        <Layer title="系统层面" testId="layer-system">
          {d.wrong_if.system.map((t) => (
            <p key={t} className="m-0">
              {shown(t)}
            </p>
          ))}
        </Layer>
      ) : null}
      <Layer title="这只股票" testId="layer-stock">
        {s.veto === null ? (
          <p className="m-0">否决规则：这一版给不出。</p>
        ) : (
          <>
            <p className="m-0">否决规则命中：{s.veto.hits.length === 0 ? '无' : s.veto.hits.map((h) => h.name).join('、')}</p>
            <p className="m-0" data-testid="veto-unknown">
              无法核查：{s.veto.unknown.length === 0 ? '无' : s.veto.unknown.map((h) => h.name).join('、')}
            </p>
            {s.veto.note ? <p className="m-0 text-t5">{shown(s.veto.note)}</p> : null}
          </>
        )}
        <p className="m-0">数据不足的维度：{s.thin_pillars.length === 0 ? (p === null ? '没有评分拆解，给不出' : '无') : s.thin_pillars.join('、')}</p>
        <p className="m-0">风险标记：{s.risk_flags.length === 0 ? '无' : s.risk_flags.map((f) => f.text).join('、')}</p>
        <p className="m-0">大脑标记：{s.brain.length === 0 ? '无' : s.brain.map((b) => [actionText(b.action), b.rationale ? shown(b.rationale) : null].filter(Boolean).join('：')).join('；')}</p>
      </Layer>
      <div className="mx-gutter px-1">
        <RawWords lines={raw} label="电脑上的原话" testId="stock-raw" />
      </div>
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
  status = 'ok',
  onStatus = () => undefined,
  onAsk,
}: {
  bundle: Bundle
  clock: Clock
  sync: SyncState
  localZone?: string
  ticker: string
  onBack: () => void
  /** 从今日卡片的"证据"进来落到"为什么在名单上"，从"反方"进来落到"什么能证明这是错的" */
  focus?: 'why' | 'wrong'
  /** 顶栏右边的状态按钮（由外壳给） */
  status?: SysStatus
  onStatus?: () => void
  /** C17 问证据：页面底部的入口，带上这一页的日期和名称（代码外壳已经知道） */
  onAsk?: (date: string, name: string | null) => void
}) {
  // 系统返回键在二级页回上一级（P3-5、规格 6.5）；详情里再打开的弹层叠在上面，先关弹层
  useBackLayer(onBack)
  const doc = load<StockDoc>(bundle, clock, 'research', stockFileOf(ticker), vStockDoc)
  // D24：横轴用快照里的交易日历（块里没有合规的 td 时）
  const calendar = readDoc<TradingCalendar>(bundle, 'judge', 'calendar.json', vCalendar)?.env.data?.days ?? null
  const root = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    if (!focus) return
    const el = root.current?.querySelector(`[data-testid="sec-${focus}"]`) as HTMLElement | null
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'start' })
  }, [focus, ticker])
  const name = doc.data?.name ?? stockIndex(bundle).get(ticker)?.name ?? null
  const openAsk = onAsk ? () => onAsk(doc.env?.as_of ?? new Date(clock.now.getTime() + 8 * 3600 * 1000).toISOString().slice(0, 10), name) : undefined
  const jumpTo = (id: string) => {
    const el = root.current?.querySelector(`[data-testid="${id}"]`) as HTMLElement | null
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  return (
    <div ref={root} data-testid="stock-detail" data-view={doc.view.kind} data-focus={focus ?? ''} className="slide-in">
      {/* 二级页的顶栏固定在最上面：返回、名称、第二行代码始终可见；从"反方"进来滚到第三节时各节留 56 的偏移 */}
      <div data-testid="stock-sticky" className="sticky top-0 z-10">
        <TopBar
          titles={[]}
          current=""
          status={status}
          onStatus={onStatus}
          back={{
            onBack,
            title: (
              <span data-testid="stock-title">
                {name || '名称缺'}
                <ExampleTag />
              </span>
            ),
            sub: (
              <span data-testid="stock-code" className="num truncate text-t5 text-sub">
                {ticker}
              </span>
            ),
          }}
        />
      </div>
      <DocView doc={doc} sync={sync} localZone={localZone} skipNote={sameAsEqw} head={<FixedStatement />} foot=" · 只读，不是买卖建议">
        {(d) => <Body d={d} calendar={calendar} onJump={jumpTo} onOpenAsk={openAsk} />}
      </DocView>
      {openAsk ? (
        <Card testId="ask-entry" className="mt-3">
          <div className="flex items-center justify-between gap-3">
            <div className="min-w-0">
              <div className="text-t4 font-medium text-ink">问公开证据</div>
              <p className="mb-0 mt-0.5 text-t5 text-sub">只列公开证据和反方证据，不给买卖建议。</p>
            </div>
            <button
              type="button"
              data-testid="ask-open"
              onClick={openAsk}
              className="press min-h-11 min-w-11 shrink-0 rounded-btn border border-accent bg-accent-soft px-3.5 text-t4 font-medium text-accent"
            >
              问证据
            </button>
          </div>
        </Card>
      ) : null}
    </div>
  )
}
