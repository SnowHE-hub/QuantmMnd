import type { Scoreboard as ScoreboardData, ScoreRow, SyncState } from '../contract/types'
import { rowProgressOf, vScoreboard } from '../contract/validate'
import { FixedStatement } from '../components/FixedStatement'
import { Card, DocView, Group, Row, RowSheet } from '../components/layout'
import { ProgressTrack } from '../components/progress'
import { Empty, InfoButton, Tag } from '../components/ui'
import { load, type Bundle, type Clock } from '../data/snapshot'

// 记分 · 记分牌（规格 4.8 的文字和空字段合并；批次 2.4 起每个对象加进度轨道，规格 5.5）。读 judge/scoreboard.json。
// 只显示预登记写定的常数。档位、前瞻数、试验次数都空着时，合成一句"首个看点之前没有前瞻数。"，不填 0，不由页面推断。
// 没有结论的对象合成一行，点开弹层逐个列出（电脑上的原话）。按对象名排，不按收益排。固定声明原文在首屏。
// 单位是"期"（每 5 个交易日一期），不是周。

function v(x: number | null | undefined, digits = 3): string {
  return x === null || x === undefined ? '—' : String(Math.round(x * 10 ** digits) / 10 ** digits)
}

/** 期限 20d → 20 日 */
function horizonText(h: string | null): string {
  const m = h ? /^(\d+)d$/.exec(h) : null
  return m ? `${m[1]} 日` : (h ?? '—')
}

function RowCard({ r, d, year }: { r: ScoreRow; d: ScoreboardData; year: string | null }) {
  const bounds = r.look_boundaries ? Object.entries(r.look_boundaries).sort((a, b) => Number(a[0]) - Number(b[0])) : []
  const per = r.segment_weeks
  const looks = (r.looks_at_segments ?? []).map((s) => (per !== null ? s * per : s))
  const allEmpty = r.tier === null && r.forward === null && r.trials === null
  const valCount = (r.tier !== null ? 1 : 0) + (r.forward !== null ? 1 : 0) + (r.trials !== null ? 1 : 0)
  const valCols = valCount === 1 ? 'grid-cols-1' : valCount === 2 ? 'grid-cols-2' : 'grid-cols-3'
  // 进度块（2.0 的块校验）：不合规只当没有，显示说明
  const progress = rowProgressOf(r)
  return (
    <Card testId="score-row">
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-2 text-t3 font-medium text-ink">
          {r.object} <Tag>{horizonText(r.horizon)}</Tag>
        </span>
        <InfoButton label={`${r.object} 说明`} title={r.object} testId="score-info">
          <p className="m-0">这里只有预登记时写定的常数，按对象名排，不按收益排。</p>
          <p className="m-0">"期"是检验的单位：每 5 个交易日算一期。"最少期数"是可以下结论的最少期数，不是总长。</p>
          <p className="m-0 num">
            单侧显著性水平 {v(d.alpha_one_sided, 4)}，降级线 z = {v(d.z_downgrade)}。
          </p>
          <p className="m-0">看点是预登记写定的检查时点，按段数算；作废和顺延由判定报告决定，进度条只是日历。</p>
        </InfoButton>
      </div>
      {allEmpty ? (
        <p className="mb-0 mt-1 text-t5 text-sub" data-testid="score-empty">
          首个看点之前没有前瞻数。
        </p>
      ) : (
        <div className={`num mt-2 grid ${valCols} gap-2 text-t4 text-ink`} data-testid="score-values">
          {r.tier !== null ? (
            <div className="rounded-inner bg-muted px-2.5 py-1.5">
              <div className="text-t5 text-faint">档位</div>
              <div className="mt-0.5 font-medium text-ink">{r.tier}</div>
            </div>
          ) : null}
          {r.forward !== null ? (
            <div className="rounded-inner bg-muted px-2.5 py-1.5">
              <div className="text-t5 text-faint">前瞻数</div>
              <div className="mt-0.5 font-medium text-ink">{v(r.forward)}</div>
            </div>
          ) : null}
          {r.trials !== null ? (
            <div className="rounded-inner bg-muted px-2.5 py-1.5">
              <div className="text-t5 text-faint">试验次数</div>
              <div className="mt-0.5 font-medium text-ink">{r.trials}</div>
            </div>
          ) : null}
        </div>
      )}
      {progress.block ? (
        <ProgressTrack object={r.object} p={progress.block} year={year} />
      ) : progress.note ? (
        <p data-testid="progress-note" className="mb-0 mt-2 text-t5 text-sub">
          {progress.note}
        </p>
      ) : null}
      <details data-testid="score-consts" className="mt-2 border-t border-line pt-1">
        <summary className="flex min-h-11 cursor-pointer items-center text-t4 text-accent">预登记的常数</summary>
        <dl className="num m-0 mt-1 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 rounded-inner bg-muted px-3 py-2.5 text-t5">
          <dt className="text-sub">前瞻起点</dt>
          <dd className="m-0 text-right text-ink">{r.forward_since ?? '—'}</dd>
          <dt className="text-sub">每段</dt>
          <dd className="m-0 text-right text-ink">{per ?? '—'} 期</dd>
          <dt className="text-sub">看点</dt>
          <dd className="m-0 text-right text-ink">{looks.length > 0 ? `第 ${looks.join('、')} 期` : '—'}</dd>
          <dt className="text-sub">看点边界</dt>
          <dd className="m-0 text-right text-ink">{bounds.length === 0 ? '—' : bounds.map(([, x]) => v(x)).join(' / ')}</dd>
          <dt className="text-sub">研究期 IC</dt>
          <dd className="m-0 text-right text-ink">
            {v(r.research_ic)} <Tag>研究期已看过</Tag>
          </dd>
          <dt className="text-sub">盈亏平衡 IC</dt>
          <dd className="m-0 text-right text-ink">{v(r.breakeven_ic)}</dd>
          <dt className="text-sub">最少期数</dt>
          <dd className="m-0 text-right text-ink">{r.min_weeks_to_decide ?? '—'} 期</dd>
        </dl>
      </details>
    </Card>
  )
}

export function Scoreboard({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<ScoreboardData>(bundle, clock, 'judge', 'scoreboard.json', vScoreboard)
  return (
    <div data-testid="scoreboard" data-view={doc.view.kind}>
      <DocView doc={doc} sync={sync} localZone={localZone} head={<FixedStatement />}>
        {(d) => (
          <>
            {d.rows.length === 0 ? <Empty title="预登记里没有任何对象" /> : d.rows.map((r) => <RowCard key={r.object} r={r} d={d} year={doc.env?.as_of?.slice(0, 4) ?? null} />)}
            {d.not_available.length > 0 ? (
              <Group testId="not-available">
                <RowSheet left={`还有 ${d.not_available.length} 个对象没有可读的结论`} title="电脑上的原话" testId="not-available-row" raw>
                  {d.not_available.map((x) => (
                    <p key={x.object} className="m-0">
                      <span className="text-ink">{x.object}</span>：{x.reason}
                    </p>
                  ))}
                  {[...d.rows.flatMap((r) => [r.tier_note, r.forward_note, r.trials_note]), d.order_note, d.prereg ? `来源：${d.prereg}` : null]
                    .filter((x, i, a): x is string => Boolean(x) && a.indexOf(x) === i)
                    .map((x) => (
                      <p key={x} className="m-0">
                        {x}
                      </p>
                    ))}
                </RowSheet>
              </Group>
            ) : (
              <Group>
                <Row left="每个对象都有可读的结论" />
              </Group>
            )}
          </>
        )}
      </DocView>
    </div>
  )
}
