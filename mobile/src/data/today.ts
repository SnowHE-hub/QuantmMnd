import type {
  FreezeState,
  Health,
  JudgeStatus,
  MyStatus,
  Recordable,
  Regime,
  ResearchCard,
  Section,
  SectionDoc,
  Status,
  UsersToday,
  VetoSummary,
  ViewRef,
} from '../contract/types'
import { vHealth, vJudgeStatus, vRegime, vSectionDoc, vUsersToday, vVetoSummary } from '../contract/validate'
import type { ViewState } from '../contract/viewState'
import { md } from '../util/time'
import { load, type Bundle, type Clock, type Loaded } from './snapshot'

// 今日页的内容由手机从快照的几个文件拼出来。后端目前没有"今日"这个文件：
//   judge/status.json          决策日、下一交易日、结果可见时刻、截止时刻、产物几点到齐
//   research/paper_orders.json 纸面调仓的合并卡
//   research/brain.json、candidates.json、veto_summary.json  只取条数
//   judge/regime.json          态势
//   ops/health.json            冻结了几段、失败时的原话
//   users/u01/today.json       每张卡的记录状态和个人持仓卡（后端下一阶段才有，结构是客户端的提议）
// 整页的状态跟 judge/status.json 走。它失败、缺失、未知时，其余文件一概不显示。

/** 界面上的一张卡 */
export interface UiCard {
  /** 条目编号；合并卡是 card:<D>:<段> */
  item_id: string
  /** 合并卡：点一次由服务器对其中每一条各写一条动作 */
  merged: boolean
  n_items: number
  section: Section
  view_ref: ViewRef
  freeze_state: FreezeState
  frozen_at: string | null
  drift: boolean
  title: string
  rationale: string | null
  evidence_count: number | null
  labels: string[]
  result_visible_at: string
  act_deadline: string
  my_status: MyStatus
  recordable: Recordable
  /** 这张卡所在的文件自己是陈旧的 */
  docStale: boolean
}

export interface SectionRow {
  name: string
  status: Status
  reason: string | null
  unfrozen: boolean
}

export interface TodayModel {
  view: ViewState
  /** 出错时顶上写的那一天 */
  headDate: string | null
  frame: JudgeStatus | null
  freeze: { frozen: number; total: number; state: FreezeState } | null
  cards: UiCard[]
  sectionRows: SectionRow[]
  noAction: { text: string; hint: string | null }[]
  emptyReasons: string[]
  regime: { text: string; labels: string[]; status: Status; reason: string | null; asOf: string | null } | null
  /** 失败时机器上的原话；只来自 ops/，只有站长有 */
  failure: { raw: string | null; expectedDay: string | null } | null
  notes: string[]
  source: string | null
  asOf: string | null
  /** 页面上是否显示着个人持仓的内容 */
  hasPersonal: boolean
}

export const SECTION_NAME: Record<string, string> = {
  paper_orders: '纸面调仓',
  brain: '大脑标记',
  premarket: '公开候选',
  veto: '否决',
  personal_diagnosis: '我的持仓',
  falsify_hit: '证伪条件',
}

// 系统级的冻结状态取各段中最差的一个。
const FREEZE_RANK: Record<FreezeState, number> = { 实时冻结: 0, 补建: 1, 重算版: 2, 未冻结: 3 }

const NOT_SYNCED: Recordable = { can: false, reason: '个人层还没有这一项的记录状态，暂时不能记录' }

function statusOf(v: ViewState): Status {
  return v.kind
}

function viewReason(v: ViewState): string | null {
  return 'reason' in v ? v.reason : null
}

function mergedTitle(doc: SectionDoc): string {
  let buy = 0
  let sell = 0
  let other = 0
  for (const c of doc.cards) {
    if (c.side_class === 'buy') buy += 1
    else if (c.side_class === 'sell') sell += 1
    else other += 1
  }
  const parts = [`买 ${buy}`, `卖 ${sell}`]
  if (other > 0) parts.push(`其他 ${other}`)
  return `合并 ${doc.n_items} 条：${parts.join('、')}`
}

function itemTitle(c: ResearchCard): string {
  const who = [c.ticker, c.name].filter(Boolean).join(' ')
  const act = c.action ?? '没有写明动作'
  return who ? `${who} · ${act}` : act
}

export function buildToday(bundle: Bundle, clock: Clock): TodayModel {
  const status = load<JudgeStatus>(bundle, clock, 'judge', 'status.json', vJudgeStatus)
  const health = load<Health>(bundle, clock, 'ops', 'health.json', vHealth)

  const base: TodayModel = {
    view: status.view,
    headDate: status.env?.expected_as_of ?? status.env?.as_of ?? null,
    frame: null,
    freeze: null,
    cards: [],
    sectionRows: [],
    noAction: [],
    emptyReasons: [],
    regime: null,
    failure: null,
    notes: status.env?.notes ?? [],
    source: status.env?.source ?? null,
    asOf: status.env?.as_of ?? null,
    hasPersonal: false,
  }

  if (status.data === null) {
    if (status.view.kind === 'failed') {
      const prod = health.data?.steps.find((s) => s.id === 'production') ?? null
      const exp = health.data?.expected_day ?? null
      base.failure = {
        raw: prod?.reason ?? null,
        expectedDay: exp ? `${md(exp.date)}：${exp.reason ?? exp.status}` : null,
      }
    }
    return base
  }

  const frame = status.data
  const D = frame.decision_date
  const pageStale = status.view.kind === 'stale'

  const paper = load<SectionDoc>(bundle, clock, 'research', 'paper_orders.json', vSectionDoc)
  const brain = load<SectionDoc>(bundle, clock, 'research', 'brain.json', vSectionDoc)
  const cand = load<SectionDoc>(bundle, clock, 'research', 'candidates.json', vSectionDoc)
  const veto = load<VetoSummary>(bundle, clock, 'research', 'veto_summary.json', vVetoSummary)
  const regime = load<Regime>(bundle, clock, 'judge', 'regime.json', vRegime)
  const users = load<UsersToday>(bundle, clock, 'users/u01', 'today.json', vUsersToday)

  // 只用与决策日相同的那一天的内容；日期对不上的文件当作没有，不拿别的日子顶替。
  const same = <T extends { decision_date: string }>(l: Loaded<T>): T | null => (l.data && l.data.decision_date === D ? l.data : null)
  const paperD = same(paper)
  const brainD = same(brain)
  const candD = same(cand)
  const vetoD = same(veto)
  const usersD = same(users)

  const sections: { key: string; l: Loaded<{ decision_date: string; freeze_state: FreezeState }>; d: { freeze_state: FreezeState } | null }[] = [
    { key: 'paper_orders', l: paper, d: paperD },
    { key: 'brain', l: brain, d: brainD },
    { key: 'premarket', l: cand, d: candD },
    { key: 'veto', l: veto, d: vetoD },
  ]

  let worst: FreezeState = '实时冻结'
  let frozen = 0
  for (const s of sections) {
    const st: FreezeState = s.d ? s.d.freeze_state : '未冻结'
    if (s.d) frozen += 1
    if (FREEZE_RANK[st] > FREEZE_RANK[worst]) worst = st
    if (!s.d) {
      const wrongDay = s.l.data !== null
      base.sectionRows.push({
        name: SECTION_NAME[s.key],
        status: wrongDay ? 'missing' : statusOf(s.l.view),
        reason: wrongDay ? `手机上这一段是 ${md(s.l.data!.decision_date)} 的，不是 ${md(D)} 的` : viewReason(s.l.view),
        unfrozen: (s.l.env?.labels ?? []).includes('未冻结'),
      })
    }
  }
  // 账本一共冻结几段以健康摘要里账本自己的说法为准；读不到就只说公开的四段。
  const lf = health.data?.steps.find((s) => s.id === 'ledger_freeze')?.detail
  const lfOk = lf && lf.decision_date === D && typeof lf.n_ok === 'number' && typeof lf.n_sections === 'number'
  base.freeze = lfOk ? { frozen: lf.n_ok as number, total: lf.n_sections as number, state: worst } : { frozen, total: sections.length, state: worst }

  const stateOf = (id: string) => usersD?.items[id]

  if (paperD && paperD.card_id && paperD.n_items > 0) {
    const u = stateOf(paperD.card_id)
    base.cards.push({
      item_id: paperD.card_id,
      merged: true,
      n_items: paperD.n_items,
      section: 'paper_orders',
      view_ref: paperD.view_ref,
      freeze_state: paperD.freeze_state,
      frozen_at: paperD.frozen_at,
      drift: paperD.drift,
      title: mergedTitle(paperD),
      rationale: null,
      evidence_count: null,
      labels: paper.env?.labels ?? [],
      result_visible_at: paperD.result_visible_at,
      act_deadline: paperD.act_deadline,
      my_status: u?.my_status ?? '未记录',
      recordable: u?.recordable ?? NOT_SYNCED,
      docStale: paper.view.kind === 'stale',
    })
  }

  for (const c of usersD?.personal_cards ?? []) {
    const u = stateOf(c.item_id)
    base.cards.push({
      item_id: c.item_id,
      merged: false,
      n_items: 1,
      section: 'personal_diagnosis',
      view_ref: c.view_ref,
      freeze_state: c.freeze_state,
      frozen_at: null,
      drift: c.drift,
      title: itemTitle(c),
      rationale: c.rationale,
      evidence_count: c.evidence_count,
      labels: c.labels,
      result_visible_at: c.result_visible_at,
      act_deadline: c.act_deadline,
      my_status: u?.my_status ?? '未记录',
      recordable: u?.recordable ?? NOT_SYNCED,
      docStale: users.view.kind === 'stale',
    })
  }
  base.hasPersonal = base.cards.some((c) => c.section === 'personal_diagnosis')

  if (candD) base.noAction.push({ text: `公开候选 ${candD.n_items} 条`, hint: '未开启候选记录' })
  if (brainD) base.noAction.push({ text: `大脑标记 ${brainD.n_items} 条`, hint: null })
  if (vetoD) base.noAction.push({ text: `否决 ${vetoD.n_items} 只`, hint: null })

  if (base.cards.length === 0) {
    if (paperD) {
      const ctx = paperD.context
      if (ctx.today_is_rebalance === false) {
        base.emptyReasons.push(typeof ctx.next_rebalance === 'string' ? `不是调仓日，下次调仓 ${md(ctx.next_rebalance)}` : '不是调仓日')
      } else if (paperD.n_items === 0) {
        base.emptyReasons.push('纸面调仓这一段是 0 条')
      }
    }
    if (usersD) base.emptyReasons.push('个人持仓里没有需要决定的行')
  }
  if (!usersD) {
    const wrongDay = users.data !== null
    base.sectionRows.push({
      name: '个人层',
      status: wrongDay ? 'missing' : statusOf(users.view),
      reason: wrongDay ? `手机上个人层是 ${md(users.data!.decision_date)} 的，不是 ${md(D)} 的` : viewReason(users.view),
      unfrozen: false,
    })
  }

  if (regime.data) {
    const r = regime.data
    const days = r.days_in_state !== null ? ` · 第 ${r.days_in_state} 天` : ''
    base.regime = {
      text: `${r.state_name ?? r.state}${days}`,
      labels: [...(regime.env?.labels ?? []).filter((l) => !l.startsWith('陈旧')), ...(r.warmup ? ['预热期'] : [])],
      status: statusOf(regime.view),
      reason: viewReason(regime.view),
      asOf: regime.env?.as_of ?? null,
    }
  } else if (regime.view.kind !== 'missing' || regime.env !== null) {
    base.sectionRows.push({ name: '态势', status: statusOf(regime.view), reason: viewReason(regime.view), unfrozen: false })
  }

  base.frame = frame
  if (pageStale) {
    for (const c of base.cards) c.docStale = true
  }
  return base
}
