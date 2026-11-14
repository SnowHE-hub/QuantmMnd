import type { HoldingsRatioDoc, SyncState } from '../contract/types'
import type { ViewState } from '../contract/viewState'
import { PageHead } from '../components/layout'
import { Bar, ErrorState, OfflineBar, StaleBar } from '../components/status'
import type { SecureState } from '../native/privacyScreen'

// 账本标签下的"我的持仓"：站长持仓的比例版（后端 B5，mobile_gateway.md 6.4）。
// 这一页属于个人层：禁止截图没有确认打开、或者没有通过指纹或锁屏密码确认时，什么内容都不画。
// 只显示五样：代码、名称、占比、持有天数、诊断动作。页面上没有任何金额的位置，也不留"金额需要连上电脑"之类的空格（裁决 D3）。
// 这份文件在家里电脑的内存文件系统上，电脑重启后暂时没有：按缺失显示原因。
export function Holdings({
  secure,
  doc,
  view,
  note,
  sync,
  localZone,
}: {
  secure: SecureState
  /** 手机上这一份（已经过白名单核对）；没有是 null */
  doc?: HoldingsRatioDoc | null
  view?: ViewState
  /** 最近一次没有取到新的一份时的说明 */
  note?: string | null
  sync?: SyncState
  localZone?: string
}) {
  if (secure !== 'ok') {
    return (
      <div data-testid="holdings" data-view="hidden">
        <PageHead title="我的持仓" />
        <Bar tone="amber" testId="secure-hidden">
          {secure === 'pending' ? '正在确认可以显示个人内容。' : '这一页的内容没有显示，原因见上方。'}
        </Bar>
      </div>
    )
  }
  const v: ViewState = view ?? { kind: 'missing', reason: '这个安装包只看示例数据，没有持仓比例版' }
  const shows = v.kind === 'ok' || v.kind === 'stale' || v.kind === 'insufficient'
  const data = shows ? (doc?.data ?? null) : null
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
          {data.page.holdings.length === 0 ? (
            <Bar tone="fix">现在没有持仓。录入和导入请在电脑上做。</Bar>
          ) : (
            <table data-testid="holdings-table" className="num mx-3 mt-2 w-[calc(100%-24px)] border-collapse text-[12.5px]">
              <thead>
                <tr className="text-xs text-sub">
                  <th className="py-1 text-left font-normal">代码</th>
                  <th className="py-1 text-left font-normal">名称</th>
                  <th className="py-1 text-right font-normal">占比</th>
                  <th className="py-1 text-right font-normal">持有天数</th>
                  <th className="py-1 text-right font-normal">诊断动作</th>
                </tr>
              </thead>
              <tbody>
                {data.page.holdings.map((r) => (
                  <tr key={r.ticker} data-testid="holding-row" className="border-t border-line">
                    <td className="py-1.5">{r.ticker}</td>
                    <td className="py-1.5">{r.name || '—'}</td>
                    <td className="py-1.5 text-right">{r.weight_pct === null ? '—' : `${r.weight_pct.toFixed(1)}%`}</td>
                    <td className="py-1.5 text-right">{r.holding_days === null ? '—' : `${r.holding_days} 天`}</td>
                    <td className="py-1.5 text-right">{r.action}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="px-[14px] pt-2 text-xs text-sub">占比的分母只有持仓，不含现金。占比写"—"的那一行，电脑没有算出它的占比。动作是诊断规则给的，全部阈值是启发式的，待验证。</p>
          {data.notes.map((n) => (
            <Bar key={n} tone="fix">
              {n}
            </Bar>
          ))}
          <Bar tone="fix">
            <span className="text-[11px]">
              行情日 {data.page.as_of} · 字段白名单 {data.page.whitelist} · 来源：{doc?.source ?? '没有写明'}
            </span>
          </Bar>
        </>
      )}
    </div>
  )
}
