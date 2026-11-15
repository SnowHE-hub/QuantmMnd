import type { Scoreboard as ScoreboardData, ScoreRow, SyncState } from '../contract/types'
import { vScoreboard } from '../contract/validate'
import { FixedStatement } from '../components/FixedStatement'
import { Card, DocView, Note, PageHead, SecTitle } from '../components/layout'
import { Bar, StatusPill } from '../components/status'
import { load, type Bundle, type Clock } from '../data/snapshot'

// 记分牌（产品方案 5.5；后端 B5 的 judge/scoreboard.json）。
// 只显示预登记写定的常数。档位、前瞻数、试验次数现在都是空的：空着的格子显示服务器写的原因，不填 0，不由页面推断。
// 没有机器可读来源的对象（not_available）逐个列出原因。按对象名排，不按收益排。顶部固定声明。
// C10：每个对象一张卡，常数排成两列的小格子；空着的格子用虚线框写明原因。

function v(x: number | null | undefined, digits = 3): string {
  return x === null || x === undefined ? '—' : String(Math.round(x * 10 ** digits) / 10 ** digits)
}

function Empty({ value, note, testId }: { value: number | string | null; note: string | null; testId: string }) {
  if (value !== null) return <span className="num">{value}</span>
  return (
    <span data-testid={testId} className="block rounded-[8px] border border-dashed border-line px-2 py-1 text-caption text-sub">
      空着：{note ?? '服务器没有写原因'}
    </span>
  )
}

function RowCard({ r }: { r: ScoreRow }) {
  const bounds = r.look_boundaries ? Object.entries(r.look_boundaries).sort((a, b) => Number(a[0]) - Number(b[0])) : []
  return (
    <Card testId="score-row" className="text-caption">
      <div className="flex items-center justify-between gap-2">
        <span className="text-section text-ink">{r.object}</span>
        <span className="num shrink-0 rounded-full bg-muted px-2.5 py-0.5 text-caption text-sub">期限 {r.horizon ?? '—'}</span>
      </div>
      <table className="mt-2 w-full border-collapse text-caption">
        <tbody>
          <tr>
            <td className="w-[92px] border-t border-line py-2 align-top text-sub">档位</td>
            <td className="border-t border-line py-2 text-ink">
              <Empty value={r.tier} note={r.tier_note} testId="tier-empty" />
            </td>
          </tr>
          <tr>
            <td className="w-[92px] border-t border-line py-2 align-top text-sub">前瞻自</td>
            <td className="num border-t border-line py-2 text-ink">{r.forward_since ?? '—'}</td>
          </tr>
          <tr>
            <td className="w-[92px] border-t border-line py-2 align-top text-sub">段长 / 看点</td>
            <td className="num border-t border-line py-2 text-ink">
              {r.segment_weeks ?? '—'} 周 / 第 {(r.looks_at_segments ?? []).join('、') || '—'} 段
            </td>
          </tr>
          <tr>
            <td className="w-[92px] border-t border-line py-2 align-top text-sub">看点边界</td>
            <td className="num border-t border-line py-2 text-ink">{bounds.length === 0 ? '—' : bounds.map(([k, x]) => `第 ${k} 段 ${v(x)}`).join('；')}</td>
          </tr>
          <tr>
            <td className="w-[92px] border-t border-line py-2 align-top text-sub">研究期 IC</td>
            <td className="num border-t border-line py-2 text-ink">
              {v(r.research_ic)} <StatusPill text="研究期（已看过）" tone="grey" />
            </td>
          </tr>
          <tr>
            <td className="w-[92px] border-t border-line py-2 align-top text-sub">盈亏平衡 IC</td>
            <td className="num border-t border-line py-2 text-ink">{v(r.breakeven_ic)}</td>
          </tr>
          <tr>
            <td className="w-[92px] border-t border-line py-2 align-top text-sub">判定所需最少</td>
            <td className="num border-t border-line py-2 text-ink">{r.min_weeks_to_decide ?? '—'} 周</td>
          </tr>
          <tr>
            <td className="w-[92px] border-t border-line py-2 align-top text-sub">前瞻数</td>
            <td className="border-t border-line py-2 text-ink">
              <Empty value={r.forward} note={r.forward_note} testId="forward-empty" />
            </td>
          </tr>
          <tr>
            <td className="w-[92px] border-t border-line py-2 align-top text-sub">试验次数</td>
            <td className="border-t border-line py-2 text-ink">
              <Empty value={r.trials} note={r.trials_note} testId="trials-empty" />
            </td>
          </tr>
        </tbody>
      </table>
    </Card>
  )
}

export function Scoreboard({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<ScoreboardData>(bundle, clock, 'judge', 'scoreboard.json', vScoreboard)
  return (
    <div data-testid="scoreboard" data-view={doc.view.kind}>
      <PageHead title="记分牌" sub="只有预登记写定的常数 · 不按收益排" />
      <FixedStatement />
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => (
          <>
            <Note>
              来源：{d.prereg}。单侧显著性水平 {v(d.alpha_one_sided, 4)}，降级线 z = {v(d.z_downgrade)}。{d.order_note ?? ''}
            </Note>
            {d.rows.length === 0 ? <Bar tone="amber">预登记里没有任何对象的常数。</Bar> : d.rows.map((r) => <RowCard key={r.object} r={r} />)}
            <SecTitle>没有机器可读来源的对象</SecTitle>
            {d.not_available.length === 0 ? (
              <Note>没有。</Note>
            ) : (
              <div data-testid="not-available">
                {d.not_available.map((x) => (
                  <div key={x.object} className="mx-gutter my-2 rounded-btn bg-surface px-4 py-3 text-caption shadow-card">
                    <span className="font-semibold text-ink">{x.object}</span>
                    <span className="text-sub">：{x.reason}</span>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </DocView>
    </div>
  )
}
