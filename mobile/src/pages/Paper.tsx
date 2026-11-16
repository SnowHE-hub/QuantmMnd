import type { PaperSummary, SyncState } from '../contract/types'
import { vPaperSummary } from '../contract/validate'
import { Card, DocView, Lead, RawWords } from '../components/layout'
import { Empty, InfoButton } from '../components/ui'
import { load, type Bundle, type Clock } from '../data/snapshot'

// 持仓 · 纸面（设计第二轮，规格 4.4 的对比表；净值折线和回撤窄带属于批次 2，这里没有）。
// 读 judge/paper_summary.json。只有比例，没有持仓代码，没有资金规模；三档用化名。
// 三档合成一张对比表：全部同一字号、全部 ink 色，不用红绿，不用 ▲▼，正负看符号。短窗口的数不放大。

const TIER_NAME: Record<string, string> = { paper_a: '一档', paper_b: '二档', paper_c: '三档' }

/** 百分比，两位小数；正数带 +，负数用 −（U+2212） */
export function pct(x: number | null): string {
  if (x === null) return '—'
  const v = x * 100
  return `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(2)}%`
}

export function Paper({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<PaperSummary>(bundle, clock, 'judge', 'paper_summary.json', vPaperSummary)
  return (
    <div data-testid="paper" data-view={doc.view.kind}>
      <DocView
        doc={doc}
        sync={sync}
        localZone={localZone}
        head={
          <Lead
            info={
              <InfoButton label="纸面账户说明" title="纸面账户" testId="paper-info">
                <p className="m-0">纸面账户是模拟账户，不是任何人的真实账户。这里的数是相对起点的比例，不是金额。</p>
                <p className="m-0">三档大体是同一批决定（小档的持仓全在大档里），不能当成三份独立的证据。</p>
                <p className="m-0">对照是"沪深 300 加现金"，仓位和账户保持一致。</p>
                <p className="m-0">区间从首笔成交算起，不含当天盘中。</p>
              </InfoButton>
            }
          >
            模拟账户与对照的比较
          </Lead>
        }
      >
        {(d) => {
          const names = Object.keys(d.tiers).sort()
          if (names.length === 0) return <Empty title="这份对照里没有任何一档" />
          const t0 = d.tiers[names[0]]
          const row = (label: string, f: (k: string) => string) => (
            <tr className="border-t border-line" data-row={label}>
              <td className="py-2.5 text-left text-sub">{label}</td>
              {names.map((k) => (
                <td key={k} className="py-2.5 text-right text-ink" data-tier={k}>
                  {f(k)}
                </td>
              ))}
            </tr>
          )
          return (
            <Card testId="paper-compare">
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-t3 font-medium text-ink">三档对比</span>
                <span className="num text-t5 text-sub">{t0.n ?? t0.n_days ?? '—'} 个交易日</span>
              </div>
              <table className="num mt-2 w-full border-collapse text-t4" data-testid="paper-table">
                <thead>
                  <tr>
                    <th className="pb-2 text-left font-normal text-sub">
                      <span className="sr-only">指标</span>
                    </th>
                    {names.map((k) => (
                      <th key={k} className="pb-2 text-right font-normal text-ink">
                        {TIER_NAME[k] ?? k}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {row('账户收益', (k) => pct(d.tiers[k].account_ret))}
                  {row('对照收益', (k) => pct(d.tiers[k].control_ret))}
                  {row('账户减对照', (k) => pct(d.tiers[k].account_minus_control))}
                  {row('账户最大回撤', (k) => pct(d.tiers[k].account_max_dd))}
                  {row('对照最大回撤', (k) => pct(d.tiers[k].control_max_dd))}
                  {row('平均仓位', (k) => (d.tiers[k].avg_exposure === null ? '—' : `${(d.tiers[k].avg_exposure! * 100).toFixed(0)}%`))}
                </tbody>
              </table>
              <p className="mb-0 mt-2 text-t5 text-sub" data-testid="paper-note">
                时间还短，这些数只作描述，不用来下结论。
              </p>
              {d.tier_note ? <RawWords lines={[d.tier_note]} label="档位说明" testId="tier-note" /> : null}
            </Card>
          )
        }}
      </DocView>
    </div>
  )
}
