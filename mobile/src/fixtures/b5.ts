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
  // C15：实验页（ex-1）。编号、标题、章节都是编的（标题带“示例”），六种状态都出现，U16 写未揭盲
  put('judge', 'experiments.json', env('ok', E, E, gen, exampleExperiments()))
  // C16：擂台（ar-1）。结论原文、试验次数、净值都是编的；截止日比应到日早，所以是陈旧（琥珀色日期）
  const ar = exampleArena(E)
  put('judge', 'arena.json', env('ok', ar.data_through as string, E, gen, ar))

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
  // C14：复盘的公开部分（rv-1）。数字全是编的，指数名是"示例指数甲"一类
  put('research', 'review.json', e('ok', exampleReview(D), null, ['重算版']))
}

/** 示例数据日 d 往前第 k 个交易日 */
function backDays(d: string, k: number): string {
  let x = d
  for (let i = 0; i < k; i++) x = prevExampleDay(x)
  return x
}

const ratio = (hits: number, n: number, minN: number) => (n >= minN && n > 0 ? hits / n : null)
const cnt = (hits: number, n: number, minN: number) => ({ hits, n, rate: ratio(hits, n, minN) })
const block = (key: string, title: string, hits: number, n: number, minN: number) => {
  const rate = ratio(hits, n, minN)
  return { key, title, hits, n, rate, state: rate === null ? 'insufficient' : 'ok', reason: rate === null ? `样本 ${n}，门槛 ${minN}，只给计数` : null }
}

/**
 * C14：示例的复盘公开部分（rv-1）。形状照后端 mobile_export/build.py 的 review_data；数字是编的。
 * 第一块：持有 1 日的精选候选 24 只算对 15（到门槛，给命中率）、纸面委托 3 笔算对 2（不到门槛，只给计数）；
 * 持有 5 日那一期委托评价为空、盘前候选重算不出来。第二块的综合（等权）样本 8，不到门槛。
 */
export function exampleReview(D: string): J {
  const S = 20
  const H = 30
  const regime = { state: 'ok', code: 'range_rotation', name: '震荡轮动', days_in_state: 3 }
  return {
    format: 'rv-1',
    date: D,
    suggestions: {
      note: '重算版，不是当时展示的那一版',
      min_n: S,
      horizons: [
        {
          horizon_td: 1,
          decided: backDays(D, 1),
          state: 'ok',
          reason: null,
          blocks: [
            { key: 'diagnosis', title: '持仓诊断', hits: null, n: null, rate: null, state: 'personal', reason: '持仓诊断按你本人的持仓算，不进共享的研究层' },
            block('premarket', '精选候选', 15, 24, S),
            block('formal', '纸面委托', 2, 3, S),
          ],
        },
        {
          horizon_td: 5,
          decided: backDays(D, 5),
          state: 'ok',
          reason: null,
          blocks: [
            { key: 'diagnosis', title: '持仓诊断', hits: null, n: null, rate: null, state: 'personal', reason: '持仓诊断按你本人的持仓算，不进共享的研究层' },
            { key: 'premarket', title: '精选候选', hits: null, n: null, rate: null, state: 'missing', reason: '那天的盘前候选重算不出来，这一项没有评价' },
            { key: 'formal', title: '纸面委托', hits: null, n: null, rate: null, state: 'empty', reason: '正式日报只有少数几天，这一项暂时是 0 条' },
          ],
        },
      ],
    },
    signals: {
      decided: backDays(D, 5),
      horizon_td: 5,
      min_n: H,
      pillars: {
        state: 'ok',
        reason: null,
        nearest_score_date: null,
        rows: [
          { name: '综合（等权）', ...cnt(4, 8, H), base_n: 40, base_rate: 0.5 },
          { name: '基本面', ...cnt(5, 8, H), base_n: 40, base_rate: 0.5 },
          { name: '消息事件', ...cnt(3, 8, H), base_n: 40, base_rate: 0.5 },
          { name: '资金情绪', ...cnt(4, 8, H), base_n: 40, base_rate: 0.5 },
          { name: '量价波动', ...cnt(2, 8, H), base_n: 40, base_rate: 0.5 },
        ],
      },
      rules: { state: 'ok', reason: null, rows: [{ rule: 'brain_caution', ...cnt(2, 3, H) }, { rule: 'veto_event', ...cnt(22, 40, H) }] },
      roles: { state: 'ok', reason: null, rows: [{ role: 'A1', ...cnt(30, 35, H) }, { role: 'A2', ...cnt(2, 3, H) }] },
    },
    market: {
      lookback_td: 20,
      indices: [
        { code: '900901.SH', name: '示例指数甲', close: 4048.0, ret_1d: 0.05, ret_nd: 1.0 },
        { code: '900902.SZ', name: '示例指数乙', close: 2121.0, ret_1d: 1.0, ret_nd: -0.42 },
        { code: '900903.SH', name: '示例指数丙', close: null, ret_1d: null, ret_nd: null },
      ],
      breadth: { state: 'ok', reason: null, n: 5000, up_pct: 60, above_ma20_pct: 40, above_ma60_pct: 30, new_high_20d: 10, new_low_20d: 20 },
      limits: { state: 'ok', reason: null, limit_up: 42, limit_down: 7, suspended: 3, n: 5000 },
      regime,
    },
    watch: { next_session: nextExampleDay(D), window_end: nextExampleDay(nextExampleDay(nextExampleDay(nextExampleDay(nextExampleDay(D))))), regime, note: '和持仓有关的观察（止损距离、解禁、除权、定期报告）只在本机，不进共享的研究层' },
  } as J
}

/** 示例数据日后面第一个交易日 */
function nextExampleDay(d: string): string {
  const i = DAYS.indexOf(d)
  if (i >= 0 && i + 1 < DAYS.length) return DAYS[i + 1]
  const t = new Date(`${d}T00:00:00Z`)
  do t.setUTCDate(t.getUTCDate() + 1)
  while (t.getUTCDay() === 0 || t.getUTCDay() === 6)
  return t.toISOString().slice(0, 10)
}

/**
 * C14：示例的持仓盈亏归因比例版（ra-1）。组名用示例持仓的"示例××"，占比是编的；没有任何金额。
 * 每种分组的占比绝对值之和是 1（和后端的分母"各组当日盈亏绝对值之和"一致）。
 */
export function exampleAttribution(asOf: string, gen: string): string {
  const page = {
    as_of: asOf,
    basis: '贡献占比 = 该组当日盈亏 ÷ 各组当日盈亏绝对值之和',
    format: 'ra-1',
    groups: {
      by_board: [
        { contrib: 0.25, group: '主板' },
        { contrib: -0.5, group: '创业板' },
        { contrib: 0.25, group: '科创板' },
      ],
      by_pillar: [
        { contrib: 0.75, group: '综合分 Q5/5' },
        { contrib: -0.25, group: '—（不在研究池评分里）' },
      ],
      by_style: [
        { contrib: 0.5, group: '低波动' },
        { contrib: -0.5, group: '高波动' },
      ],
      by_ticker: [
        { contrib: -0.5, group: '示例乙（301297.SZ）' },
        { contrib: 0.25, group: '示例甲（605168.SH）' },
        { contrib: 0.25, group: '示例丙（688593.SH）' },
      ],
    },
    identity: '通过',
    n_missing: 0,
    prev_date: prevExampleDay(asOf),
  }
  return JSON.stringify({ as_of: asOf, data: { notes: [], page }, generated_at: gen, reason: null, schema_version: 1, source: '站长持仓的一次性任务（复盘归因，ra-1）', status: 'ok' })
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

const exSec = (key: string | null, title: string, level = 2) => ({ key, level, title, excerpt: null })
const exRes = (key: string | null, title: string, level = 2) => ({ key, level, title })
const exRow = (o: { [k: string]: J }): J => ({
  registered: null,
  commit: null,
  prereg_before_code: null,
  status_note: null,
  conclusion: null,
  conclusion_note: null,
  amendments: 0,
  deviated: null,
  result: 'visible',
  result_note: null,
  prereg_sections: [exSec('1', '问题'), exSec('2', '样本'), exSec('3', '判定规则'), exSec('4', '事后改动规则')],
  result_sections: [],
  ...o,
})

/**
 * C15：示例的实验列表（ex-1）。形状照后端 mobile_export/build.py 的 experiments_doc；内容是编的。
 * 六种状态都有：达标、未达标、未检测到、已偏离、未揭盲（U16 写死）、进行中（尚无结果一条、状态未解析一条）。
 * 结果一边只有章节标题，数字已换成 #（后端的规则）；摘录一律为空（后端预登记事后改动 1）。
 */
export function exampleExperiments(): J {
  const rows: J[] = [
    exRow({ key: 'X1_example_alpha', id: 'X1', title: '示例实验甲：盘前候选的事后命中', registered: '2026-10-20', commit: 'a1b2c3d', prereg_before_code: true, status: '达标', conclusion: '达标', amendments: 1, deviated: false,
      result_sections: [exRes('1', '一句话结论'), exRes('2', '样本'), exRes('3', '判定（# 个检验）'), exRes('3.1', '分组', 3), exRes('5', '局限')] }),
    exRow({ key: 'X2_example_beta', id: 'X2', title: '示例实验乙：否决规则的事件研究', registered: '2026-10-25', prereg_before_code: true, status: '未达标', conclusion: '未达标，提请不改规则', amendments: 2, deviated: false,
      result_sections: [exRes('1', '一句话结论'), exRes('2', '样本'), exRes('3', '判定'), exRes('4', '各规则')] }),
    exRow({ key: 'X3_example_gamma', id: 'X3', title: '示例实验丙：风格对照', registered: '2026-11-01', status: '未检测到', conclusion: '未检测到正向差异',
      result_sections: [exRes('2', '样本'), exRes('3', '判定'), exRes(null, '附：口径说明')] }),
    exRow({ key: 'X4_example_delta', id: 'X4', title: '示例实验丁：语义审核层', registered: '2026-11-06', prereg_before_code: true, status: '已偏离', conclusion: '已偏离预登记的样本规则', amendments: 3, deviated: true,
      result_sections: [exRes('1', '运行记录'), exRes('2', '主要指标'), exRes('8', '偏离与改动记录')] }),
    exRow({ key: 'U16_example', id: 'U16', title: '示例：U16 的预登记', registered: '2026-11-12', prereg_before_code: true, status: '未揭盲', result: 'blinded', result_note: '未揭盲，结果不可见' }),
    exRow({ key: 'X5_example_epsilon', id: 'X5', title: '示例实验戊：前瞻判定', registered: '2026-11-20', status: '进行中', result: 'none', result_note: '尚无结果' }),
    exRow({ key: 'X6_example_zeta', id: 'X6', title: '示例实验己：数字声明的绑定校验', status: '进行中', status_note: '状态未解析', amendments: 7,
      result_sections: [exRes('1', '测试集结果（第 # 轮）'), exRes('2', '误拒（# 条）'), exRes('4', '开发集')] }),
  ]
  const statuses = ['进行中', '达标', '未达标', '未检测到', '未揭盲', '已偏离']
  const counts: { [k: string]: J } = {}
  for (const st of statuses) counts[st] = rows.filter((r) => (r as { status: string }).status === st).length
  return {
    format: 'ex-1',
    source_note: '只读预登记目录里各文件的文件头和章节标题；结果文件不读正文',
    statuses,
    counts,
    unparsed: 1,
    unreadable: 0,
    experiments: rows,
  }
}

// C16 擂台示例：五种风格以 1 起点、每周五取一点（首日另取）。走势是编的确定性序列，不是任何真实回测。
// 截止日取应到日往前 30 个交易日，示例里总是陈旧。不标名次，CON 编得最高也照样排最后。
export function exampleArena(E: string): { [k: string]: J } {
  const days = DAYS.filter((d) => d <= E)
  const through = days[Math.max(days.length - 31, 10)]
  const span = days.filter((d) => d <= through)
  const fri = (d: string) => new Date(`${d}T00:00:00Z`).getUTCDay() === 5
  const pick = span.filter((d, i) => i === 0 || fri(d) || d === through)
  const drift = [0.0006, -0.0002, 0.0003, 0.0001, 0.0009]
  const styles = ['ENS', 'DEF', 'BAL', 'AGG', 'CON']
  const curves = styles.map((style, k) => ({
    style,
    points: k === 3 ? null : pick.map((d, i) => [d, i === 0 ? 1 : Math.round((1 + drift[k] * span.indexOf(d) + 0.004 * Math.sin(i + k)) * 10000) / 10000]),
    note: k === 3 ? '会计核对不通过，不画' : null,
  }))
  return {
    format: 'ar-1',
    conclusions: [
      { id: 'C1', tier: '档位 A', status: '未检测到正向差异', text: '未检测到正向差异（档位 A）：区间不包含年化 1pp 以上的正效应（示例）', text_note: null },
      { id: 'C2', tier: '档位 B', status: '未检测到正向差异', text: '未检测到正向差异（档位 B）：区间仍包含有经济意义的正效应（上沿 ≥ 年化 1pp）（示例）', text_note: null },
      { id: 'C3', tier: '档位 C', status: '无法进行可靠确认性推断', text: null, text_note: '结论原文没过导出检查，这一版只给结论词' },
      { id: 'C4', tier: '档位 D', status: '检测到正向差异（暂不作最终结论）', text: '检测到正向差异（档位 D），但执行时点的核对没有完成，暂不作最终结论（示例）', text_note: null },
    ],
    trials: { registered: 1272, runs: 1270, confirmatory: 4 },
    correction_note: '确认性检验只有 C1–C4 四项（ENS + X1 对 ENS + X0），单侧检验，四档 Holm step-down 控制族错误率不超过 5%；其余组合是描述性结果，未校正多重比较，不作结论',
    fixed_note: '曲线最高的那条不代表更好，见结论',
    curves,
    curve_note: '每种风格取同一组固定设置的一次运行：A 块、窗口 L、无退出规则（X0）、每 4 周调仓、相位 0、第一档的主 N（档位不导出）；净值除以首日净值，以 1 为起点，每周取最后一个交易日',
    order_note: '风格按固定顺序排，不按收益排；没有名次',
    data_through: through,
  }
}
