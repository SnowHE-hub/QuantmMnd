import { useContext, type ReactNode } from 'react'
import type { SyncState, TradingCalendar } from '../contract/types'
import { vCalendar } from '../contract/validate'
import { Card, DocView, Group, Note, PageHead, Row, SecTitle } from '../components/layout'
import { Tag } from '../components/ui'
import { ExampleMode } from '../components/stock'
import { load, readDoc, type Bundle, type Clock } from '../data/snapshot'
import {
  ATTR_GROUPS,
  ATTR_GROUP_TITLE,
  attrShown,
  nonTradingHead,
  pct,
  signedPct,
  vReview,
  type AttrDoc,
  type Counts,
  type Part,
  type ReviewBlock,
  type ReviewData,
} from '../data/review'
import type { SecureState } from '../native/privacyScreen'
import { md } from '../util/time'

// 复盘（方案 5.4；后端 C14：research/review.json 的 rv-1，站长的归因比例版 ra-1）。
// 顺序照 5.4 的表：一 昨日建议的事后对错 → 二 信号命中 → 三 市场回顾 → 四 持仓盈亏归因（只给站长，默认折叠）→ 五 明日观察。
// 第四块是个人内容：只有手上有归因文件时才画；门没过（禁截图没打开、没解锁）时不画。联网模式取不到这份文件（C18），整块不画。
// 外壳里决定禁截图和解锁门的那一行是 S2 冻结的，复盘子页进不了门；所以这一版第四块只在示例模式里画（合成数据），
// 不是示例模式时哪怕给了归因文件也不画：真实的归因要等 C18 取到、主控裁定怎么进门之后。

/** "算对 x / n"，加上比率或"—" */
function hitLine(c: { hits: number | null; n: number | null; rate: number | null }): string {
  return `算对 ${c.hits ?? '—'} / ${c.n ?? '—'} · ${pct(c.rate)}`
}

function SuggestionRow({ b }: { b: ReviewBlock }) {
  const right = b.state === 'ok' || b.state === 'insufficient' ? <span className="num">{hitLine(b)}</span> : <span className="text-sub">—</span>
  return <Row testId={`rv-block-${b.key}`} left={b.title} right={right} sub={b.reason ?? undefined} />
}

function countsRow(label: ReactNode, c: Counts, minN: number, testId: string, extra?: string) {
  const sub = [c.rate === null ? `样本 ${c.n}，门槛 ${minN}，只给计数` : null, extra ?? null].filter(Boolean).join(' · ')
  return <Row key={testId} testId={testId} left={label} right={<span className="num">{hitLine(c)}</span>} sub={sub || undefined} />
}

function PartView<R>({ title, part, render, testId }: { title: string; part: Part<R>; render: (r: R, i: number) => ReactNode; testId: string }) {
  return (
    <>
      <SecTitle>{title}</SecTitle>
      <Group testId={testId}>
        {part.state === 'missing' ? <Row left={<span className="text-sub">{part.reason}</span>} /> : part.rows.length === 0 ? <Row left={<span className="text-sub">这一项是 0 条</span>} /> : part.rows.map(render)}
      </Group>
    </>
  )
}

function regimeText(r: ReviewData['market']['regime']): string {
  if (r.state === 'missing') return '缺失'
  return `${r.name ?? r.code ?? '—'}${r.days_in_state !== null ? `（第 ${r.days_in_state} 天）` : ''}`
}

const asRate = (v: number | null) => (v === null ? null : v / 100)

function Attribution({ doc }: { doc: AttrDoc }) {
  return (
    <details data-testid="rv-attr" className="mx-gutter mb-3 rounded-card border border-line bg-surface p-4 shadow-e1">
      <summary className="flex min-h-11 cursor-pointer items-center text-t4 text-ink">四、持仓盈亏归因（只给站长，只有比例）</summary>
      {attrShown(doc) ? (
        <div data-testid="rv-attr-body" className="mt-2">
          <p className="m-0 text-t5 text-sub">
            {md(doc.data.page.prev_date)} → {md(doc.data.page.as_of)} · {doc.data.page.basis}
          </p>
          <p data-testid="rv-attr-identity" className="m-0 mt-1 flex items-center gap-1.5 text-t5 text-ink">
            <span>恒等式核对：</span>
            <Tag kind={doc.data.page.identity === '通过' ? 'outline' : 'warn'}>{doc.data.page.identity}</Tag>
            {doc.data.page.n_missing > 0 ? <span className="text-sub">· {doc.data.page.n_missing} 只缺收盘价，没算进去</span> : null}
          </p>
          {ATTR_GROUPS.map((g) => (
            <div key={g} data-testid={`rv-attr-${g}`} className="mt-3">
              <div className="text-t5 text-sub">{ATTR_GROUP_TITLE[g]}</div>
              {doc.data.page.groups[g].length === 0 ? <div className="text-t5 text-sub">这一项是 0 组</div> : null}
              {doc.data.page.groups[g].map((x) => {
                const w = x.contrib === null ? 0 : Math.min(100, Math.round(Math.abs(x.contrib) * 100))
                return (
                  <div key={x.group} className="mt-1">
                    <div className="flex justify-between gap-2 text-t4 text-ink">
                      <span className="min-w-0">{x.group}</span>
                      <span className="num">{x.contrib === null ? '—' : signedPct(x.contrib * 100, 1)}</span>
                    </div>
                    {x.contrib !== null ? (
                      <div className="mt-1 h-1.5 w-full overflow-hidden rounded-[3px] bg-muted" aria-hidden="true">
                        <div
                          data-testid="rv-attr-bar"
                          data-value={x.contrib}
                          className="h-full rounded-[3px] bg-s-neutral"
                          style={{ width: `${w}%` }}
                        />
                      </div>
                    ) : null}
                  </div>
                )
              })}
            </div>
          ))}
          {doc.data.notes.map((n) => (
            <p key={n} className="m-0 mt-2 text-t5 text-sub">
              {n}
            </p>
          ))}
        </div>
      ) : (
        <p data-testid="rv-attr-reason" className="mb-0 mt-2 text-t5 text-sub">
          {doc.reason ?? '持仓服务没有写原因'}
        </p>
      )}
    </details>
  )
}

export function Review({
  bundle,
  clock,
  sync,
  localZone,
  attr,
  secure = 'ok',
}: {
  bundle: Bundle
  clock: Clock
  sync: SyncState
  localZone?: string
  /** 站长的归因比例版。不给（undefined）就不画第四块：示例里别的场景，以及联网模式（取它要改 session.ts，列进 C18） */
  attr?: AttrDoc | null
  secure?: SecureState
}) {
  const doc = load<ReviewData>(bundle, clock, 'research', 'review.json', vReview)
  const days = readDoc<TradingCalendar>(bundle, 'judge', 'calendar.json', vCalendar)?.env.data?.days ?? null
  const head = nonTradingHead(days, clock.now, doc.data?.date ?? null)
  const example = useContext(ExampleMode)
  const showAttr = example && attr !== undefined && attr !== null && secure === 'ok'
  return (
    <div data-testid="review" data-view={doc.view.kind}>
      <PageHead title="复盘" sub="昨日建议的事后对错、信号命中、市场回顾、明日观察" />
      <DocView doc={doc} sync={sync} localZone={localZone} head={head ? <Note testId="rv-nontrading">{head}</Note> : null}>
        {(d) => (
          <>
            <SecTitle>
              一、昨日建议的事后对错 <Tag testId="rv-note">{d.suggestions.note}</Tag>
            </SecTitle>
            {d.suggestions.horizons.map((h) => (
              <Group key={h.horizon_td} testId={`rv-h${h.horizon_td}`}>
                <Row left={<span className="text-sub">持有 {h.horizon_td} 个交易日 · {md(h.decided)} 的建议</span>} />
                {h.state === 'missing' ? <Row left={<span className="text-sub">{h.reason}</span>} /> : h.blocks.map((b) => <SuggestionRow key={b.key} b={b} />)}
              </Group>
            ))}
            <Note>样本不到 {d.suggestions.min_n} 只给计数，命中率写“—”。</Note>

            <SecTitle>
              二、信号命中 · {md(d.signals.decided)} 的信号，持有 {d.signals.horizon_td ?? '—'} 个交易日
            </SecTitle>
            <Group testId="rv-pillars">
              {d.signals.pillars.state === 'missing' ? (
                <Row
                  testId="rv-pillars-missing"
                  left={d.signals.pillars.reason}
                  sub={d.signals.pillars.nearest_score_date ? `最近一份是 ${d.signals.pillars.nearest_score_date}，只供参考，不拿它顶替` : undefined}
                />
              ) : (
                d.signals.pillars.rows.map((r, i) =>
                  countsRow(r.name, r, d.signals.min_n, `rv-pillar-${i}`, r.base_n === null ? undefined : `研究池基准 ${pct(r.base_rate)}（${r.base_n} 只）`),
                )
              )}
            </Group>
            <PartView title="红队规则" part={d.signals.rules} testId="rv-rules" render={(r, i) => countsRow(<span className="num">{r.rule}</span>, r, d.signals.min_n, `rv-rule-${i}`)} />
            <PartView title="研究角色" part={d.signals.roles} testId="rv-roles" render={(r, i) => countsRow(<span className="num">{r.role}</span>, r, d.signals.min_n, `rv-role-${i}`)} />

            <SecTitle>三、市场回顾</SecTitle>
            <Card testId="rv-market">
              {d.market.indices.length > 0 ? (
                <div className="grid grid-cols-2 gap-2">
                  {d.market.indices.map((x, i) => {
                    const span = d.market.indices.length % 2 === 1 && i === d.market.indices.length - 1 ? 'col-span-2' : ''
                    return (
                      <div key={x.code} className={`rounded-inner bg-muted px-3 py-2.5 ${span}`}>
                        <div className="flex items-baseline justify-between gap-2">
                          <span className="truncate text-t5 font-medium text-ink">{x.name}</span>
                          <span className="num shrink-0 whitespace-nowrap text-t5 text-faint">{x.close === null ? '缺收盘点位' : x.close.toFixed(2)}</span>
                        </div>
                        <div className="num mt-1 text-t4 font-medium text-ink">当日 {signedPct(x.ret_1d)}</div>
                        <div className="num mt-0.5 text-t5 text-sub">
                          近 {d.market.lookback_td} 日 {signedPct(x.ret_nd)}
                        </div>
                      </div>
                    )
                  })}
                </div>
              ) : null}
              <div data-testid="rv-breadth" className={d.market.indices.length > 0 ? 'mt-3 border-t border-line pt-3' : ''}>
                <div className="flex items-baseline justify-between gap-2 text-t4">
                  <span className="font-medium text-ink">广度</span>
                  {d.market.breadth.state === 'missing' ? (
                    <span className="text-t5 text-sub">{d.market.breadth.reason}</span>
                  ) : (
                    <span className="num font-medium text-ink">上涨 {pct(asRate(d.market.breadth.up_pct))}</span>
                  )}
                </div>
                {d.market.breadth.state === 'ok' ? (
                  <>
                    {d.market.breadth.up_pct !== null && Number.isFinite(d.market.breadth.up_pct) ? (
                      <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-[3px] bg-muted" aria-hidden="true">
                        <div className="h-full rounded-[3px] bg-accent" style={{ width: `${Math.max(0, Math.min(100, Math.round(d.market.breadth.up_pct)))}%` }} />
                      </div>
                    ) : null}
                    <div className="num mt-1.5 text-t5 text-sub">
                      站上 20 日线 {pct(asRate(d.market.breadth.above_ma20_pct))} · 站上 60 日线 {pct(asRate(d.market.breadth.above_ma60_pct))} · 20 日新高 {d.market.breadth.new_high_20d ?? '—'} 只、新低 {d.market.breadth.new_low_20d ?? '—'} 只
                    </div>
                  </>
                ) : null}
              </div>
              <div data-testid="rv-limits" className="mt-3 flex items-baseline justify-between gap-2 border-t border-line pt-3 text-t4">
                <span className="font-medium text-ink">涨跌停</span>
                {d.market.limits.state === 'missing' ? (
                  <span className="text-t5 text-sub">{d.market.limits.reason}</span>
                ) : (
                  <span className="num text-t5 text-ink">
                    涨停 {d.market.limits.limit_up ?? '—'} · 跌停 {d.market.limits.limit_down ?? '—'} · 停牌 {d.market.limits.suspended ?? '—'}
                  </span>
                )}
              </div>
              <div data-testid="rv-regime" className="mt-3 flex items-baseline justify-between gap-2 border-t border-line pt-3 text-t4">
                <span className="font-medium text-ink">态势</span>
                <Tag kind="fill">{regimeText(d.market.regime)}</Tag>
              </div>
            </Card>

            {showAttr ? <Attribution doc={attr} /> : null}

            <SecTitle>五、明日观察</SecTitle>
            <Group testId="rv-watch">
              <Row left="下一交易日" right={<span className="num">{md(d.watch.next_session)}</span>} />
              <Row left="观察窗口到" right={<span className="num">{md(d.watch.window_end)}</span>} />
              <Row left="态势" right={regimeText(d.watch.regime)} />
            </Group>
            <Note>{d.watch.note}</Note>
            <Card testId="rv-explain">
              <p className="m-0 text-t5 text-sub">事后对错按持有期满后相对研究池平均的超额收益算；这一页是事后重算的版本。</p>
            </Card>
          </>
        )}
      </DocView>
    </div>
  )
}
