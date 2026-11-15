import type { PaperSummary, SyncState } from '../contract/types'
import { vPaperSummary } from '../contract/validate'
import { DivergingBar, NumbersTable } from '../components/charts'
import { Card, DocView, Note, PageHead, SecTitle } from '../components/layout'
import { Bar } from '../components/status'
import { load, type Bundle, type Clock } from '../data/snapshot'

// 纸面账本（产品方案 5.3 的第一块：净值对照）。读 judge/paper_summary.json。
// 只有比例，没有持仓代码，没有资金规模；三档用化名。持仓和成交明细不在本阶段。
// C10：顶上一张"相对对照"卡，三档的超额各一行小条形（零在中间，一个数轴，三档同一个刻度）；
// 正负靠 ▲▼ 符号和明暗区分，不用红绿。下面每档一张卡，数字照旧。

const TIER_NAME: Record<string, string> = { paper_a: '纸面一档', paper_b: '纸面二档', paper_c: '纸面三档' }

export function pct(x: number | null): string {
  if (x === null) return '—'
  const v = x * 100
  return `${v > 0 ? '+' : ''}${v.toFixed(2)}%`
}

/** 超额的方向符号：正 ▲，负 ▼，零或没有是空 */
export function dirMark(x: number | null): string {
  if (x === null || x === 0) return ''
  return x > 0 ? '▲' : '▼'
}

export function Paper({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<PaperSummary>(bundle, clock, 'judge', 'paper_summary.json', vPaperSummary)
  return (
    <div data-testid="paper" data-view={doc.view.kind}>
      <PageHead title="纸面账本" sub="模拟账户与对照（沪深 300 加现金）的比较 · 只读" />
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => {
          const names = Object.keys(d.tiers).sort()
          const ex = names.map((k) => d.tiers[k].account_minus_control)
          const maxAbs = Math.max(0, ...ex.filter((x): x is number => x !== null).map((x) => Math.abs(x)))
          return (
            <>
              <SecTitle>净值对照（自首笔成交以来，不含当日盘中）</SecTitle>
              {names.length === 0 ? <Bar tone="fix">这份对照里没有任何一档。</Bar> : null}
              {names.length > 0 ? (
                <Card testId="paper-excess">
                  <div className="flex items-baseline justify-between">
                    <span className="text-section text-ink">账户减对照</span>
                    <span className="text-micro text-faint">零在中间 · 三档同一刻度</span>
                  </div>
                  <div className="mt-3 space-y-3">
                    {names.map((k) => {
                      const v = d.tiers[k].account_minus_control
                      return (
                        <div key={k} className="num grid grid-cols-[64px_1fr_76px] items-center gap-2.5 text-caption">
                          <span className="text-sub">{TIER_NAME[k] ?? k}</span>
                          {v === null || maxAbs === 0 ? (
                            <span className="text-faint">{v === null ? '没有数，不画' : '都是 0'}</span>
                          ) : (
                            <DivergingBar value={v} maxAbs={maxAbs} label={`${TIER_NAME[k] ?? k} 账户减对照 ${pct(v)}`} testId="excess-bar" />
                          )}
                          <span className="text-right font-semibold text-ink">
                            <span aria-hidden className="mr-0.5 text-[10px] text-sub">
                              {dirMark(v)}
                            </span>
                            {pct(v)}
                          </span>
                        </div>
                      )
                    })}
                  </div>
                  <NumbersTable testId="excess-numbers" head={['档', '账户', '对照', '账户减对照']} rows={names.map((k) => [TIER_NAME[k] ?? k, pct(d.tiers[k].account_ret), pct(d.tiers[k].control_ret), pct(d.tiers[k].account_minus_control)])} />
                </Card>
              ) : null}
              {names.map((k) => {
                const t = d.tiers[k]
                const cell = (label: string, value: string) => (
                  <div className="rounded-inner bg-muted px-3 py-2">
                    <div className="text-micro text-sub">{label}</div>
                    <div className="num text-body font-semibold text-ink">{value}</div>
                  </div>
                )
                return (
                  <Card key={k} testId="paper-tier">
                    <div className="flex items-baseline justify-between text-caption text-sub">
                      <span className="text-section text-ink">{TIER_NAME[k] ?? k}</span>
                      <span className="num">
                        {t.start ?? '—'} 到 {t.end ?? '—'}
                      </span>
                    </div>
                    <div className="mt-2 flex items-baseline gap-2">
                      <span className="num text-display text-ink">
                        <span aria-hidden className="mr-1 align-middle text-[16px] text-sub">
                          {dirMark(t.account_minus_control)}
                        </span>
                        {pct(t.account_minus_control)}
                      </span>
                      <span className="text-caption text-sub">账户减对照</span>
                    </div>
                    <div className="mt-3 grid grid-cols-2 gap-2">
                      {cell('账户', pct(t.account_ret))}
                      {cell('对照', pct(t.control_ret))}
                      {cell('账户最大回撤', pct(t.account_max_dd))}
                      {cell('对照最大回撤', pct(t.control_max_dd))}
                      {cell('平均仓位', t.avg_exposure === null ? '—' : `${(t.avg_exposure * 100).toFixed(0)}%`)}
                      {cell('窗口', `${t.n ?? t.n_days ?? '—'} 个交易日`)}
                    </div>
                    <p className="mb-0 mt-2 text-caption text-sub">
                      窗口 {t.n ?? t.n_days ?? '—'} 个交易日，是描述，不进入判定。
                    </p>
                  </Card>
                )
              })}
              <Bar tone="fix">三档不是三份证据：小档的持仓全在大档里，三档大体是同一批决定。</Bar>
              {d.tier_note ? <Bar tone="fix">{d.tier_note}</Bar> : null}
              <SecTitle>还没有的内容</SecTitle>
              <Note>每档的持仓表、逐笔成交和未成交原因、下次调仓日期，后端还没有导出，这里不显示。</Note>
            </>
          )
        }}
      </DocView>
    </div>
  )
}
