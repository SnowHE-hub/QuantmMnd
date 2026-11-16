import type { HoldingsRatioDoc } from '../contract/types'
import { jsonShapeProblem } from '../contract/strictJson'
import { isAmount, subAmount, sumAmounts } from '../util/fixed'
import { sha256OfText } from '../util/sha256'

// 站长持仓的金额版 ha-1（C12，裁决补充 D3'；后端 mobile_gateway.md 6.5 节、10 节第 18b 条，mobile_holdings.md 第 9 节）。
//
// 白名单和比例版一样严：外层、data、每一行，多一个键、少一个键、写法不对，整份拒收，回落到只显示比例。
// 金额是字符串定点小数，在这里只做"写法对不对、三列恒等、总数等于各行之和"的核对，全部在整数"分"上算（util/fixed.ts），
// 不经过 Number 或 parseFloat。金额只进加密缓存（session.ts 的 'amounts'），不进任何日志、提醒文案、明文存储。

export const AMOUNTS_FORMAT = 'ha-1'
/** 能力标记：通过了签名的响应带 X-QM-Capabilities: holdings_amounts=ha-1，说明网关有金额版这条路由（不说明现在有没有金额） */
export const AMOUNTS_CAPABILITY = 'holdings_amounts=ha-1'

export interface AmountRow {
  ticker: string
  market_value: string | null
  cost: string | null
  unrealized_pnl: string | null
}

export interface AmountsData {
  format: 'ha-1'
  currency: 'CNY'
  scale: 2
  as_of: string
  ratio_page_sha256: string
  holdings: AmountRow[]
  total_market_value: string | null
  /**
   * 成本口径的代号。ha-1 里固定是 moving_weighted_avg_incl_fees（mobile_holdings.md 9.2 节：改口径要升版本号）。
   * 必须出现、必须是这个值，否则整份拒收（Judge C12 的 P3-1）。代号原文不显示。
   */
  cost_basis: typeof COST_BASIS_MWA
}

/** 成本口径：移动加权平均成本，含买入费用，不扣分红（mobile_holdings.md 9.2 节） */
export const COST_BASIS_MWA = 'moving_weighted_avg_incl_fees'
export type CostBasisKind = 'mwa_incl_fees' | 'unknown'
export const costBasisKind = (x: unknown): CostBasisKind => (x === COST_BASIS_MWA ? 'mwa_incl_fees' : 'unknown')

/** 定长补齐（mobile_holdings.md 9.3 节末条）：文件是 JSON 之后补 ASCII 空格，总长恰好 1024 + 192 × 行数 字节（missing、failed 按 0 行） */
export const PAD_BASE = 1024
export const PAD_ROW = 192

export interface AmountsDoc {
  status: 'ok' | 'missing' | 'failed'
  reason: string | null
  as_of: string | null
  generated_at: string | null
  source: string | null
  data: AmountsData | null
}

/** 手机上的缓存（加密落地，24 小时） */
export interface AmountsCache {
  v: 1
  fetched_at: string
  raw: string
}

/** 响应头里的能力标记有没有金额版 ha-1 */
export function hasAmountsCapability(header: string | undefined): boolean {
  if (typeof header !== 'string') return false
  return header
    .split(/[,;\s]+/)
    .map((x) => x.trim())
    .includes(AMOUNTS_CAPABILITY)
}

const FILE_KEYS = ['as_of', 'data', 'generated_at', 'reason', 'schema_version', 'source', 'status']
const GATEWAY_KEYS = ['data', 'reason', 'status']
const DATA_KEYS = ['as_of', 'cost_basis', 'currency', 'format', 'holdings', 'ratio_page_sha256', 'scale', 'total_market_value']
const ROW_KEYS = ['cost', 'market_value', 'ticker', 'unrealized_pnl']
const TICKER_RE = /^[0-9]{6}\.(SH|SZ|BJ)$/
const DATE_RE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/
const SHA_RE = /^[0-9a-f]{64}$/
const MAX_ROWS = 500

const isObj = (x: unknown): x is Record<string, unknown> => typeof x === 'object' && x !== null && !Array.isArray(x)
const sameKeys = (o: Record<string, unknown>, want: string[]) => {
  const k = Object.keys(o).sort()
  return k.length === want.length && k.every((x, i) => x === want[i])
}
const strOrNull = (x: unknown) => x === null || typeof x === 'string'
const nonNeg = (x: unknown) => x === null || (isAmount(x) && !x.startsWith('-'))
const signed = (x: unknown) => x === null || isAmount(x)

/** 金额版 data 的核对。返回 null 表示通过，否则是原因（原因里不带任何金额） */
export function checkAmountsData(d: unknown): string | null {
  // 八个键一个不能多、一个不能少（cost_basis 也必须出现）
  if (!isObj(d) || !sameKeys(d, DATA_KEYS)) return '金额版的字段不是规定的那几个'
  // 成本口径在 ha-1 里是固定的：改口径要升版本号（mobile_holdings.md 9.2 节）。所以 ha-1 带着别的代号、空、不是字符串，
  // 都说明电脑那边和这一版手机对不上，整份拒收，不拿一个口径不明的成本给人看。原因里不带代号原文
  if (d.cost_basis !== COST_BASIS_MWA) return '金额版的成本口径不是这一版手机认识的那一种'
  if (d.format !== AMOUNTS_FORMAT) return '金额版的版本不是 ha-1，这一版手机不认'
  if (d.currency !== 'CNY' || d.scale !== 2) return '金额版的币种或精度不对'
  if (typeof d.as_of !== 'string' || !DATE_RE.test(d.as_of)) return '金额版的日期写法不对'
  if (typeof d.ratio_page_sha256 !== 'string' || !SHA_RE.test(d.ratio_page_sha256)) return '金额版对应比例版的哈希写法不对'
  if (!Array.isArray(d.holdings) || d.holdings.length > MAX_ROWS) return '金额版的行不对'
  const mvs: string[] = []
  for (const r of d.holdings as unknown[]) {
    if (!isObj(r) || !sameKeys(r, ROW_KEYS)) return '金额版的行，字段不是规定的那几个'
    if (typeof r.ticker !== 'string' || !TICKER_RE.test(r.ticker)) return '金额版的行，代码写法不对'
    if (!nonNeg(r.market_value) || !nonNeg(r.cost) || !signed(r.unrealized_pnl)) return '金额版里有一个金额的写法不对'
    // 市值不为负（nonNeg 已经查过）；不到 0.005 元的写 "0.00"（后端 0b5ef6a 起），所以 0.00 是合法的市值
    const mv = r.market_value as string | null
    const cost = r.cost as string | null
    // 三列恒等：浮动盈亏 = 市值 − 成本（在整数"分"上算）；任一为空时为空
    const want = mv !== null && cost !== null ? subAmount(mv, cost) : null
    if (r.unrealized_pnl !== want) return '金额版里有一行的浮动盈亏不等于市值减成本'
    if (mv !== null) mvs.push(mv)
  }
  // 总市值 = 各行非空市值之和；没有持仓是 0.00；有持仓而全部没有市值时为空
  if (!nonNeg(d.total_market_value)) return '金额版的总市值写法不对'
  const want = mvs.length > 0 || d.holdings.length === 0 ? sumAmounts(mvs) : null
  if (d.total_market_value !== want) return '金额版的总市值不等于各行市值之和'
  return null
}

/** JSON 文本里，字符串之外有没有空白（空格、制表符、换行、回车）。后端写的是紧凑写法，一个也没有 */
function hasStrayWhitespace(json: string): boolean {
  let inString = false
  for (let i = 0; i < json.length; i++) {
    const c = json[i]
    if (inString) {
      if (c === '\\') i++
      else if (c === '"') inString = false
    } else if (c === '"') inString = true
    else if (c === ' ' || c === '\t' || c === '\n' || c === '\r') return true
  }
  return false
}

/**
 * 定长补齐的核对：补齐只能是 JSON 之后的 ASCII 空格，UTF-8 字节数恰好 1024 + 192 × 行数。返回 null 表示对。
 * 空白只许出现在 JSON 之后（Judge C12 的 P3-2）：JSON 前面、JSON 中间（字符串之外）有空白，总长凑得再准也拒收。
 */
export function paddingProblem(raw: string, rows: number): string | null {
  const body = raw.replace(/ +$/, '')
  if (!body.endsWith('}')) return '末尾补齐的不全是空格'
  // 字符串之外一个空白都没有，也就包括了"JSON 前面没有空格"（外层已经解析成对象，所以这时开头一定是 {）
  if (hasStrayWhitespace(body)) return '的空白不全在 JSON 之后（补齐只能补在末尾）'
  if (new TextEncoder().encode(raw).length !== PAD_BASE + PAD_ROW * rows) return '的长度不是规定的定长'
  return null
}

/** 解析并核对。返回文件，或者拒收的原因（拒收的不落地、不显示，比例版照常） */
export function parseAmounts(raw: string): { ok: true; doc: AmountsDoc } | { ok: false; reason: string } {
  const shape = jsonShapeProblem(raw)
  if (shape) return { ok: false, reason: `持仓金额版${shape}，整份没有保存` }
  let x: unknown
  try {
    x = JSON.parse(raw)
  } catch {
    return { ok: false, reason: '持仓金额版的内容不是合法的 JSON，没有保存' }
  }
  if (!isObj(x)) return { ok: false, reason: '持仓金额版的外层不是对象，没有保存' }
  const gatewayShape = sameKeys(x, GATEWAY_KEYS)
  if (!gatewayShape && !sameKeys(x, FILE_KEYS)) return { ok: false, reason: '持仓金额版的外层字段不是规定的那几个，整份没有保存' }
  if (!gatewayShape && x.schema_version !== 1) return { ok: false, reason: '持仓金额版的版本号不对，没有保存' }
  // 任务写的文件是定长的（网关原样发出，X-QM-Sha256 也算在补齐后的字节上）；网关自己回答的 missing（只有三个键）不补齐
  if (!gatewayShape) {
    const rows = x.status === 'ok' && isObj(x.data) && Array.isArray(x.data.holdings) ? x.data.holdings.length : 0
    const pad = paddingProblem(raw, rows)
    if (pad) return { ok: false, reason: `持仓金额版${pad}，整份没有保存` }
  }
  if (x.status !== 'ok' && x.status !== 'missing' && x.status !== 'failed') return { ok: false, reason: '持仓金额版没有合规的状态字段，没有保存' }
  if (!strOrNull(x.reason)) return { ok: false, reason: '持仓金额版的原因字段不对，没有保存' }
  if (!gatewayShape && (!strOrNull(x.as_of) || !strOrNull(x.generated_at) || !strOrNull(x.source))) return { ok: false, reason: '持仓金额版的外层字段写法不对，没有保存' }
  const doc: AmountsDoc = {
    status: x.status,
    reason: typeof x.reason === 'string' ? x.reason : null,
    as_of: typeof x.as_of === 'string' ? x.as_of : null,
    generated_at: typeof x.generated_at === 'string' ? x.generated_at : null,
    source: typeof x.source === 'string' ? x.source : null,
    data: null,
  }
  if (x.status !== 'ok') {
    if (x.data !== null) return { ok: false, reason: '持仓金额版不是 ok 却带着内容，没有保存' }
    return { ok: true, doc }
  }
  if (gatewayShape) return { ok: false, reason: '持仓金额版说没问题，却缺了外层字段，没有保存' }
  const err = checkAmountsData(x.data)
  if (err) return { ok: false, reason: `${err}，整份没有保存` }
  doc.data = x.data as AmountsData
  return { ok: true, doc }
}

export interface PairedAmounts {
  /** 和比例版的行一一对应 */
  rows: AmountRow[]
  total: string | null
  as_of: string
  /** 成本口径。通过了核对的金额版只会是 mwa_incl_fees；unknown 只留给页面兜底 */
  costBasis: CostBasisKind
}

/**
 * 和比例版配对（mobile_holdings.md 9.4 节）：比例版 data.page_raw 的 UTF-8 sha256 等于 ratio_page_sha256、
 * 日期相同、代码逐行相同，才把金额并进来；对不上就不显示金额，写明原因。
 */
export function pairAmounts(ratio: HoldingsRatioDoc | null, amounts: AmountsDoc | null): { ok: true; paired: PairedAmounts } | { ok: false; reason: string } {
  if (amounts === null) return { ok: false, reason: '还没有取到金额' }
  if (amounts.status !== 'ok' || amounts.data === null) return { ok: false, reason: amounts.reason ?? '电脑那边没有金额版' }
  if (ratio === null || ratio.data === null) return { ok: false, reason: '没有比例版，金额没有可以并进去的行' }
  const a = amounts.data
  const page = ratio.data.page
  if (sha256OfText(ratio.data.page_raw) !== a.ratio_page_sha256) return { ok: false, reason: '金额版和手上的比例版不是同一版（哈希对不上），这次不显示金额；下次同步再取' }
  if (a.as_of !== page.as_of) return { ok: false, reason: '金额版和比例版的日期不一致，这次不显示金额' }
  if (a.holdings.length !== page.holdings.length || a.holdings.some((r, i) => r.ticker !== page.holdings[i].ticker)) {
    return { ok: false, reason: '金额版和比例版的行对不上，这次不显示金额' }
  }
  return { ok: true, paired: { rows: a.holdings, total: a.total_market_value, as_of: a.as_of, costBasis: costBasisKind(a.cost_basis) } }
}
