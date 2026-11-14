import { useState } from 'react'
import type { DecisionDay, DecisionItem, SyncState, UsersDecisions } from '../contract/types'
import { vUsersDecisions } from '../contract/validate'
import { DocView, PageHead, SecTitle } from '../components/layout'
import { FALSIFY_OPTIONS } from '../components/RecordSheet'
import { ReceiptBlock } from '../components/TodayCard'
import { Bar, EmptyState, StatusPill } from '../components/status'
import type { Parked, Records } from '../data/recorder'
import { load, type Bundle, type Clock } from '../data/snapshot'
import type { SecureState } from '../native/privacyScreen'
import { beijingMdhm, md, parseTs, weekday } from '../util/time'

// 决策日志（产品方案 5.7）。先看过程，再看结果：结果栏默认折叠。
// 读用户树的 decisions.json（后端导出，字段见 docs/v2/decision_ledger_users.md 第 5 节）。
// 二乘二表现在没有来源：summary 为空时显示服务器写的 summary_note，不显示 0。
// 这一页有个人的决定，禁止截图没有确认打开时不显示内容。

function Process({ it }: { it: DecisionItem }) {
  const falsify = it.falsify_code ? (FALSIFY_OPTIONS.find((o) => o.code === it.falsify_code)?.text ?? it.falsify_code) : null
  const did = it.did === '部分照做' && it.fraction !== null ? `部分照做（${it.fraction * 100}%）` : it.did
  return (
    <table className="mt-1 w-full border-collapse text-[12.5px]">
      <tbody>
        <tr>
          <td className="w-16 py-0.5 text-sub">时点</td>
          <td className="py-0.5">{it.timing === 'late' ? 'late，不进主指标' : it.timing}</td>
        </tr>
        <tr>
          <td className="py-0.5 text-sub">所见</td>
          <td className="py-0.5">{it.seen}</td>
        </tr>
        <tr>
          <td className="py-0.5 text-sub">理由</td>
          <td className="py-0.5">{falsify ? `写了证伪条件：${falsify}` : '没写证伪条件'}</td>
        </tr>
        <tr>
          <td className="py-0.5 text-sub">信心</td>
          <td className="py-0.5">{it.confidence ?? '没填'}</td>
        </tr>
        <tr>
          <td className="py-0.5 text-sub">动作</td>
          <td className="py-0.5">{did}</td>
        </tr>
        <tr>
          <td className="py-0.5 text-sub">回执</td>
          <td className="num py-0.5">
            第 {it.seq} 条 · {it.hash.slice(0, 8)} · 记在{it.chain}
          </td>
        </tr>
      </tbody>
    </table>
  )
}

function ItemCard({ it }: { it: DecisionItem }) {
  const [open, setOpen] = useState(false)
  return (
    <div data-testid="decision-item" className="mx-3 my-1.5 rounded-xl border border-line bg-paper px-3 py-2.5">
      <div className="font-semibold">{it.title}</div>
      <div className="mt-1 text-xs text-sub">过程（记录时就固定，之后不变）</div>
      <Process it={it} />
      {!it.scorable ? <p className="mt-1 text-xs text-sub">个人持仓的动作：能记，不能打分。</p> : null}
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="mt-1 text-[12.5px] text-accent">
        结果（到期后才有）{open ? '收起' : '展开'} ›
      </button>
      {open ? (
        <div data-testid="decision-result" className="mt-1 rounded-lg bg-soft px-2 py-1.5 text-xs text-sub">
          未到期，或结果还没有导出到手机。
          <br />1 日结果要打折：截止和退出是同一个收盘。
        </div>
      ) : null}
    </div>
  )
}

function DayRow({ day }: { day: DecisionDay }) {
  const [open, setOpen] = useState(false)
  return (
    <div data-testid="decision-day">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex w-full justify-between gap-2.5 border-b border-line px-[14px] py-[9px] text-left text-[13px]"
      >
        <span className="num">
          {md(day.decision_date)}（{weekday(day.decision_date)}） · 待决定 {day.pending} · 已记录 {day.recorded} · 结果可见前 {day.before_visible} · late {day.late}
        </span>
        <span className="shrink-0 text-sub">{open ? '收起' : '›'}</span>
      </button>
      {open ? (
        day.items.length > 0 ? (
          day.items.map((it) => <ItemCard key={`${it.seq}-${it.item_id}`} it={it} />)
        ) : (
          <p className="px-[14px] py-2 text-xs text-sub">这一天没有记录。未记录的项一律显示未记录，不从任何数据推断你做了什么。</p>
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
          <div key={p.req.idem} data-testid="parked-item" data-kind={p.kind} className="mx-3 my-1.5 rounded-xl border border-line bg-soft px-3 py-2.5 text-[12.5px]">
            <div className="font-semibold">
              <span aria-hidden>{p.kind === 'rejected' ? '✕ ' : '▲ '}</span>
              {p.kind === 'rejected' ? '被电脑拒绝，没有记录' : '需处理：试了几次没有结果，不确定写没写进去'}
            </div>
            <div className="num mt-1 text-sub">卡片 {p.req.item_id}</div>
            <div className="mt-0.5">你选的是：{didText(p)}</div>
            <div className="mt-0.5">原因：{p.reason}</div>
            <div className="num mt-0.5 text-sub">{at ? `北京 ${beijingMdhm(at)}` : p.at}</div>
            <div className="mt-2 flex gap-1.5">
              {p.kind === 'stuck' && onRetry ? (
                <button type="button" data-testid="parked-retry" onClick={() => onRetry(p.req.idem)} className="rounded-md border border-accent bg-accent px-[9px] py-1 text-xs text-white">
                  用同一个编号重发
                </button>
              ) : null}
              {onDismiss ? (
                <button type="button" data-testid="parked-dismiss" onClick={() => onDismiss(p.req.idem)} className="rounded-md border border-line bg-paper px-[9px] py-1 text-xs">
                  我知道了，清除
                </button>
              ) : null}
            </div>
          </div>
        )
      })}
      <p className="px-[14px] pb-1 text-xs text-sub">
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
  // 被拒的和需处理的在上面那一块单列，这里不重复
  const session = Object.values(records)
    .flat()
    .filter((e) => e.state !== 'rejected' && e.state !== 'stuck')

  if (secure !== 'ok') {
    return (
      <div data-testid="decisions" data-view="hidden">
        <PageHead title="决策日志" />
        <Bar tone="amber" testId="secure-hidden">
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
          <div className="mx-3">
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
                <div className="mx-3 my-1.5 grid grid-cols-2 gap-1.5" data-testid="decision-summary">
                  {(
                    [
                      ['好过程好结果', d.summary.good_good],
                      ['好过程坏结果', d.summary.good_bad],
                      ['坏过程好结果', d.summary.bad_good],
                      ['坏过程坏结果', d.summary.bad_bad],
                    ] as [string, number][]
                  ).map(([name, n]) => (
                    <div key={name} className="rounded-[10px] border border-line px-2.5 py-2 text-[12.5px]">
                      <b className="num block text-[20px]">{n}</b>
                      {name}
                    </div>
                  ))}
                </div>
                <p className="px-[14px] text-xs text-sub">
                  <StatusPill text="只计数" />
                  过程达标的定义事先写死：结果可见前记录，有显示回执，写了证伪条件。样本不够时只给个数，不给比率。
                </p>
              </>
            ) : (
              <>
                <SecTitle>过程乘结果</SecTitle>
                <p className="px-[14px] py-1 text-[12.5px] text-sub" data-testid="decision-summary-note">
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
              <p className="px-[14px] py-1 text-xs text-sub" data-testid="decisions-voided">
                已作废 {d.voided_batches.n} 批，共 {d.voided_batches.n_actions} 条动作。作废的不算数，不列在下面。
              </p>
            ) : null}
            <SecTitle>按决策日</SecTitle>
            <p className="px-[14px] pb-1 text-xs text-sub" data-testid="decisions-window">
              {md(d.window.from)} 到 {md(d.window.to)}，最近 {d.window.trading_days} 个交易日 · 来源：{d.mode}
            </p>
            {d.days.length === 0 ? (
              <EmptyState
                title="还没有记录"
                lead="未记录的项一律显示未记录，不从任何数据推断你做了什么。"
                reasons={[]}
              />
            ) : (
              d.days.map((day) => <DayRow key={day.decision_date} day={day} />)
            )}
          </>
        )}
      </DocView>
    </div>
  )
}
