import type { HoldingsRatioDoc, SyncState } from '../contract/types'
import type { ViewState } from '../contract/viewState'
import { SERIES_REST, StackBar, Swatch, stackParts } from '../components/charts'
import { Card, Note, PageHead, SourceFoot } from '../components/layout'
import { Bar, ErrorState, OfflineBar, StaleBar } from '../components/status'
import type { SecureState } from '../native/privacyScreen'
import { StockCode } from '../components/stock'

// 账本标签下的"我的持仓"：站长持仓的比例版（后端 B5，mobile_gateway.md 6.4）。
// 这一页属于个人层：禁止截图没有确认打开、或者没有通过指纹或锁屏密码确认时，什么内容都不画。
// 只显示五样：名称、代码、占比、持有天数、诊断动作。页面上没有任何金额的位置，也不留"金额需要连上电脑"之类的空格（裁决 D3）。
// C10：占比画成一条水平堆叠条（只画占比），表格按"名称为主、代码为辅"排；名称前的色块对应条里的那一段。
// 堆叠条的文字等价物就是下面这张五列的表（条形另有读屏标签），不再另加一张表。
// 这份文件在家里电脑的内存文件系统上，电脑重启后暂时没有：按缺失显示原因。
export function Holdings({
  secure,
  doc,
  view,
  note,
  sync,
  localZone,
  onOpenStock,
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
      <PageHead title="我的持仓" sub="只读 · 比例版 · 这一页禁止截图和录屏" />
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
