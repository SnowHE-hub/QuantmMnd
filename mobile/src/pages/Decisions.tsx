import { useState } from 'react'
import type { DecisionDay, DecisionItem, SyncState, UsersDecisions } from '../contract/types'
import { vUsersDecisions } from '../contract/validate'
import { EmptyTrack, Progress } from '../components/charts'
import { IconChevronDown, IconChevronRight } from '../components/icons'
import { DocView, Note, PageHead, SecTitle } from '../components/layout'
import { FALSIFY_OPTIONS } from '../components/RecordSheet'
import { ReceiptBlock } from '../components/TodayCard'
import { Bar, EmptyState, StatusPill } from '../components/status'
import type { Parked, Records } from '../data/recorder'
import { load, type Bundle, type Clock } from '../data/snapshot'
import type { SecureState } from '../native/privacyScreen'
import { WithExample } from '../components/stock'
import { decisionTitle } from '../data/action'
import { stockIndex } from '../data/stocks'
import { beijingMdhm, md, parseTs, weekday } from '../util/time'

// 决策日志（产品方案 5.7）。先看过程，再看结果：结果栏默认折叠。
// 读用户树的 decisions.json（后端导出，字段见 docs/v2/decision_ledger_users.md 第 5 节）。
// 二乘二表现在没有来源：summary 为空时显示服务器写的 summary_note，不显示 0。
// 这一页有个人的决定，禁止截图没有确认打开时不显示内容。
// C10：每个决策日一张卡；过程栏画成进度条（结果可见前已记几条 / 已记录几条），读屏读到的是完整的一句。

function Process({ it }: { it: DecisionItem }) {
  const falsify = it.falsify_code ? (FALSIFY_OPTIONS.find((o) => o.code === it.falsify_code)?.text ?? it.falsify_code) : null
  const did = it.did === '部分照做' && it.fraction !== null ? `部分照做（${it.fraction * 100}%）` : it.did
  return (
    <table className="mt-1.5 w-full border-collapse text-caption">
      <tbody>
        <tr>
          <td className="w-14 py-1 align-top text-sub">时点</td>
          <td className="py-1 text-ink">{it.timing === 'late' ? 'late，不进主指标' : it.timing}</td>
        </tr>
        <tr>
          <td className="py-1 align-top text-sub">所见</td>
          <td className="py-1 text-ink">{it.seen}</td>
        </tr>
        <tr>
          <td className="py-1 align-top text-sub">理由</td>
          <td className="py-1 text-ink">{falsify ? `写了证伪条件：${falsify}` : '没写证伪条件'}</td>
        </tr>
        <tr>
          <td className="py-1 align-top text-sub">信心</td>
          <td className="py-1 text-ink">{it.confidence ?? '没填'}</td>
        </tr>
        <tr>
          <td className="py-1 align-top text-sub">动作</td>
          <td className="py-1 text-ink">{did}</td>
        </tr>
        <tr>
          <td className="py-1 align-top text-sub">回执</td>
          <td className="num py-1 text-ink">
            第 {it.seq} 条 · {it.hash.slice(0, 8)} · 记在{it.chain}
          </td>
        </tr>
      </tbody>
    </table>
  )
}

function ItemCard({ it, nameOf }: { it: DecisionItem; nameOf: (ticker: string) => string | null }) {
  const [open, setOpen] = useState(false)
  return (
    <div data-testid="decision-item" className="mt-2.5 rounded-inner bg-muted px-3 py-2.5">
      <div className="text-body font-semibold text-ink">
        {/* C11.1（B-2）：按结构化字段自己拼"名称（代码.后缀） · 动作"，拿不到才回退到后端的标题 */}
        <WithExample text={decisionTitle(it, nameOf)} />
      </div>
      <div className="mt-1 text-micro text-faint">过程（记录时就固定，之后不变）</div>
      <Process it={it} />
      {!it.scorable ? <p className="mb-0 mt-1 text-caption text-sub">个人持仓的动作：能记，不能打分。</p> : null}
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="mt-1 inline-flex min-h-11 items-center text-caption font-medium text-accent">
        结果（到期后才有）{open ? '收起' : '展开'} ›
      </button>
      {open ? (
        <div data-testid="decision-result" className="mt-1.5 rounded-inner bg-surface px-2.5 py-2 text-caption text-sub">
          未到期，或结果还没有导出到手机。
          <br />1 日结果要打折：截止和退出是同一个收盘。
        </div>
      ) : null}
    </div>
  )
}

function DayRow({ day, nameOf }: { day: DecisionDay; nameOf: (ticker: string) => string | null }) {
  const [open, setOpen] = useState(false)
  const line = `${md(day.decision_date)}（${weekday(day.decision_date)}） · 待决定 ${day.pending} · 已记录 ${day.recorded} · 结果可见前 ${day.before_visible} · late ${day.late}`
  return (
    <div data-testid="decision-day" className="mx-gutter my-2.5 rounded-card bg-surface p-4 shadow-card">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="block w-full text-left">
        <span className="sr-only">{line}</span>
        <span aria-hidden className="flex items-center justify-between gap-2">
          <span className="num text-section text-ink">
            {md(day.decision_date)}
            <span className="ml-1 text-caption font-normal text-sub">{weekday(day.decision_date)}</span>
          </span>
          <span className="flex items-center gap-1 text-caption text-sub">
            {open ? '收起' : '展开'}
            {open ? <IconChevronDown size={16} /> : <IconChevronRight size={16} />}
          </span>
        </span>
        <span aria-hidden className="num mt-2.5 flex items-baseline justify-between text-caption">
          <span className="text-sub">结果可见前已记</span>
          <span className="font-semibold text-ink" data-testid="day-progress-text">
            {day.before_visible}/{day.recorded}
          </span>
        </span>
        <span className="mt-1.5 block">
          {day.recorded > 0 ? (
            <Progress done={day.before_visible} total={day.recorded} label={`结果可见前已记 ${day.before_visible}/${day.recorded}`} testId="day-progress" />
          ) : (
            <EmptyTrack label="还没有记录" />
          )}
        </span>
        <span aria-hidden className="num mt-2.5 flex flex-wrap gap-1.5 text-micro">
          <span className="rounded-full bg-muted px-2 py-0.5 text-ink">待决定 {day.pending}</span>
          <span className="rounded-full bg-muted px-2 py-0.5 text-ink">已记录 {day.recorded}</span>
          <span className={`rounded-full px-2 py-0.5 ${day.late > 0 ? 'bg-amber-soft text-amber' : 'bg-muted text-ink'}`}>late {day.late}</span>
        </span>
      </button>
      {open ? (
        day.items.length > 0 ? (
          day.items.map((it) => <ItemCard key={`${it.seq}-${it.item_id}`} it={it} nameOf={nameOf} />)
        ) : (
          <p className="mb-0 mt-2.5 text-caption text-sub">这一天没有记录。未记录的项一律显示未记录，不从任何数据推断你做了什么。</p>
        )
      ) : null}
    </div>
  )
}

const didText = (p: Parked) => (p.req.did === '部分照做' && p.req.fraction !== undefined ? `部分照做（${p.req.fraction * 100}%）` : p.req.did)

/**
 * 没记成的记录（Judge C3 的 BL-2）：被电脑明确拒绝的，和试了几次没有结果、已经移出待发队列的。
 * 它们加密落地在手机上，重开应用之后还在，直到用户自己点掉。用户确认过的决定不能无声消失。
 */
function ParkedList({ parked, onDismiss, onRetry }: { parked: Parked[]; onDismiss?: (idem: string) => void; onRetry?: (idem: string) => void }) {
  if (parked.length === 0) return null
  return (
    <div data-testid="parked">
      <SecTitle>没记成的记录（{parked.length} 条，账本里没有它们）</SecTitle>
      {parked.map((p) => {
        const at = parseTs(p.at)
        return (
          <div key={p.req.idem} data-testid="parked-item" data-kind={p.kind} className={`mx-gutter my-2.5 rounded-card p-4 text-caption shadow-card ${p.kind === 'rejected' ? 'bg-surface' : 'bg-amber-soft'}`}>
            <div className="text-body font-semibold text-ink">
              <span aria-hidden className={p.kind === 'rejected' ? 'text-ink' : 'text-amber'}>{p.kind === 'rejected' ? '✕ ' : '▲ '}</span>
              {p.kind === 'rejected' ? '被电脑拒绝，没有记录' : '需处理：试了几次没有结果，不确定写没写进去'}
            </div>
            <div className="num mt-1 break-all text-sub">
              <WithExample text={`卡片 ${p.req.item_id}`} />
            </div>
            <div className="mt-0.5">你选的是：{didText(p)}</div>
            <div className="mt-0.5">原因：{p.reason}</div>
            <div className="num mt-0.5 text-sub">{at ? `北京 ${beijingMdhm(at)}` : p.at}</div>
            <div className="mt-3 flex gap-2">
              {p.kind === 'stuck' && onRetry ? (
                <button type="button" data-testid="parked-retry" onClick={() => onRetry(p.req.idem)} className="min-h-11 rounded-full bg-accent px-4 py-1.5 text-caption font-medium text-on-accent">
                  用同一个编号重发
                </button>
              ) : null}
              {onDismiss ? (
                <button type="button" data-testid="parked-dismiss" onClick={() => onDismiss(p.req.idem)} className="min-h-11 rounded-full border border-line bg-surface px-4 py-1.5 text-caption font-medium text-ink">
                  我知道了，清除
                </button>
              ) : null}
            </div>
          </div>
        )
      })}
      <p className="mx-0 my-1 px-gutter text-caption text-sub">
        这些记录没有写进账本。要补记，回到今日页重新记一条（会是一条新的记录，时刻以电脑收到为准）。{parked.some((p) => p.kind === 'stuck') ? '"需处理"的可以先用同一个编号重发：如果其实已经写进去了，电脑会按重放处理，不会多记。' : ''}
      </p>
    </div>
  )
}

export function Decisions({
  bundle,
  clock,
  sync,
  localZone,
  secure,
  records,
  parked = [],
  expected = {},
  onDismissParked,
  onRetryParked,
}: {
  bundle: Bundle
  clock: Clock
  sync: SyncState
  localZone?: string
  secure: SecureState
  /** 这次打开应用之后记下的，还没有出现在快照里 */
  records: Records
  /** 没记成的记录：被拒的和需处理的。落地在手机上，用户点掉才没 */
  parked?: Parked[]
  /** 合并卡应有的条数，按卡片编号。用来判断回执是不是只写进了一部分 */
  expected?: Record<string, number>
  onDismissParked?: (idem: string) => void
  onRetryParked?: (idem: string) => void
}) {
  const doc = load<UsersDecisions>(bundle, clock, 'me', 'decisions.json', vUsersDecisions)
  const names = stockIndex(bundle)
  const nameOf = (t: string) => names.get(t)?.name ?? null
  // 被拒的和需处理的在上面那一块单列，这里不重复
  const session = Object.values(records)
    .flat()
    .filter((e) => e.state !== 'rejected' && e.state !== 'stuck')

  if (secure !== 'ok') {
    return (
      <div data-testid="decisions" data-view="hidden">
        <PageHead title="决策日志" />
        <Bar tone="amber" testId="secure-hidden" title="个人内容已隐藏">
          {secure === 'pending' ? '正在确认可以显示个人内容。' : '这一页的内容没有显示，原因见上方。'}
        </Bar>
      </div>
    )
  }

  return (
    <div data-testid="decisions" data-view={doc.view.kind}>
      <PageHead title="决策日志" sub="先看过程，再看结果 · 这一页禁止截图" />
      <ParkedList parked={parked} onDismiss={onDismissParked} onRetry={onRetryParked} />
      {session.length > 0 ? (
        <>
          <SecTitle>在手机上记下、还没有进快照的</SecTitle>
          <div className="mx-gutter">
            {session.map((e) => (
              <ReceiptBlock key={e.req.idem} entry={e} expectedN={expected[e.req.item_id]} />
            ))}
          </div>
        </>
      ) : null}
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => (
          <>
            {d.summary ? (
              <>
                <SecTitle>过程乘结果（只写独立决定的个数）</SecTitle>
                <div className="mx-gutter my-2 grid grid-cols-2 gap-2" data-testid="decision-summary">
                  {(
                    [
                      ['好过程好结果', d.summary.good_good],
                      ['好过程坏结果', d.summary.good_bad],
                      ['坏过程好结果', d.summary.bad_good],
                      ['坏过程坏结果', d.summary.bad_bad],
                    ] as [string, number][]
                  ).map(([name, n]) => (
                    <div key={name} className="rounded-card bg-surface px-3.5 py-3 text-caption text-sub shadow-card">
                      <b className="num block text-title text-ink">{n}</b>
                      {name}
                    </div>
                  ))}
                </div>
                <p className="mx-0 my-1 px-gutter text-caption text-sub">
                  <StatusPill text="只计数" />
                  过程达标的定义事先写死：结果可见前记录，有显示回执，写了证伪条件。样本不够时只给个数，不给比率。
                </p>
              </>
            ) : (
              <>
                <SecTitle>过程乘结果</SecTitle>
                <p className="mx-gutter my-1 rounded-inner bg-surface px-3.5 py-3 text-caption text-sub shadow-card" data-testid="decision-summary-note">
                  <StatusPill text="还没有" />
                  {d.summary_note ?? '这一块还没有数。不是 0，是没有算。'}
                </p>
              </>
            )}
            {d.incomplete_batches > 0 ? (
              <Bar tone="amber" testId="decisions-incomplete">
                有 {d.incomplete_batches} 批记录没有写完（部分写入）。已经写进去的各算一条，列在下面；没写完的批会在同一个编号重发时补完。
              </Bar>
            ) : null}
            {d.voided_batches.n > 0 ? (
              <p className="mx-0 my-1 px-gutter text-caption text-sub" data-testid="decisions-voided">
                已作废 {d.voided_batches.n} 批，共 {d.voided_batches.n_actions} 条动作。作废的不算数，不列在下面。
              </p>
            ) : null}
            <SecTitle>按决策日</SecTitle>
            <Note testId="decisions-window">
              {md(d.window.from)} 到 {md(d.window.to)}，最近 {d.window.trading_days} 个交易日 · 来源：{d.mode}
            </Note>
            {d.days.length === 0 ? (
              <EmptyState
                title="还没有记录"
                lead="未记录的项一律显示未记录，不从任何数据推断你做了什么。"
                reasons={[]}
              />
            ) : (
              d.days.map((day) => <DayRow key={day.decision_date} day={day} nameOf={nameOf} />)
            )}
          </>
        )}
      </DocView>
    </div>
  )
}
