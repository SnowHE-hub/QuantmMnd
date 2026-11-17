import type { HoldingsRatioDoc, SyncState } from '../contract/types'
import type { ViewState } from '../contract/viewState'
import { SERIES_REST, StackBar, Swatch, stackParts } from '../components/charts'
import { Card, Note, PageHead, SourceFoot } from '../components/layout'
import { Bar, ErrorState, OfflineBar, StaleBar } from '../components/status'
import type { SecureState } from '../native/privacyScreen'
import { ExampleTag, StockCode } from '../components/stock'
import { EyeButton, Money } from '../components/money'
import type { CostBasisKind, PairedAmounts } from '../data/amounts'
import type { HoldingRow } from '../contract/types'
import { pctOf } from '../util/fixed'

// 账本标签下的"我的持仓"：站长持仓的比例版（后端 B5，mobile_gateway.md 6.4）。
// 这一页属于个人层：禁止截图没有确认打开、或者没有通过指纹或锁屏密码确认时，什么内容都不画。
// 只显示五样：名称、代码、占比、持有天数、诊断动作。页面上没有任何金额的位置，也不留"金额需要连上电脑"之类的空格（裁决 D3）。
// C10：占比画成一条水平堆叠条（只画占比），表格按"名称为主、代码为辅"排；名称前的色块对应条里的那一段。
// 堆叠条的文字等价物就是下面这张五列的表（条形另有读屏标签），不再另加一张表。
// 这份文件在家里电脑的内存文件系统上，电脑重启后暂时没有：按缺失显示原因。
/**
 * C12：持仓页上金额的样子。
 *   none      网关没有金额版（没有能力标记，或回答 no_route），只显示比例，不提金额；
 *   unpaired  有金额版，但没有通过核对，或和比例版对不上：不显示金额，写明原因；
 *   ok        并好了：每行的市值、成本、浮动盈亏，加总市值。
 */
export type AmountsView = { kind: 'none'; note?: string | null } | { kind: 'unpaired'; reason: string } | { kind: 'ok'; paired: PairedAmounts }

/**
 * 成本口径的说明，按后端 data.cost_basis 的代号写（mobile_holdings.md 9.2 节）。
 *   mwa_incl_fees  moving_weighted_avg_incl_fees：移动加权平均成本，含买入费用，不扣分红；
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

function AmountsCard({ view, rows, hidden, onToggleHidden }: { view: AmountsView; rows: HoldingRow[]; hidden: boolean; onToggleHidden?: () => void }) {
  if (view.kind === 'none') {
    return view.note ? (
      <Bar tone="fix" testId="amounts-none">
        {view.note}
      </Bar>
    ) : null
  }
  if (view.kind === 'unpaired') {
    return (
      <Bar tone="amber" testId="amounts-unpaired" title="金额暂缺">
        {view.reason}。只显示占比。
      </Bar>
    )
  }
  const p = view.paired
  return (
    <Card testId="amounts">
      <div className="flex items-center justify-between gap-2">
        <span className="text-section text-ink">
          金额
          <span className="ml-1 text-caption font-normal text-sub">人民币元</span>
          <ExampleTag />
        </span>
        {onToggleHidden ? <EyeButton hidden={hidden} onToggle={onToggleHidden} /> : null}
      </div>
      <div className="mt-1">
        <div className="text-caption text-sub">总市值</div>
        <Money value={p.total} hidden={hidden} className="text-display" testId="amount-total" />
      </div>
      <table data-testid="amounts-table" className="num mt-3 w-full border-collapse text-caption">
        <thead>
          <tr className="text-micro text-sub">
            <th className="whitespace-nowrap py-1 text-left font-normal">名称</th>
            <th className="whitespace-nowrap py-1 text-right font-normal">市值</th>
            <th className="whitespace-nowrap py-1 text-right font-normal">成本</th>
            <th className="whitespace-nowrap py-1 text-right font-normal">浮动盈亏</th>
          </tr>
        </thead>
        <tbody>
          {p.rows.map((a, i) => {
            const pct = a.unrealized_pnl !== null && a.cost !== null ? pctOf(a.unrealized_pnl, a.cost) : null
            return (
              <tr key={a.ticker} data-testid="amount-row" className="border-t border-line">
                <td className="whitespace-nowrap py-2.5 pr-1 font-semibold text-ink">{rows[i]?.name || '—'}</td>
                <td className="py-2.5 text-right">
                  <Money value={a.market_value} hidden={hidden} testId="amount-mv" />
                </td>
                <td className="py-2.5 text-right">
                  <Money value={a.cost} hidden={hidden} testId="amount-cost" />
                </td>
                <td className="py-2.5 text-right">
                  <Money value={a.unrealized_pnl} hidden={hidden} pnl testId="amount-pnl" />
                  {pct !== null && !hidden ? (
                    <span className="block text-micro">
                      <Money value={pct} hidden={false} pnl testId="amount-pct" suffix="%" />
                    </span>
                  ) : null}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <details data-testid="cost-basis" className="mt-2 text-caption text-sub">
        <summary className="inline-flex min-h-11 cursor-pointer list-none items-center font-medium text-accent">
          成本口径：{COST_BASIS_NOTES[p.costBasis].summary} ›
        </summary>
        <p className="m-0 pb-1">{COST_BASIS_NOTES[p.costBasis].detail}</p>
      </details>
      <p className="mb-0 mt-1 text-micro text-sub">
        金额只在这台手机的加密缓存里，24 小时后自动清掉；这一页禁止截图。浮动盈亏照 A 股习惯红涨绿跌，并且带 +/− 号。行情日 {p.as_of}。
      </p>
    </Card>
  )
}

export function Holdings({
  secure,
  doc,
  view,
  note,
  sync,
  localZone,
  onOpenStock,
  amounts = { kind: 'none' },
  hidden = false,
  onToggleHidden,
}: {
  secure: SecureState
  /** 手机上这一份（已经过白名单核对）；没有是 null */
  doc?: HoldingsRatioDoc | null
  view?: ViewState
  /** 最近一次没有取到新的一份时的说明 */
  note?: string | null
  sync?: SyncState
  localZone?: string
  /** C11：点持仓行的名称进入个股详情 */
  onOpenStock?: (ticker: string) => void
  /** C12：金额版（裁决补充 D3'）。没有、对不上、或者已经并好的金额 */
  amounts?: AmountsView
  /** C12："眼睛"隐藏了金额 */
  hidden?: boolean
  onToggleHidden?: () => void
}) {
  if (secure !== 'ok') {
    return (
      <div data-testid="holdings" data-view="hidden">
        <PageHead title="我的持仓" />
        <Bar tone="amber" testId="secure-hidden" title="个人内容已隐藏">
          {secure === 'pending' ? '正在确认可以显示个人内容。' : '这一页的内容没有显示，原因见上方。'}
        </Bar>
      </div>
    )
  }
  const v: ViewState = view ?? { kind: 'missing', reason: '这个安装包只看示例数据，没有持仓比例版' }
  const shows = v.kind === 'ok' || v.kind === 'stale' || v.kind === 'insufficient'
  const data = shows ? (doc?.data ?? null) : null
  const rows = data?.page.holdings ?? []
  // 堆叠条只画有占比的行，按文件里的次序；前五行各一色，其余并成一段
  const weighted = rows.filter((r) => r.weight_pct !== null).map((r) => ({ key: r.ticker, label: r.name || r.ticker, value: r.weight_pct as number }))
  const parts = stackParts(weighted)
  // 表格里每行名称前的色块 = 条里同一行那一段的颜色；并进"其余"的几行用"其余"那一段的颜色
  const restCls = parts.find((p) => p.key === '__rest')?.cls
  const colorOf = new Map(weighted.map((w) => [w.key, parts.find((p) => p.key === w.key)?.cls ?? restCls ?? SERIES_REST]))
  const sum = weighted.reduce((a, x) => a + x.value, 0)
  return (
    <div data-testid="holdings" data-view={data ? 'shown' : v.kind}>
      <PageHead title="我的持仓" sub="只读 · 家里电脑生成 · 这一页禁止截图和录屏" />
      {sync ? <OfflineBar sync={sync} localZone={localZone} /> : null}
      {note ? (
        <Bar tone="amber" testId="holdings-note">
          {note}
        </Bar>
      ) : null}
      {v.kind === 'stale' ? <StaleBar asOf={v.asOf} expected={v.expected} reason={v.reason} /> : null}
      {data === null ? (
        <ErrorState kind={v.kind === 'failed' || v.kind === 'unknown' ? v.kind : 'missing'} reason={'reason' in v && v.reason ? v.reason : '没有内容'} />
      ) : (
        <>
          {rows.length === 0 ? (
            <Bar tone="fix">现在没有持仓。录入和导入请在电脑上做。</Bar>
          ) : (
            <Card>
              {parts.length > 0 ? (
                <>
                  <div className="flex items-baseline justify-between">
                    <span className="text-section text-ink">占比</span>
                    <span className="text-micro text-faint">分母只有持仓，不含现金</span>
                  </div>
                  <div className="mt-2.5">
                    <StackBar parts={parts} total={Math.max(100, sum)} label={`占比：${parts.map((p) => `${p.label} ${p.value.toFixed(1)}%`).join('，')}`} testId="holdings-stack" />
                  </div>
                  {parts.some((p) => p.key === '__rest') ? (
                    <div className="mt-2 flex items-center gap-1.5 text-micro text-sub">
                      <Swatch cls={parts[parts.length - 1].cls} />
                      {parts[parts.length - 1].label} 合计 {parts[parts.length - 1].value.toFixed(1)}%
                    </div>
                  ) : null}
                </>
              ) : null}
              <table data-testid="holdings-table" className="num mt-3 w-full border-collapse text-caption">
                <thead>
                  <tr className="text-micro text-faint">
                    <th className="whitespace-nowrap py-1 text-left font-normal">名称</th>
                    <th className="whitespace-nowrap py-1 text-left font-normal">代码</th>
                    <th className="whitespace-nowrap py-1 text-right font-normal">占比</th>
                    <th className="whitespace-nowrap py-1 text-right font-normal">持有天数</th>
                    <th className="whitespace-nowrap py-1 text-right font-normal">诊断动作</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.ticker} data-testid="holding-row" className="border-t border-line">
                      <td className="py-2.5 pr-1">
                        <span className="inline-flex items-center gap-1.5">
                          {r.weight_pct === null ? <span aria-hidden className="inline-block h-2.5 w-2.5 shrink-0 rounded-[3px] border border-dashed border-faint" /> : <Swatch cls={colorOf.get(r.ticker) ?? SERIES_REST} />}
                          {onOpenStock ? (
                            <button type="button" data-testid="holding-open" onClick={() => onOpenStock(r.ticker)} className="min-h-11 whitespace-nowrap text-left text-body font-semibold text-accent">
                              {r.name || '—'}
                            </button>
                          ) : (
                            <span className="whitespace-nowrap text-body font-semibold text-ink">{r.name || '—'}</span>
                          )}
                        </span>
                      </td>
                      <td className="py-2.5 pr-1 text-sub">
                        <StockCode ticker={r.ticker} />
                      </td>
                      <td className="py-2.5 text-right text-body font-semibold text-ink">{r.weight_pct === null ? '—' : `${r.weight_pct.toFixed(1)}%`}</td>
                      <td className="py-2.5 text-right text-ink">{r.holding_days === null ? '—' : `${r.holding_days} 天`}</td>
                      <td className="py-2.5 pl-1 text-right">
                        <span className="whitespace-nowrap rounded-full bg-muted px-2 py-0.5 text-micro font-medium text-ink">{r.action}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          )}
          <AmountsCard view={amounts} rows={rows} hidden={hidden} onToggleHidden={onToggleHidden} />
          <Note>占比的分母只有持仓，不含现金。占比写"—"的那一行，电脑没有算出它的占比。动作是诊断规则给的，全部阈值是启发式的，待验证。</Note>
          {data.notes.map((n) => (
            <Bar key={n} tone="fix">
              {n}
            </Bar>
          ))}
          <SourceFoot>
            行情日 {data.page.as_of} · 字段白名单 {data.page.whitelist} · 来源：{doc?.source ?? '没有写明'}
          </SourceFoot>
        </>
      )}
    </div>
  )
}
