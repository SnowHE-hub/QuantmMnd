import type {
  UserItemState,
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
import { beijingMdhm, md, parseTs } from '../util/time'
import { load, type Bundle, type Clock, type Loaded } from './snapshot'
import { counterFor, hasStockDetail, type Counter } from './counter'
import { actionText } from './action'

// 今日页的内容由手机从快照的几个文件拼出来：
//   judge/status.json          决策日、下一交易日、结果可见时刻、截止时刻、产物几点到齐
//   research/paper_orders.json 纸面调仓的合并卡
//   research/brain.json、candidates.json、veto_summary.json  只看有没有冻结
//   judge/regime.json          态势
//   ops/health.json            冻结了几段、失败时的原话
//   me/today.json              每张卡的记录状态、不需要你做的事、空状态的原因、失败原话、冻结段数
//                              （用户树，网关路径里写 me。个人持仓卡在 v1 的快照里永远是空的）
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
  /** 合并卡：快照里已有记录的条目数和总条目数。服务器没给就是空 */
  recorded_items: number | null
  total_items: number | null
  recordable: Recordable
  /** 这张卡所在的文件自己是陈旧的 */
  docStale: boolean
  /** 不为空：这张卡在手机上不能记，写的是原因；没有任何记录入口 */
  noRecord: string | null
  /** 只给显示用（C10）：单只票的名称、代码和动作；合并卡的买卖条数。title 仍是完整的一句 */
  show: CardShow
  /** C11：反方理由的条数（从个股详情推出来；推不出来写原因）。合并卡是系统层的汇总 */
  counter: Counter
  /** C11：这只票有没有个股详情文件（没有也能进去，进去之后写明缺失） */
  detail: boolean
  /** C11：个人层有没有这一项的记录状态。没有时（还没同步到）不给"记为 late"的入口，只置灰写原因 */
  stateKnown: boolean
}

/** 卡片上分开排版用的几样。名称是主，代码（带交易所后缀）是辅 */
export type CardShow =
  | { kind: 'stock'; name: string | null; ticker: string | null; act: string }
  | { kind: 'merged'; buy: number; sell: number; other: number; members: MergedMember[] }

/** 合并卡里的每一只：可以逐只进入个股详情 */
export interface MergedMember {
  ticker: string | null
  name: string | null
  /** 动作的中文（后端给的是代号，见 data/action.ts） */
  action: string | null
  /** 买、卖、其他：逐只列表按它分组 */
  side: 'buy' | 'sell' | 'other'
  detail: boolean
  /** 这一只的证据条数（后端每张卡都给） */
  evidence: number
}

/** 合并卡的系统层汇总反方：后端还没有为纸面调仓导出（C11 报告里列为待补），写"未提供" */
export const MERGED_COUNTER: Counter = { kind: 'none', reason: '纸面调仓的系统层反方，后端还没有导出，未提供' }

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
  failure: { raw: string | null; expectedDay: string | null; lastSuccess: string | null } | null
  /** 产物是否晚于结果可见才到（服务器判定） */
  late: boolean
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

function mergedSplit(doc: SectionDoc, bundle?: Bundle): { kind: 'merged'; buy: number; sell: number; other: number; members: MergedMember[] } {
  let buy = 0
  let sell = 0
  let other = 0
  for (const c of doc.cards) {
    if (c.side_class === 'buy') buy += 1
    else if (c.side_class === 'sell') sell += 1
    else other += 1
  }
  const members = doc.cards.map((c): MergedMember => ({
    ticker: c.ticker,
    name: c.name,
    action: actionText(c.action),
    side: c.side_class === 'buy' || c.side_class === 'sell' ? c.side_class : 'other',
    detail: bundle ? hasStockDetail(bundle, c.ticker) : false,
    evidence: c.evidence_count,
  }))
  return { kind: 'merged', buy, sell, other, members }
}

function mergedTitle(doc: SectionDoc): string {
  const { buy, sell, other } = mergedSplit(doc)
  const parts = [`买 ${buy}`, `卖 ${sell}`]
  if (other > 0) parts.push(`其他 ${other}`)
  return `合并 ${doc.n_items} 条：${parts.join('、')}`
}

/** 股票一律"名称（代码.后缀）"（主控裁决 D9），名称在前 */
function itemTitle(c: ResearchCard): string {
  const who = c.name && c.ticker ? `${c.name}（${c.ticker}）` : (c.name ?? c.ticker ?? '')
  const act = actionText(c.action) ?? '没有写明动作'
  return who ? `${who} · ${act}` : act
}

function stockShow(c: ResearchCard): CardShow {
  return { kind: 'stock', name: c.name, ticker: c.ticker, act: actionText(c.action) ?? '没有写明动作' }
}

/**
 * C11：今天还要你决定几条（本地提醒用）。只算这几样都成立的卡：页面不陈旧、能在手机上记、还没有记录、
 * 服务器说现在能记（没过截止）、这次打开之后也没在手机上记下（recorded 由调用方给）。
 * 整页失败、缺失、未知或陈旧时不知道，返回 null（不告诉原生一侧，提醒不发）。
 */
export function pendingCount(model: TodayModel, recorded: (itemId: string) => boolean = () => false): number | null {
  const k = model.view.kind
  if (model.frame === null || (k !== 'ok' && k !== 'insufficient')) return null
  return model.cards.filter((c) => !c.docStale && c.noRecord === null && c.my_status === '未记录' && c.recordable.can && !recorded(c.item_id)).length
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
    late: false,
  }
  const users = load<UsersToday>(bundle, clock, 'me', 'today.json', vUsersToday)

  if (status.data === null) {
    if (status.view.kind === 'failed') {
      // 失败原话优先取用户树里服务器写好的那份，没有再看健康摘要。
      const prod = health.data?.steps.find((s) => s.id === 'production') ?? null
      const exp = health.data?.expected_day ?? null
      const uf = users.data?.failure ?? null
      base.failure = {
        raw: uf?.raw ?? prod?.reason ?? null,
        expectedDay: exp ? `${md(exp.date)}：${exp.reason ?? exp.status}` : null,
        lastSuccess: uf?.last_success ?? null,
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
  // 账本一共冻结几段：先用用户树里服务器写的数，其次健康摘要里账本自己的说法，都读不到就只说公开的四段。
  const us = usersD?.system
  const lf = health.data?.steps.find((s) => s.id === 'ledger_freeze')?.detail
  const lfOk = lf && lf.decision_date === D && typeof lf.n_ok === 'number' && typeof lf.n_sections === 'number'
  base.freeze =
    us && us.frozen_sections !== null && us.total_sections !== null
      ? { frozen: us.frozen_sections, total: us.total_sections, state: worst }
      : lfOk
        ? { frozen: lf.n_ok as number, total: lf.n_sections as number, state: worst }
        : { frozen, total: sections.length, state: worst }
  base.late = us ? us.late : frame.arrived_after_result_visible

  // recordable 是生成快照那一刻的判断，快照不会自己变，所以拿卡片上的 act_deadline 再比一次。
  // can 为假不等于服务器会拒绝：晚记的照样收下、标成 late。能不能点由页面按陈旧页的规则定。
  const stateOf = (id: string, deadline: string): UserItemState | undefined => {
    const u = usersD?.items[id]
    if (!u) return undefined
    const at = parseTs(deadline)
    if (u.recordable.can && at !== null && clock.now.getTime() >= at.getTime()) {
      return { ...u, recordable: { can: false, reason: `已过记录截止（${beijingMdhm(at).replace(' ', ' 北京 ')}）。现在记录会标为 late，不进主指标。` } }
    }
    return u
  }

  if (paperD && paperD.card_id && paperD.n_items > 0) {
    const u = stateOf(paperD.card_id, paperD.act_deadline)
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
      recorded_items: u?.recorded_items ?? null,
      total_items: u?.total_items ?? null,
      recordable: u?.recordable ?? NOT_SYNCED,
      docStale: paper.view.kind === 'stale',
      noRecord: null,
      show: mergedSplit(paperD, bundle),
      counter: MERGED_COUNTER,
      detail: false,
      stateKnown: u !== undefined,
    })
  }

  // 大脑标记：一条一张卡。只有用户树里列为待决定项的才上首页；用户树读不到时只在下面给条数。
  for (const c of brainD?.cards ?? []) {
    const u = stateOf(c.item_id, c.act_deadline)
    if (!u) continue
    base.cards.push({
      item_id: c.item_id,
      merged: false,
      n_items: 1,
      section: 'brain',
      view_ref: c.view_ref,
      freeze_state: c.freeze_state,
      frozen_at: brainD!.frozen_at,
      drift: c.drift,
      title: itemTitle(c),
      rationale: c.rationale,
      evidence_count: c.evidence_count,
      labels: c.labels,
      result_visible_at: c.result_visible_at,
      act_deadline: c.act_deadline,
      my_status: u.my_status,
      recorded_items: null,
      total_items: null,
      recordable: u.recordable,
      docStale: brain.view.kind === 'stale',
      noRecord: null,
      show: stockShow(c),
      counter: counterFor(bundle, c.ticker),
      detail: hasStockDetail(bundle, c.ticker),
      stateKnown: true,
    })
  }

  // 个人持仓卡：v1 的快照里永远没有（比例版另走内存同步，本阶段不接）。
  // 这段代码留着是为了那条线接上之后不用再改页面；网关现在不收 pv: 开头的记录，所以这里一律不给记录入口。
  for (const c of usersD?.personal_cards ?? []) {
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
      my_status: '未记录',
      recorded_items: null,
      total_items: null,
      recordable: { can: false, reason: null },
      docStale: users.view.kind === 'stale',
      noRecord: '个人持仓的行本阶段还不能在手机上记录',
      show: stockShow(c),
      counter: counterFor(bundle, c.ticker),
      detail: hasStockDetail(bundle, c.ticker),
      stateKnown: false,
    })
  }
  base.hasPersonal = base.cards.some((c) => c.section === 'personal_diagnosis')

  if (usersD) {
    // 不需要你做的事、空状态的原因都由服务器写好，原样显示。
    base.noAction = usersD.no_action
    if (base.cards.length === 0) base.emptyReasons = usersD.empty_reasons
  } else {
    // 用户树读不到时，只能从研究层说出各段有几条。
    if (candD) base.noAction.push({ text: `盘前候选 ${candD.n_items} 只`, hint: null })
    if (brainD) base.noAction.push({ text: `大脑标记 ${brainD.n_items} 条`, hint: null })
    if (vetoD) base.noAction.push({ text: `否决命中 ${vetoD.n_items} 条`, hint: null })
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
