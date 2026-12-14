import { useRef, useState, type ReactNode } from 'react'
import type { HoldingRow, HoldingsRatioDoc, SyncState } from '../contract/types'
import type { ViewState } from '../contract/viewState'
import { SERIES_REST, SegBar, Swatch, stackParts } from '../components/charts'
import { Card, Foot, Group, RowSheet } from '../components/layout'
import { ErrorState, errorSpec, offlineSpec, staleSpec } from '../components/status'
import type { SecureState } from '../native/privacyScreen'
import { ExampleTag } from '../components/stock'
import { EyeButton, Money } from '../components/money'
import { Empty, InfoButton, PageBanner, RANK, Tag, type BannerSpec } from '../components/ui'
import type { AmountRow, CostBasisKind, PairedAmounts } from '../data/amounts'
import { pctOf, sumAmounts } from '../util/fixed'
import { md } from '../util/time'

// 持仓 · 我的持仓（设计第二轮，规格 4.5、5.4）。这一页回答：一共多少钱、赚还是亏、钱在哪几只上。
// 一张总览卡（总市值、浮动盈亏合计、构成条）加一张表（每只一行：市值和占比、浮动盈亏；诊断动作、持有天数、成本）。
// 这一页属于个人层：禁止截图没有确认打开、或者没有通过指纹或锁屏密码确认时，什么内容都不画。
// 眼睛隐藏金额时：金额、盈亏合计、成本都换成 ****，盈亏百分比整个不画（不是视觉上藏起来，是根本不生成）；占比和构成条照常。
// 眼睛隐藏不解除禁截图：页面仍是个人页。
/**
 * 持仓页上金额的样子。
 *   none      电脑这一版没有金额，只显示占比，不提金额；
 *   unpaired  有金额，但没有通过核对，或和占比对不上：不显示金额；
 *   ok        并好了：每行的市值、成本、浮动盈亏，加总市值。
 */
export type AmountsView = { kind: 'none'; note?: string | null } | { kind: 'unpaired'; reason: string } | { kind: 'ok'; paired: PairedAmounts }

/**
 * 成本口径的说明，按后端 data.cost_basis 的代号写（mobile_holdings.md 9.2 节）。
 *   mwa_incl_fees  移动加权平均成本，含买入费用，不扣分红；
 *   unknown        不认识的代号，或者没有这个键：写通用说明，不猜算法；代号原文不上屏。
 */
export const COST_BASIS_NOTES: Record<CostBasisKind, { summary: string; detail: string }> = {
  mwa_incl_fees: {
    summary: '成本按移动加权平均（含买入费用，不扣分红），与券商摊薄口径不同',
    detail:
      '这里的成本是"移动加权平均成本"：每次买入把买入价和买入费用摊进平均成本，卖出不改变剩下那部分的平均成本，分红也不从成本里扣。券商软件常用的"摊薄成本"会把卖出的盈亏和分红摊进剩下的持仓，所以两边的成本和浮动盈亏会不一样。浮动盈亏 = 市值 − 成本。另外成本的精度有限：约 1.36% 的行会差 1 分。原因是家里电脑先算出平均成本、再折回总成本并舍入到分，在半分进位的地方会和直接按总成本舍入差 1 分（这个比例是在 20 万组仿真数据上测的，没有差到 2 分的；没有用真实持仓核对过）。',
  },
  unknown: {
    summary: '成本口径以家里电脑的算法为准，可能与券商 App 不同',
    detail: '家里电脑给的成本口径这一版手机不认识，所以这里不细说算法。成本和浮动盈亏可能与券商软件显示的不一样。浮动盈亏 = 市值 − 成本。',
  },
}

/**
 * 浮动盈亏合计（客户端加出来的新数字）：各行非空的浮动盈亏相加；百分比 = 盈亏合计 ÷ 这些行的成本合计。
 * 全程在整数"分"上算（util/fixed.ts），不经过浮点。没有任何一行有盈亏时是 null。
 */
export function pnlTotal(rows: AmountRow[]): { pnl: string; pct: string | null } | null {
  const with_ = rows.filter((r) => r.unrealized_pnl !== null)
  if (with_.length === 0) return null
  const pnl = sumAmounts(with_.map((r) => r.unrealized_pnl as string))
  if (pnl === null) return null
  const costs = with_.map((r) => r.cost)
  const cost = costs.every((c): c is string => c !== null) ? sumAmounts(costs) : null
  return { pnl, pct: cost === null ? null : pctOf(pnl, cost) }
}

function HoldingLine({ r, a, color, hidden, flash, onOpen, withAmounts }: { r: HoldingRow; a: AmountRow | null; color: string | null; hidden: boolean; flash: boolean; onOpen?: () => void; withAmounts: boolean }) {
  const pct = a && a.unrealized_pnl !== null && a.cost !== null ? pctOf(a.unrealized_pnl, a.cost) : null
  const weight = r.weight_pct === null ? '—' : `${r.weight_pct.toFixed(1)}%`
  const body = (
    <>
      {/* 名称一行、代码一行，同在一个栅格里：代码和名称旁的"示例"标签属于同一块 */}
      <span className={`grid items-start gap-x-2 gap-y-0.5 ${withAmounts ? 'grid-cols-[1fr_92px_92px]' : 'grid-cols-[1fr_92px]'}`}>
        <span className="flex min-w-0 items-center gap-2">
          {color === null ? <span aria-hidden data-testid="swatch-none" className="inline-block h-2.5 w-2.5 shrink-0 rounded-[3px] border border-dashed border-faint" /> : <Swatch cls={color} />}
          <span className="truncate text-t3 font-medium text-ink" data-testid="holding-name">
            {r.name || '—'}
          </span>
        </span>
        {withAmounts ? (
          <>
            <span className="text-right text-t4">
              <Money value={a?.market_value ?? null} hidden={hidden} testId="amount-mv" compact />
            </span>
            <span className="text-right text-t4">
              <Money value={a?.unrealized_pnl ?? null} hidden={hidden} pnl testId="amount-pnl" compact />
            </span>
          </>
        ) : (
          <span className="num text-right text-t4 text-ink" data-testid="holding-weight">
            {weight}
          </span>
        )}
        {/* "示例"标签跟着代码走，不和名称挤一行：360 宽时名称那一格只有 96px（Judge P3-1） */}
        <span className="flex min-w-0 items-center pl-[18px]">
          <span className="num text-t5 text-sub" data-testid="holding-code">
            {r.ticker}
          </span>
          <ExampleTag />
        </span>
        {withAmounts ? (
          <>
            <span className="num text-right text-t5 text-sub" data-testid="holding-weight">
              {r.weight_pct === null ? '占比 —' : `占 ${weight}`}
            </span>
            <span className="text-right text-t5">{pct !== null && !hidden ? <Money value={pct} hidden={false} pnl testId="amount-pct" suffix="%" /> : null}</span>
          </>
        ) : (
          <span />
        )}
      </span>
      <span className="mt-1.5 flex items-center gap-2 pl-[18px] text-t5 text-sub">
        <Tag testId="holding-action">{r.action}</Tag>
        <span className="num" data-testid="holding-days">
          {r.holding_days === null ? '持有天数 —' : `持有 ${r.holding_days} 天`}
        </span>
        {withAmounts ? (
          <span className="ml-auto">
            成本 <Money value={a?.cost ?? null} hidden={hidden} testId="amount-cost" compact />
          </span>
        ) : null}
      </span>
    </>
  )
  const cls = `block min-h-14 w-full border-b border-line px-4 py-3 text-left last:border-b-0 ${flash ? 'bg-accent-soft' : ''}`
  return onOpen ? (
    <button type="button" data-testid="holding-row" data-ticker={r.ticker} onClick={onOpen} className={cls + ' transition-colors hover:bg-muted active:bg-muted'}>
      {body}
      <span className="sr-only"> 进入个股详情</span>
    </button>
  ) : (
    <div data-testid="holding-row" data-ticker={r.ticker} className={cls}>
      {body}
    </div>
  )
}

export function Holdings({
  secure,
  gate,
  doc,
  view,
  note,
  sync,
  localZone,
  onOpenStock,
  amounts = { kind: 'none' },
  hidden = false,
  onToggleHidden,
  barWidth,
  measure,
}: {
  secure: SecureState
  /** 门没过时的"需要解锁"块（带"再试一次"），由外壳给 */
  gate?: ReactNode
  /** 手机上这一份（已经过核对）；没有是 null */
  doc?: HoldingsRatioDoc | null
  view?: ViewState
  /** 最近一次没有取到新的一份时的说明 */
  note?: string | null
  sync?: SyncState
  localZone?: string
  /** 点持仓行进入个股详情（来自持仓的详情保持禁截图） */
  onOpenStock?: (ticker: string) => void
  /** 金额：没有、对不上、或者已经并好的 */
  amounts?: AmountsView
  /** "眼睛"隐藏了金额 */
  hidden?: boolean
  onToggleHidden?: () => void
  /** 构成条的宽度和量字宽的函数：测试环境不做布局，由测试注入 */
  barWidth?: number
  measure?: (text: string) => number
}) {
  const [flash, setFlash] = useState<string | null>(null)
  const root = useRef<HTMLDivElement | null>(null)
  if (secure !== 'ok') {
    return (
      <div data-testid="holdings" data-view="hidden">
        <PageBanner own={[sync ? offlineSpec(sync, localZone) : null]} />
        <div data-testid="secure-hidden">
          {gate ?? (
            <Card>
              <div className="text-t3 font-medium text-ink">需要解锁</div>
              <p className="mb-0 mt-1 text-t4 text-sub">{secure === 'pending' ? '正在确认可以显示个人内容。' : '用指纹或锁屏密码确认后显示。'}</p>
            </Card>
          )}
        </div>
      </div>
    )
  }
  // S12：联网包里不写“示例数据”
  const v: ViewState = view ?? { kind: 'missing', reason: __QM_EXAMPLE__ ? '这个安装包只看示例数据，没有持仓比例版' : '没有持仓比例版' }
  const shows = v.kind === 'ok' || v.kind === 'stale' || v.kind === 'insufficient'
  const data = shows ? (doc?.data ?? null) : null
  const rows = data?.page.holdings ?? []
  // 构成条只画有占比的行，按占比从大到小；前 4 只各一色，第 5 只起并成"其余 N 只"
  const weighted = rows
    .filter((r) => r.weight_pct !== null)
    .map((r) => ({ key: r.ticker, label: r.name || r.ticker, value: r.weight_pct as number }))
    .sort((a, b) => b.value - a.value)
  const parts = stackParts(weighted)
  // 每行名称前的色块 = 条里同一只那一段的颜色；并进"其余"的用中性灰；没有占比的用虚线框
  const colorOf = new Map(weighted.map((w) => [w.key, parts.find((p) => p.key === w.key)?.cls ?? SERIES_REST]))
  const sum = weighted.reduce((a, x) => a + x.value, 0)
  const kind = v.kind === 'failed' || v.kind === 'unknown' ? v.kind : 'missing'
  const paired = amounts.kind === 'ok' ? amounts.paired : null
  // 盈亏合计和各行金额一样处理：隐藏时不计算、不渲染
  const total = paired && !hidden ? pnlTotal(paired.rows) : null
  // 没有市值、没算进构成的只数
  const nMissing = rows.filter((r) => r.weight_pct === null).length
  const banners: (BannerSpec | null)[] = [
    data === null ? errorSpec(kind) : null,
    v.kind === 'stale' ? staleSpec(v.asOf, v.expected) : null,
    sync ? offlineSpec(sync, localZone) : null,
    data !== null && amounts.kind === 'unpaired' ? { id: 'amounts-unpaired', kind: 'warn', rank: RANK.other, title: '金额暂时取不到', text: '先只显示占比。' } : null,
    note ? { id: 'holdings-note', kind: 'warn', rank: RANK.other, title: '这次没有取到新的持仓', text: '显示的是手机上原来那份。' } : null,
  ]
  const pick = (key: string) => {
    // 点一段：下面对应的行闪一下并滚到可见；点"其余"：滚到第 5 行
    const ticker = key === '__rest' ? weighted[4]?.key : key
    if (!ticker) return
    setFlash(ticker)
    window.setTimeout(() => setFlash((f) => (f === ticker ? null : f)), 300)
    const el = root.current?.querySelector(`[data-ticker="${ticker}"]`) as HTMLElement | null
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest' })
  }
  const raw = [note, amounts.kind === 'unpaired' ? amounts.reason : null, amounts.kind === 'none' ? (amounts.note ?? null) : null, ...(data?.notes ?? [])].filter((x): x is string => Boolean(x))
  return (
    <div ref={root} data-testid="holdings" data-view={data ? 'shown' : v.kind}>
      <PageBanner own={banners} />
      {data === null ? (
        <ErrorState kind={kind} reason={'reason' in v && v.reason ? v.reason : '没有内容'} detail={raw.join('\n') || null} />
      ) : rows.length === 0 ? (
        <Empty title="现在没有持仓" text="录入和导入在电脑上做。" />
      ) : (
        <>
          <Card testId={paired ? 'amounts' : 'holdings-overview'}>
            {paired ? (
              <>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-t5 text-sub">
                    总市值（元）
                    <ExampleTag />
                  </span>
                  {onToggleHidden ? (
                    <span className="-my-3 -mr-3">
                      <EyeButton hidden={hidden} onToggle={onToggleHidden} />
                    </span>
                  ) : null}
                </div>
                <div className="mt-0.5">
                  <Money value={paired.total} hidden={hidden} className="text-t1" testId="amount-total" />
                </div>
                {total || hidden ? (
                  <div className="mt-1 text-t4 text-sub" data-testid="pnl-total">
                    浮动盈亏 <Money value={total?.pnl ?? null} hidden={hidden} pnl testId="pnl-total-value" />
                    {total && total.pct !== null ? (
                      <>
                        {' '}
                        <Money value={total.pct} hidden={false} pnl testId="pnl-total-pct" suffix="%" />
                      </>
                    ) : null}
                  </div>
                ) : null}
              </>
            ) : null}
            {parts.length > 0 ? (
              <div className={paired ? 'mt-3' : ''}>
                <SegBar parts={parts} total={Math.max(100, sum)} label={`持仓构成：${parts.map((p) => `${p.label} ${p.value.toFixed(1)}%`).join('，')}`} testId="holdings-stack" onPick={pick} width={barWidth} measure={measure} />
              </div>
            ) : null}
            <div className="mt-2 flex items-center justify-between gap-2">
              <span className="text-t5 text-sub" data-testid="stack-note">
                {paired ? '构成按市值占比' : '构成按占比'}{nMissing > 0 ? `，${nMissing} 只暂无行情未计入` : ''}
              </span>
              <InfoButton label="占比说明" title="占比怎么算" testId="weight-info">
                <p className="m-0">占比 = 这一只的市值 ÷ 全部持仓的市值。只算持仓，不含现金。</p>
                <p className="m-0">占比写"—"的那一行暂时没有行情，没有算进构成条。</p>
              </InfoButton>
            </div>
          </Card>
          <Group testId="holdings-table">
            <div className={`grid gap-2 px-4 pb-1.5 pt-2.5 text-t5 text-faint ${paired ? 'grid-cols-[1fr_92px_92px]' : 'grid-cols-[1fr_92px]'}`} data-testid="holdings-head">
              <span>名称</span>
              {paired ? (
                <>
                  <span className="text-right">市值 / 占比</span>
                  <span className="text-right">浮动盈亏</span>
                </>
              ) : (
                <span className="text-right">占比</span>
              )}
            </div>
            {rows.map((r, i) => (
              <HoldingLine
                key={r.ticker}
                r={r}
                a={paired ? (paired.rows[i] ?? null) : null}
                color={r.weight_pct === null ? null : (colorOf.get(r.ticker) ?? SERIES_REST)}
                hidden={hidden}
                flash={flash === r.ticker}
                withAmounts={paired !== null}
                onOpen={onOpenStock ? () => onOpenStock(r.ticker) : undefined}
              />
            ))}
          </Group>
          <Group>
            {paired ? (
              <RowSheet left="成本怎么算" title="成本怎么算" testId="cost-basis">
                <p className="m-0">{COST_BASIS_NOTES[paired.costBasis].summary}。</p>
                <p className="m-0">{COST_BASIS_NOTES[paired.costBasis].detail}</p>
              </RowSheet>
            ) : null}
            <RowSheet left={'"坚定持有"这类标签是什么'} title="标签是什么" testId="action-info">
              <p className="m-0">每只后面的标签（坚定持有、分批止盈……）是诊断规则给出的动作。</p>
              <p className="m-0">规则里的阈值都是经验值，没有经过检验，只作参考，不是买卖建议。</p>
            </RowSheet>
          </Group>
          <Foot raw={raw}>行情日 {md(data.page.as_of)} · 这一页不能截图</Foot>
        </>
      )}
    </div>
  )
}
