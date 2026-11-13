import { useState } from 'react'
import type { DecisionDay, DecisionItem, SyncState, UsersDecisions } from '../contract/types'
import { vUsersDecisions } from '../contract/validate'
import { DocView, PageHead, SecTitle } from '../components/layout'
import { FALSIFY_OPTIONS } from '../components/RecordSheet'
import { ReceiptBlock } from '../components/TodayCard'
import { Bar, EmptyState, StatusPill } from '../components/status'
import type { Records } from '../data/recorder'
import { load, type Bundle, type Clock } from '../data/snapshot'
import type { SecureState } from '../native/privacyScreen'
import { md, weekday } from '../util/time'

// 决策日志（产品方案 5.7）。先看过程，再看结果：结果栏默认折叠。
// 读用户树的 decisions.json。这个文件后端还没有产出，结构是客户端的提议。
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
            第 {it.seq} 条 · {it.hash.slice(0, 8)}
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

export function Decisions({
  bundle,
  clock,
  sync,
  localZone,
  secure,
  records,
  example = false,
}: {
  bundle: Bundle
  clock: Clock
  sync: SyncState
  localZone?: string
  secure: SecureState
  /** 这次打开应用之后记下的，还没有出现在快照里 */
  records: Records
  /** 下面的列表是示例数据：后端还没有决策日志这个文件 */
  example?: boolean
}) {
  const doc = load<UsersDecisions>(bundle, clock, 'me', 'decisions.json', vUsersDecisions)
  const session = Object.values(records).flat()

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
      {example ? (
        <Bar tone="amber" testId="decisions-example">
          示例数据。家里的电脑还没有导出决策日志，下面"过程乘结果"和"按决策日"两块的内容是编的，不是你的记录。你这次打开之后记下的在最上面，那是真的。
        </Bar>
      ) : null}
      {session.length > 0 ? (
        <>
          <SecTitle>这次打开之后记下的（还没有进快照）</SecTitle>
          <div className="mx-3">
            {session.map((e) => (
              <ReceiptBlock key={e.req.idem} entry={e} />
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
            ) : null}
            <SecTitle>按决策日</SecTitle>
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
