// 示例快照里后端 B5 的几份文件：个股详情目录和个股文件、记分牌、系统承诺对账、复盘。全部是编的。
import { exCode } from './codes'
import { sha256OfText } from '../util/sha256'
import { COST_BASIS_MWA, PAD_BASE, PAD_ROW } from '../data/amounts'
import type { KnownItem } from '../data/gateway'
// 形状照 docs/v2/mobile_export.md 第 12 节，以及 v2/app-backend-b5 用它自己的合成数据导出的文件。
// 另有一份示例的持仓比例版（mobile_gateway.md 6.4），只有白名单 hr-1 的五个字段，代码和名称都是编的。

import { DAYS, dumps, env, type J } from './build'
import STOCK_S1 from './stock_s1.json'
import PROGRESS_S1 from './progress_s1.json'

const SRC = '示例快照（fixture），不是系统输出'
void SRC

const PILLARS: [string, string][] = [
  ['fundamental', '基本面'],
  ['events', '消息事件'],
  ['flow', '资金情绪'],
  ['price', '量价波动'],
]

/** 个股详情的文件名：代码小写、点换成下划线（与后端 stock_file 相同） */
export function stockFile(ticker: string): string {
  return `stock_${ticker.toLowerCase().replace(/\./g, '_')}.json`
}

/** 盘前候选卡片的细节（排名、合成分等）。第 0 只带一个风险标记 */
export function candidateDetail(k: number): J {
  return { rank: k + 1, composite: 72.5 - k, composite_label: null, ens_pct: Math.round((0.97 - k / 100) * 100) / 100, industry: '示例行业', weight: null, risk_flags: k === 0 ? [{ kind: 'event', text: '示例风险标记' }] : [], confidence: null }
}

interface Pick {
  t: string
  name: string
  section: string
  title: string
  ref: string
  action: string
  side: string
  rationale: string | null
  evidence: number
  detail: J
  inPool: boolean
  thin: boolean
}

/** P3-35：样例块的标记段名改成示例票所在名单的段（由合成样例改出；日期不动，每天一个段） */
function withSection(prices: J, section: string): J {
  const p = prices as { marks: { date: string }[] } | null
  if (!p) return null
  return { ...(p as object), marks: p.marks.map((m) => ({ date: m.date, sections: [section] })) } as J
}

export function addB5(put: (tree: string, name: string, doc: J) => void, D: string, E: string, gen: string, pillarsFile: boolean): void {
  const e = (status: string, data: J, reason: string | null = null, labels: string[] = [], notes: string[] = []) => env(status, D, E, gen, data, reason, labels, notes)
  // 名单上的票：候选 exCode(50) 到 exCode(59)（示例50 到示例59），大脑 exCode(41)、exCode(42)。
  // 示例50 有一个否决"无法核查"项和一维覆盖不足；示例51 不在研究池；示例41、示例42 有大脑标记。
  const picks: Pick[] = []
  for (let k = 0; k < 10; k++)
    picks.push({ t: exCode(50 + k), name: `示例5${k}`, section: 'premarket', title: '盘前候选', ref: 'c3d4e5f607182930', action: 'candidate', side: 'buy', rationale: '四维合成分靠前（由字段拼出）', evidence: 2, detail: candidateDetail(k), inPool: k !== 1, thin: k === 0 })
  for (const i of [1, 2])
    picks.push({ t: exCode(40 + i), name: `示例4${i}`, section: 'brain', title: '大脑标记', ref: 'b2c3d4e5f6071829', action: 'caution', side: 'risk', rationale: null, evidence: 1, detail: {}, inPool: true, thin: false })
  const noFile = `${D} 没有四维评分文件。最近一份是 2026-11-20，不拿它顶替`
  const index: J[] = []
  let nth = 0
  for (const s of picks) {
    // 涨跌幅块（批次 2.3，预登记 18.3）：S1 导出代码在合成世界里导出的三只票的块，按名单顺序轮流用；不是任何真实行情。
    // 已知限制同纸面：样例日期截至 2026-11-06，早于示例的数据日
    const sample = (STOCK_S1 as unknown as { prices: J; prices_note: string }[])[nth++ % STOCK_S1.length]
    const hasPillars = pillarsFile && s.inPool
    const dims: { [k: string]: J } = {}
    const thin: string[] = []
    PILLARS.forEach(([key, cn], j) => {
      const isThin = s.thin && key === 'events'
      if (isThin) thin.push(cn)
      dims[key] = {
        name: cn,
        score: isThin ? null : 60 + j * 3.5,
        coverage: isThin ? 0.375 : 0.875,
        n_available: isThin ? '3/8' : '7/8',
        drivers: isThin ? [] : [0, 1, 2].map((d) => ({ feature: `${key.slice(0, 1)}_${'abc'[d]}`, subscore: Math.round((0.9 - d * 0.1) * 10) / 10, direction: d === 2 ? -1 : 1, contribution: 12.5 - d * 2 })),
        reason: isThin ? '可用子项不足一半（覆盖率低于 50%），这一维不给分' : null,
      }
    })
    const pillars: J = hasPillars
      ? {
          industry_sw_l1: '示例行业',
          in_pool: true,
          composite_eqw: 63.25,
          composite_note: '四维合成分是等权占位，未经验证',
          direction_note: '方向是常规解读，不是已验证的预测方向',
          raw_value_note: '子项的原值没有导出：导出不读子项的单位表，分不出哪些原值是价位，所以一律只给子项分、方向和贡献',
          dims,
        }
      : null
    const veto: J = hasPillars ? { hits: [], unknown: s.thin ? [{ rule: 'veto_holder_reduction', name: '大股东减持' }] : [], note: '“无法核查”不算未命中' } : null
    const flags = ((s.detail as { risk_flags?: J[] }).risk_flags ?? []) as J[]
    const data: J = {
      ticker: s.t,
      name: s.name,
      decision_date: D,
      on_lists: [
        {
          section: s.section,
          title: s.title,
          item_id: `${D}:${s.section}:${s.t}:${s.action}`,
          view_ref: { ref_kind: 'freeze', ref: s.ref },
          action: s.action,
          side_class: s.side,
          rationale: s.rationale,
          evidence_count: s.evidence,
          freeze_state: '实时冻结',
          detail: s.detail,
        },
      ],
      on_lists_note: '以下是冻结时的版本',
      evidence_note: '证据编号没有导出：卡片的白名单只放条数',
      pillars,
      pillars_reason: hasPillars ? null : pillarsFile ? '这只票不在今天的研究池，四维评分不计算' : noFile,
      pillars_source: '当日的四维评分文件（夜间生产算好的，不是冻结版）',
      wrong_if: {
        system: ['产生盘前名单的模型，前瞻判定还没有结论；档位和看点见记分牌', '降级线和下线线是预登记写定的，不由页面推断；数值见记分牌'],
        stock: {
          veto,
          veto_note: veto === null ? '没有当日评分，否决命中和无法核查项给不出' : null,
          thin_pillars: thin,
          risk_flags: flags,
          brain: s.section === 'brain' ? [{ action: s.action, rationale: '示例大脑备注（由字段拼出）', item_id: `${D}:brain:${s.t}:${s.action}` }] : [],
        },
        price: null,
        price_note: '价位层只在持仓诊断里有，公开的个股详情没有',
        mine_note: '我写下的证伪条件在我自己的决策日志里，不在这个文件里',
      },
      // P3-35：标记的段名改成这只示例票所在名单的段（由合成样例改出；日期不动，每天只留一个段），和“为什么在名单上”一致
      prices: withSection(sample.prices, s.section),
      prices_note: sample.prices_note,
    }
    put('research', stockFile(s.t), e('ok', data, null, hasPillars ? ['待验证'] : [], ['“为什么在名单上”是冻结时的版本；四维拆解是当日评分文件，不是冻结版', '四维合成分是等权占位，未经验证']))
    index.push({ ticker: s.t, name: s.name, file: stockFile(s.t), sections: [s.section], has_pillars: hasPillars })
  }
  put('research', 'stocks.json', e('ok', { decision_date: D, stocks: index, pillars_status: pillarsFile ? 'ok' : 'missing', pillars_reason: pillarsFile ? null : noFile }))

  const row = (object: string, horizon: string, seg: number, looks: number[], bounds: J, ric: number, be: number): J => ({
    object,
    horizon,
    forward_since: '2026-10-14',
    segment_weeks: seg,
    looks_at_segments: looks,
    look_boundaries: bounds,
    research_ic: ric,
    breakeven_ic: be,
    min_weeks_to_decide: 26,
    tier: null,
    tier_note: '档位由判定报告给出，导出不推断；现在没有读到判定报告',
    forward: null,
    forward_note: '前瞻数不显示：导出不计算前瞻标签；两次看点之间按预登记也不该显示',
    trials: null,
    trials_note: '未计算',
    // 进度轨道（批次 2.4，预登记 19.3、19.4）：S1 导出代码在合成世界里导出的 ENS20、ENS63 两行的进度块，按对象名取。
    // 只带 progress，progress_note 写 null：导出那句说明里有产品禁用词表里的词（已报主控，由导出那边改写），客户端不手改原文
    progress: (PROGRESS_S1 as unknown as { object: string; progress: J }[]).find((x) => x.object === object)?.progress ?? null,
    progress_note: null,
  })
  // 记分牌的来源是预登记的常数文件，as_of 照后端写应到日
  put(
    'judge',
    'scoreboard.json',
    env('ok', E, E, gen, {
      prereg: 'M1 前瞻判定的预登记',
      alpha_one_sided: 0.0125,
      z_downgrade: 1.645,
      rows: [row('ENS20', '20d', 4, [4, 8, 12, 16], { '4': 4.5877, '8': 3.244, '12': 2.6487, '16': 2.2939 }, 0.1454, 0.114), row('ENS63', '63d', 13, [4, 8], { '4': 3.1815, '8': 2.2497 }, 0.1548, 0.081)],
      not_available: [
        { object: '相对 Ridge 的增益', reason: '没有机器可读的来源：结论只在 M1 材料的文字里' },
        { object: '退出规则 X1 对 X0', reason: '没有接：竞技场的确认性结论要读竞技场的批次产物，导出本阶段不读它' },
        { object: '四维合成', reason: '没有机器可读的来源：前瞻还没有判定文件' },
        { object: '态势 v4', reason: '没有机器可读的来源：影子运行，没有判定文件' },
      ],
      order_note: '按对象名排，不按收益排',
    }),
  )

  // 对账：最近 20 个交易日，六种格子都出现
  const days = DAYS.filter((d) => d <= E).slice(-20)
  const pattern = ['未知', '未知', '未运行', '按时', '按时', '晚到', '按时', '补跑', '按时', '失败', '按时', '按时', '按时', '晚到', '按时', '按时', '按时', '按时', '按时', '按时']
  const why: Record<string, string | null> = { 按时: null, 晚到: '产物在结果可见之后才到齐', 补跑: '结果可见之后才开始运行', 失败: '这一天的数据更新没有完成', 未运行: '运行记录里没有这一天', 未知: '运行记录够不着这一天' }
  const recDays = days.map((d, i) => {
    const c = pattern[pattern.length - days.length + i]
    const has = c === '按时' || c === '晚到' || c === '补跑'
    return { date: d, cell: c, reason: why[c], arrived_at: has ? `${d}T23:40:00+08:00` : null, result_visible_at: `${d}T09:25:00+08:00`, frozen_ok: has ? 4 : 0, frozen_sections: has ? 4 : 0, frozen_backfilled: c === '补跑' ? 1 : 0 }
  })
  const byCell: { [k: string]: J } = {}
  for (const c of ['失败', '按时', '晚到', '未知', '未运行', '补跑']) byCell[c] = recDays.filter((x) => x.cell === c).length
  put(
    'judge',
    'reconcile_system.json',
    e('ok', {
      promise: ['每个交易日的产物在结果可见前到齐', '各段都冻结', '冻结是实时的，不是补建的'],
      days: recDays as J[],
      n_days: recDays.length,
      on_time: byCell['按时'],
      by_cell: byCell,
      frozen_note: null,
      cell_note: '“未运行”只说明运行记录里没有这一天，说明不了原因（关机、补跑没有发生等），所以不写成“关机”',
    }),
  )
  put('research', 'review.json', env('missing', null, E, gen, null, '复盘没有导出：复盘是桌面接口收到请求时现算的，磁盘上没有它的产物；导出不导入复盘的计算模块，也不替它算'))
}

/** 示例里的持仓比例版。代码是常见格式的编号，名称是编的，不是任何人的持仓 */
export function exampleHoldings(asOf: string, gen: string): string {
  const page = {
    as_of: asOf,
    holdings: [
      { action: '坚定持有', holding_days: 31, name: '示例甲', ticker: '605168.SH', weight_pct: 46.2 },
      { action: '分批止盈', holding_days: 12, name: '示例乙', ticker: '301297.SZ', weight_pct: 38.5 },
      { action: '止损卖出', holding_days: 5, name: '示例丙', ticker: '688593.SH', weight_pct: null },
    ],
    whitelist: 'hr-1',
  }
  // page_raw 照后端：键排序、紧凑写法
  const pageRaw = JSON.stringify(JSON.parse(dumps(page as J)))
  return JSON.stringify({
    as_of: asOf,
    data: { items: [], notes: ['旁路事件的开关没有打开：这一版没有事件，这些行不能记录'], page, page_raw: pageRaw, recordable: false, view: null },
    generated_at: gen,
    reason: null,
    schema_version: 1,
    source: '站长持仓的一次性任务（比例版，字段白名单 hr-1）',
    status: 'ok',
  })
}

/**
 * C12：示例里的持仓金额版（ha-1）。金额全是合成的，一看就是假的：每一个数（连总市值）都是同一个数字重复（66666.66、88888.88 这一类），页面上标"示例"。
 * 和比例版配对用的哈希照后端：比例版 data.page_raw 字符串的 UTF-8 sha256。三列恒等、总数等于各行市值之和。
 */
export function exampleAmounts(ratioRaw: string, gen: string): string {
  const ratio = JSON.parse(ratioRaw) as { as_of: string; data: { page_raw: string } }
  const data = {
    as_of: ratio.as_of,
    currency: 'CNY',
    format: 'ha-1',
    holdings: [
      { cost: '55555.55', market_value: '66666.66', ticker: '605168.SH', unrealized_pnl: '11111.11' },
      { cost: '33333.33', market_value: '22222.22', ticker: '301297.SZ', unrealized_pnl: '-11111.11' },
      { cost: '9999.99', market_value: null, ticker: '688593.SH', unrealized_pnl: null },
    ],
    cost_basis: COST_BASIS_MWA,
    ratio_page_sha256: sha256OfText(ratio.data.page_raw),
    scale: 2,
    total_market_value: '88888.88',
  }
  return padAmounts(JSON.stringify({ as_of: ratio.as_of, data, generated_at: gen, reason: null, schema_version: 1, source: '站长持仓的一次性任务（金额版，ha-1）', status: 'ok' }))
}

/** 照后端 amounts.pad：JSON 之后补 ASCII 空格到 1024 + 192 × 行数 字节（status 不是 ok 的按 0 行） */
export function padAmounts(json: string): string {
  const x = JSON.parse(json) as { status?: unknown; data?: { holdings?: unknown } | null }
  const rows = x.status === 'ok' && x.data && Array.isArray(x.data.holdings) ? x.data.holdings.length : 0
  const n = PAD_BASE + PAD_ROW * rows - new TextEncoder().encode(json).length
  if (n < 0) throw new Error('金额版比定长还长')
  return json + ' '.repeat(n)
}

/**
 * C13：示例里的持仓行为（act-1）。代码和名称都是编的（和示例持仓比例版同一组"示例××"），页面上每个代码旁有"示例"标签。
 * 形状照后端 mobile_holdings/actions.py：只有方向，没有股数、金额、成本、变化幅度；未动的只给只数。
 * 摘要和编号是编的十六进制（不是用盐算的），编号的前 16 位等于摘要的前 16 位，和后端的规矩一样。
 */
export const EXAMPLE_ACTIONS_DIGEST = 'c13ac13ac13ac13a0123456789abcdef0123456789abcdef0123456789abcdef'
const EX_ACT_ROWS: { ticker: string; name: string; action: '买入' | '卖出'; id: string }[] = [
  { ticker: '301297.SZ', name: '示例乙', action: '买入', id: '1a2b3c4d5e6f7081' },
  { ticker: '688593.SH', name: '示例丙', action: '卖出', id: '92a3b4c5d6e7f809' },
]

function prevExampleDay(d: string): string {
  const i = DAYS.indexOf(d)
  if (i > 0) return DAYS[i - 1]
  const t = new Date(`${d}T00:00:00Z`)
  do t.setUTCDate(t.getUTCDate() - 1)
  while (t.getUTCDay() === 0 || t.getUTCDay() === 6)
  return t.toISOString().slice(0, 10)
}

export function exampleActions(asOf: string, gen: string): string {
  const prev = prevExampleDay(asOf)
  const basis = `持仓库 ${prev} → ${asOf} 的股数变化方向`
  const page = {
    as_of: asOf,
    prev_date: prev,
    format: 'act-1',
    actions: EX_ACT_ROWS.map((r) => ({ ticker: r.ticker, name: r.name, action: r.action, decision_date: asOf, basis })),
    unchanged: 1,
  }
  const pageRaw = JSON.stringify(JSON.parse(dumps(page as J)))
  return JSON.stringify({
    as_of: asOf,
    data: {
      items: EX_ACT_ROWS.map((r) => ({ decision_item_id: `pv:${EXAMPLE_ACTIONS_DIGEST.slice(0, 16)}:${r.id}`, ticker: r.ticker })),
      notes: [],
      page,
      page_raw: pageRaw,
      recordable: true,
      view: { decision_date: asOf, digest: EXAMPLE_ACTIONS_DIGEST, page: 'holdings_actions' },
    },
    generated_at: gen,
    reason: null,
    schema_version: 1,
    source: '站长持仓的一次性任务（持仓行为，act-1）',
    status: 'ok',
  })
}

/** C13：示例的模拟网关认得的持仓行为条目。截止时刻放得很远：示例里记了都算按时 */
export function exampleActualKnown(asOf: string): KnownItem[] {
  return EX_ACT_ROWS.map((r) => {
    const id = `pv:${EXAMPLE_ACTIONS_DIGEST.slice(0, 16)}:${r.id}`
    return { item_id: id, view_ref: { ref_kind: 'view', ref: EXAMPLE_ACTIONS_DIGEST.slice(0, 16) }, result_visible_at: `${asOf.slice(0, 4)}-12-31T15:00:00+08:00`, act_deadline: `${asOf.slice(0, 4)}-12-31T15:00:00+08:00`, members: [id] }
  })
}
