import type { PaperSummary, SyncState } from '../contract/types'
import { vPaperSummary } from '../contract/validate'
import { DocView, PageHead, SecTitle } from '../components/layout'
import { Bar } from '../components/status'
import { load, type Bundle, type Clock } from '../data/snapshot'

// 纸面账本（产品方案 5.3 的第一块：净值对照）。读 judge/paper_summary.json。
// 只有比例，没有持仓代码，没有资金规模；三档用化名。持仓和成交明细不在本阶段。

const TIER_NAME: Record<string, string> = { paper_a: '纸面一档', paper_b: '纸面二档', paper_c: '纸面三档' }

function pct(x: number | null): string {
  if (x === null) return '—'
  const v = x * 100
  return `${v > 0 ? '+' : ''}${v.toFixed(2)}%`
}

export function Paper({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<PaperSummary>(bundle, clock, 'judge', 'paper_summary.json', vPaperSummary)
  return (
    <div data-testid="paper" data-view={doc.view.kind}>
      <PageHead title="纸面账本" sub="模拟账户与对照（沪深 300 加现金）的比较 · 只读" />
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => {
          const names = Object.keys(d.tiers).sort()
          return (
            <>
              <SecTitle>净值对照（自首笔成交以来，不含当日盘中）</SecTitle>
              {names.length === 0 ? <Bar tone="fix">这份对照里没有任何一档。</Bar> : null}
              {names.map((k) => {
                const t = d.tiers[k]
                return (
                  <div key={k} data-testid="paper-tier" className="mx-3 my-1.5 rounded-xl border border-line bg-paper px-3 py-2.5">
                    <div className="flex justify-between text-xs text-sub">
                      <span>{TIER_NAME[k] ?? k}</span>
                      <span>
                        {t.start ?? '—'} 到 {t.end ?? '—'}
                      </span>
                    </div>
                    <table className="num mt-1 w-full border-collapse text-[12.5px]">
                      <tbody>
                        <tr>
                          <td className="py-0.5 text-sub">账户</td>
                          <td className="py-0.5 text-right">{pct(t.account_ret)}</td>
                          <td className="py-0.5 pl-3 text-sub">对照</td>
                          <td className="py-0.5 text-right">{pct(t.control_ret)}</td>
                        </tr>
                        <tr>
                          <td className="py-0.5 text-sub">账户减对照</td>
                          <td className="py-0.5 text-right">{pct(t.account_minus_control)}</td>
                          <td className="py-0.5 pl-3 text-sub">平均仓位</td>
                          <td className="py-0.5 text-right">{t.avg_exposure === null ? '—' : `${(t.avg_exposure * 100).toFixed(0)}%`}</td>
                        </tr>
                        <tr>
                          <td className="py-0.5 text-sub">账户最大回撤</td>
                          <td className="py-0.5 text-right">{pct(t.account_max_dd)}</td>
                          <td className="py-0.5 pl-3 text-sub">对照最大回撤</td>
                          <td className="py-0.5 text-right">{pct(t.control_max_dd)}</td>
                        </tr>
                      </tbody>
                    </table>
                    <p className="mt-1 text-xs text-sub">
                      窗口 {t.n ?? t.n_days ?? '—'} 个交易日，是描述，不进入判定。
                    </p>
                  </div>
                )
              })}
              <Bar tone="fix">三档不是三份证据：小档的持仓全在大档里，三档大体是同一批决定。</Bar>
              {d.tier_note ? <Bar tone="fix">{d.tier_note}</Bar> : null}
              <SecTitle>还没有的内容</SecTitle>
              <p className="px-[14px] text-xs text-sub">每档的持仓表、逐笔成交和未成交原因、下次调仓日期，后端还没有导出，这里不显示。</p>
            </>
          )
        }}
      </DocView>
    </div>
  )
}
