// 示例快照的生成器。全部是编的：代码、名称、条数、比例、时刻都不是任何人的持仓，
// 也不是系统的真实输出；交易日历只是把周一到周五当作交易日，不含真实的节假日。
//
// 文件的形状照后端导出（docs/v2/mobile_export.md）：入口 latest.json，路径 <数据日>/<树>/<文件>，
// 每个文件是通用外层结构。序列化方式也照后端（键排序、缩进 1、结尾换行），
// 生成之后就当作原始字节对待，应用里任何地方都不再重新序列化。
//
// 用户树的键写 me（与网关路径一致）。today.json 和 decisions.json 照后端 B3 的字段。
// 后端 v1 的快照里 personal_cards 永远是空数组。这里保留一个带个人持仓卡的场景，只用来验证禁止截图那条线。

import type { Bundle } from '../data/snapshot'
import { addB5, candidateDetail } from './b5'
import { exCode } from './codes'

type J = null | boolean | number | string | J[] | { [k: string]: J }

function sortKeys(x: J): J {
  if (Array.isArray(x)) return x.map(sortKeys)
  if (x !== null && typeof x === 'object') {
    const o: { [k: string]: J } = {}
    for (const k of Object.keys(x).sort()) o[k] = sortKeys(x[k])
    return o
  }
  return x
}

export function dumps(x: J): string {
  return JSON.stringify(sortKeys(x), null, 1) + '\n'
}

const SRC = '示例快照（fixture），不是系统输出'

export type { J }

export function env(status: string, asOf: string | null, expected: string, gen: string, data: J, reason: string | null = null, labels: string[] = [], notes: string[] = []): J {
  // 与后端的 with_staleness 相同：内容没问题但数据日落后于应到日，标陈旧。
  if (status === 'ok' && asOf !== null && asOf < expected) {
    status = 'stale'
    reason = `应为 ${expected}，现为 ${asOf}`
    labels = [...labels, `陈旧（截至 ${asOf}）`]
  }
  const noData = status === 'missing' || status === 'failed' || status === 'unknown'
  return { status, reason, as_of: noData && status === 'missing' ? null : asOf, expected_as_of: expected, generated_at: gen, source: SRC, labels, notes, data: noData ? null : data }
}

/** 示例日历：周一到周五。不含真实节假日。 */
export function exampleDays(from = '2026-08-17', to = '2027-12-31'): string[] {
  const out: string[] = []
  const d = new Date(`${from}T00:00:00Z`)
  const end = new Date(`${to}T00:00:00Z`)
  while (d <= end) {
    const w = d.getUTCDay()
    if (w >= 1 && w <= 5) out.push(d.toISOString().slice(0, 10))
    d.setUTCDate(d.getUTCDate() + 1)
  }
  return out
}

export const DAYS = exampleDays()

function nextDay(d: string): string {
  return DAYS[DAYS.indexOf(d) + 1]
}

export interface PersonalCard {
  item_id: string
  ref: string
  ticker: string
  name: string
  action: string | null
  rationale: string | null
  evidence: number
  can: boolean
  reason: string | null
}

export interface Opts {
  /** 数据日，也是决策日 */
  D: string
  /** 导出时的应到日，默认等于 D */
  E?: string
  /** 导出时刻 */
  gen: string
  /** 产物到齐时刻 */
  updatedAt: string
  status?: 'ok' | 'failed' | 'unknown'
  /** 纸面调仓：rebalance 是调仓日（30 条），none 是冻结了但 0 条，unfrozen 是没有冻结 */
  paper?: 'rebalance' | 'none' | 'unfrozen'
  paperCan?: boolean
  brain?: 'ok' | 'unfrozen'
  personal?: PersonalCard[]
  users?: boolean
  decisions?: boolean
  calendar?: boolean
  /** false：造一份没有 due_rule 的旧日历 */
  dueRule?: boolean
  /** 这份快照生成时纸面合并卡已经记过的状态 */
  paperStatus?: string
  productionFailed?: boolean
  /** 后端 B5：个股详情、记分牌、对账、复盘。缺省都有；false 就不放这几份文件 */
  b5?: boolean
  /** 个股详情：当日有没有四维评分文件。缺省有 */
  pillarsFile?: boolean
}

function card(o: { item_id: string; section: string; ref: string; kind?: string; ticker: string | null; name: string | null; action: string | null; side: string | null; rationale: string | null; evidence: number; visible: string; deadline: string; labels?: string[] }): J {
  return {
    item_id: o.item_id,
    section: o.section,
    view_ref: { ref_kind: o.kind ?? 'freeze', ref: o.ref },
    freeze_state: '实时冻结',
    drift: false,
    ticker: o.ticker,
    name: o.name,
    action: o.action,
    side_class: o.side,
    rationale: o.rationale,
    evidence_count: o.evidence,
    labels: o.labels ?? [],
    result_visible_at: o.visible,
    act_deadline: o.deadline,
    detail: {},
  }
}

export function makeBundle(o: Opts): Bundle {
  const D = o.D
  const E = o.E ?? D
  const gen = o.gen
  const next = nextDay(D)
  const visible = `${next}T09:25:00+08:00`
  const deadline = `${next}T15:00:00+08:00`
  const frozenAt = gen
  const files: Record<string, string> = {}
  const put = (tree: string, name: string, doc: J) => {
    files[`${D}/${tree}/${name}`] = dumps(doc)
  }
  const e = (status: string, data: J, reason: string | null = null, labels: string[] = [], notes: string[] = []) => env(status, D, E, gen, data, reason, labels, notes)

  // ---- judge/ ----
  const st = o.status ?? 'ok'
  if (st === 'failed') put('judge', 'status.json', e('failed', null, '这一天的数据更新没有完成'))
  else if (st === 'unknown') put('judge', 'status.json', e('unknown', null, '查不到这一天数据更新的状态'))
  else
    put(
      'judge',
      'status.json',
      e('ok', {
        data_through: D,
        expected_data_date: E,
        updated: D === E,
        updated_at: o.updatedAt,
        decision_date: D,
        next_session: next,
        next_decision_date: next,
        result_visible_at: visible,
        act_deadline: deadline,
        arrived_after_result_visible: new Date(o.updatedAt).getTime() >= new Date(visible).getTime(),
      }),
    )
  if (o.calendar !== false) {
    // 日历本身没有陈旧这回事：as_of 写的是应到日。
    put(
      'judge',
      'calendar.json',
      env(
        'ok',
        E,
        E,
        gen,
        {
          days: DAYS,
          through: DAYS[DAYS.length - 1],
          ...(o.dueRule === false ? {} : { due_rule: { tz: 'Australia/Sydney', time: '07:30', day_offset: 1, text: '某个交易日的数据应在悉尼次日 07:30 前到齐；在那之前数据日落后一天不算过期' } }),
        },
        null,
        [],
        ['手机用它判断今天应有哪个数据日；日历到期前要更新'],
      ),
    )
  }
  put('judge', 'regime.json', e('ok', { state: 'S3', state_name: '震荡轮动', raw_state: 'S3', raw_state_name: '震荡轮动', warmup: false, days_in_state: 7, rule_version: 'ex' }))
  const tier = (a: number, c: number, dd: number, cdd: number, ex: number): J => ({
    account_ret: a,
    control_ret: c,
    account_minus_control: Math.round((a - c) * 1e6) / 1e6,
    account_max_dd: dd,
    control_max_dd: cdd,
    avg_exposure: ex,
    pool_ew_ret: null,
    full_hs300_ret: null,
    n_days: 12,
    n: 12,
    start: '2026-11-09',
    end: D,
    first_trade: '2026-11-09',
  })
  put(
    'judge',
    'paper_summary.json',
    e(
      'ok',
      { tiers: { paper_a: tier(0.0123, 0.0101, -0.021, -0.018, 0.62), paper_b: tier(0.0117, 0.0101, -0.022, -0.018, 0.61), paper_c: tier(0.0098, 0.0101, -0.024, -0.018, 0.58) }, tier_note: '三档纸面账户用化名，按规模从小到大排' },
      null,
      [],
      ['纸面账户是模拟账户，不是任何人的真实账户；窗口很短，只作描述，不作结论'],
    ),
  )

  // ---- research/ ----
  const section = (name: string, file: string, ref: string, cards: J[], context: J, merged: boolean) => {
    put(
      'research',
      file,
      e('ok', {
        section: name,
        decision_date: D,
        view_ref: { ref_kind: 'freeze', ref },
        freeze_hash: ref + '0'.repeat(48),
        frozen_at: frozenAt,
        freeze_state: '实时冻结',
        drift: false,
        result_visible_at: visible,
        act_deadline: deadline,
        card_id: merged ? `card:${D}:${name}` : null,
        n_items: cards.length,
        cards,
        context,
      }),
    )
  }
  const unfrozen = (file: string) => put('research', file, env('missing', null, E, gen, null, '这一段还没有冻结', ['未冻结']))

  const paper = o.paper ?? 'rebalance'
  const paperRef = 'a1b2c3d4e5f60718'
  if (paper === 'unfrozen') unfrozen('paper_orders.json')
  else {
    const n = paper === 'rebalance' ? 30 : 0
    const cards: J[] = []
    for (let i = 1; i <= n; i++) {
      const buy = i <= 16
      const t = exCode(i)
      cards.push(
        card({
          item_id: `${D}:paper_orders:${t}:${buy ? 'buy' : 'sell'}`,
          section: 'paper_orders',
          ref: paperRef,
          ticker: t,
          name: `示例${String(i).padStart(2, '0')}`,
          action: buy ? 'buy' : 'sell',
          side: buy ? 'buy' : 'sell',
          rationale: 'ENS20 目标进出（由字段拼出）',
          evidence: 0,
          visible,
          deadline,
        }),
      )
    }
    section('paper_orders', 'paper_orders.json', paperRef, cards, { today_is_rebalance: paper === 'rebalance', next_rebalance: paper === 'rebalance' ? null : '2026-11-25' }, true)
  }
  if ((o.brain ?? 'ok') === 'unfrozen') unfrozen('brain.json')
  else
    section(
      'brain',
      'brain.json',
      'b2c3d4e5f6071829',
      [1, 2].map((i) =>
        card({ item_id: `${D}:brain:${exCode(40 + i)}:caution`, section: 'brain', ref: 'b2c3d4e5f6071829', ticker: exCode(40 + i), name: `示例4${i}`, action: 'caution', side: 'risk', rationale: null, evidence: 1, visible, deadline }),
      ),
      {},
      false,
    )
  section(
    'premarket',
    'candidates.json',
    'c3d4e5f607182930',
    Array.from({ length: 10 }, (_, k) =>
      ({
        ...(card({ item_id: `${D}:premarket:${exCode(50 + k)}:candidate`, section: 'premarket', ref: 'c3d4e5f607182930', ticker: exCode(50 + k), name: `示例5${k}`, action: 'candidate', side: 'buy', rationale: '四维合成分靠前（由字段拼出）', evidence: 2, visible, deadline, labels: [] }) as { [k: string]: J }),
        detail: candidateDetail(k),
      }) as J,
    ),
    {},
    false,
  )
  put('research', 'veto_summary.json', e('ok', { section: 'veto', decision_date: D, view_ref: { ref_kind: 'freeze', ref: 'd4e5f60718293041' }, frozen_at: frozenAt, freeze_state: '实时冻结', drift: false, n_items: 216 }))

  if (o.b5 !== false) addB5(put, D, E, gen, o.pillarsFile !== false)

  // ---- ops/ ----
  const step = (id: string, title: string, status: string, reason: string | null, detail: J = {}, labels: string[] = []): J => {
    const present = status !== 'missing' && status !== 'unknown'
    const stale = present && D < E
    if (status === 'ok' && stale) {
      status = 'stale'
      reason = `应为 ${E}，现为 ${D}`
    }
    return { id, title, status, reason, as_of: present ? D : null, expected_as_of: E, arrived_at: present ? o.updatedAt : null, missing: status === 'missing', stale, arrived_after_result_visible: false, last_available: null, labels, detail }
  }
  const brainMissing = (o.brain ?? 'ok') === 'unfrozen'
  const frozenN = 5 - (paper === 'unfrozen' ? 1 : 0) - (brainMissing ? 1 : 0)
  const steps: J[] = [
    step('production', '夜间生产', 'ok', null, { attempts: 1, failed_attempts: 0 }),
    step('formal_report', '正式日报', 'ok', null),
    step('research', '个股研究', 'ok', null, { state_raw: 'ok', llm_quota: { day_spent_usd: 1.25, daily_cap_usd: 5, temporary_until: '2026-11-14', cap_stopped: false, breach: false } }),
    brainMissing ? step('brain', '大脑标记', 'missing', '没有当日的大脑备忘（当天没有运行，或没有写出）') : step('brain', '大脑标记', 'ok', null),
    step('daily_v2', 'V2 增量', 'ok', null),
    step('regime', '市场态势', 'ok', null),
    step('regime_v4', '态势 v4（影子运行）', 'ok', null, {}, ['待验证']),
    step('paper_control', '纸面对照', 'ok', null),
    frozenN === 5
      ? step('ledger_freeze', '账本冻结', 'ok', null, { decision_date: D, n_ok: 5, n_sections: 5 })
      : step('ledger_freeze', '账本冻结', 'missing', `${frozenN}/5 段冻结。有段没有冻结`, { decision_date: D, n_ok: frozenN, n_sections: 5 }),
    step('ledger_chain', '账本链', 'ok', null, { n: 21, partial_tail: false }),
  ]
  const failedNight = o.productionFailed === true
  put(
    'ops',
    'health.json',
    e(
      'ok',
      {
        data_date: D,
        expected_data_date: E,
        stale_trading_days: DAYS.indexOf(E) - DAYS.indexOf(D),
        next_session: next,
        result_visible_at: visible,
        minutes_to_result_visible: 433,
        overall: D < E ? '部分陈旧' : frozenN === 5 ? '完整' : '仅核心',
        not_ok: frozenN === 5 ? [] : ['ledger_freeze'],
        exempt_not_ok: brainMissing ? ['brain'] : [],
        counts: {},
        steps,
        expected_day: D < E ? { date: E, status: failedNight ? 'failed' : 'missing', reason: failedNight ? '夜间生产失败（原话：FAILED），之后没有见到完成标记' : '运行日志里没有这一天的夜间生产', arrived_at: null } : null,
      },
      null,
      [],
      ['各环节的原话照录，不翻译成好或坏'],
    ),
  )
  put('ops', 'ledger.json', e('ok', { n: 21, head: '7f2a91c0d3e4f5a6b7c8d9e0f1a2b3c4', head_recorded_at: gen, by_kind: {}, hash_ok: true, errors: [], partial_tail: false, n_drift: 1, n_user_action: 0, status_verify_ok: true, status_run_at: gen, views_n: null }))

  // ---- 用户树（me）：today.json 照后端 B2 的 users_today ----
  if (o.users !== false) {
    const items: { [k: string]: J } = {}
    const can = o.paperCan ?? D === E
    const rec: J = {
      can,
      reason: can ? null : D < E ? `这是 ${D} 的内容，已经不是最新的决策日。现在记录会标为 late，不进主指标。` : `已过记录截止（${next.slice(5)} 北京 15:00）。现在记录会标为 late，不进主指标。`,
    }
    const noAction: J[] = []
    const empty: string[] = []
    // 纸面调仓：逐条和合并卡都在 items 里；空的合并卡不在。
    if (paper === 'rebalance') {
      for (let i = 1; i <= 30; i++) {
        const t = exCode(i)
        items[`${D}:paper_orders:${t}:${i <= 16 ? 'buy' : 'sell'}`] = { my_status: o.paperStatus ?? '未记录', recordable: rec }
      }
      // 合并卡带条数（后端 B3）。示例里要么都没记，要么都记了
      items[`card:${D}:paper_orders`] = { my_status: o.paperStatus ?? '未记录', recordable: rec, recorded_items: (o.paperStatus ?? '未记录') === '未记录' ? 0 : 30, total_items: 30 }
    } else if (paper === 'none') {
      noAction.push({ text: '今天不是调仓日，纸面账户没有委托，下一个调仓日 2026-11-25', hint: null })
    } else {
      empty.push('纸面调仓：这一段还没有冻结')
    }
    if (brainMissing) empty.push('大脑标记：这一段还没有冻结')
    else for (const i of [1, 2]) items[`${D}:brain:${exCode(40 + i)}:caution`] = { my_status: '未记录', recordable: rec }
    // 盘前候选不是待决定项：不进 items，只在这里有一行。
    noAction.push({ text: '盘前候选 10 只，不需要逐条决定', hint: '在研究页查看' })
    noAction.push({ text: '否决命中 216 条，已排除在候选之外', hint: null })
    const hasItems = Object.keys(items).length > 0
    if (!hasItems) {
      empty.push(`产物 ${o.updatedAt.slice(5, 16).replace('T', ' ')} 到齐（北京时间）`)
      empty.push(`账本冻结 ${frozenN}/5 段`)
    }
    const personal = o.personal ?? []
    put(
      'me',
      'today.json',
      e(
        'ok',
        {
          decision_date: D,
          items,
          personal_cards: personal.map((p) =>
            card({ item_id: p.item_id, section: 'personal_diagnosis', ref: p.ref, kind: 'view', ticker: p.ticker, name: p.name, action: p.action, side: 'sell', rationale: p.rationale, evidence: p.evidence, visible, deadline, labels: ['待验证'] }),
          ),
          personal_note: '个人持仓不在这个文件里；比例版由另一个任务生成，本阶段还没有',
          system: {
            artifacts_ready_at: st === 'ok' ? o.updatedAt : null,
            late: st === 'ok' && new Date(o.updatedAt).getTime() >= new Date(visible).getTime(),
            frozen_sections: frozenN,
            total_sections: 5,
          },
          no_action: noAction,
          empty_reasons: hasItems ? [] : empty,
          failure:
            st !== 'ok'
              ? { raw: st === 'failed' ? '夜间生产失败（原话：FAILED），之后没有见到完成标记' : '夜间生产已开始，没有见到完成或失败标记（可能还在运行）', runbook: null, last_success: '2026-11-20' }
              : failedNight
                ? { raw: '夜间生产失败（原话：FAILED），之后没有见到完成标记', runbook: null, last_success: D }
                : null,
          review: null,
        },
        null,
        [],
        ['recordable 是生成这份文件那一刻的判断；手机要拿卡片上的 act_deadline 再比一次'],
      ),
    )
  }
  if (o.decisions !== false) {
    put(
      'me',
      'decisions.json',
      e('ok', {
        days: [
          {
            decision_date: '2026-11-24',
            pending: 2,
            recorded: 2,
            before_visible: 2,
            late: 0,
            items: [
              { item_id: '2026-11-24:brain:301297.SZ:caution', title: '301297.SZ 示例乙 · 留意风险', section: 'brain', did: '不照做', fraction: null, timing: '结果可见前', seen: '看到了当前冻结版', falsify_code: 'below_ma20', confidence: '中', seq: 143, hash: '7f2a91c0aa', scorable: true, chain: '主链' },
              { item_id: '2026-11-24:paper_orders:688593.SH:sell', title: '688593.SH 示例丙 · 卖出', section: 'paper_orders', did: '部分照做', fraction: 0.5, timing: '结果可见前', seen: '没有看到回执', falsify_code: null, confidence: null, seq: 144, hash: '19ab03ffee', scorable: true, chain: '主链' },
            ],
          },
          { decision_date: '2026-11-23', pending: 0, recorded: 0, before_visible: 0, late: 0, items: [] },
        ],
        summary: null,
        summary_note: '过程与结果的二乘二表还没有实现，这里不给数，也不给 0',
        window: { from: '2026-10-14', to: D, trading_days: 30 },
        incomplete_batches: 0,
        voided_batches: { n: 0, n_actions: 0 },
        mode: '主链加网关日志',
      }),
    )
  }

  const latest = dumps({ schema: 1, data_date: D, generation: 'example', path: D, index_sha256: '0'.repeat(64), generated_at: gen })
  return { latestRaw: latest, files }
}

/** 改写一份文件的原文；用来造坏响应 */
export function withFile(b: Bundle, path: string, raw: string | null): Bundle {
  const files = { ...b.files }
  if (raw === null) delete files[path]
  else files[path] = raw
  return { latestRaw: b.latestRaw, files }
}

/** 取出一份文件解析后改一下再放回去（只用于造示例；应用代码不这样做） */
export function patchFile(b: Bundle, path: string, fn: (doc: Record<string, unknown>) => void): Bundle {
  const doc = JSON.parse(b.files[path]) as Record<string, unknown>
  fn(doc)
  return withFile(b, path, dumps(doc as J))
}
