// 金额样式的检查，照后端账本隐私闸写（integration 3fce5a1 的 quantmind/v2/decision_ledger/privacy.py，对照表 docs/v2/privacy_gate.md；
// 包括 B8、B9、B10、号段热修复，事后改动 26、27、27.5）。只同步"总检查"这一层：客户端没有用户可以自由输入文字的地方
// （v1 的记录弹层没有文字框），用户文字那一层（assert_user_text）不用。
//
// 对应关系（后端 → 这里）：
//   normalize（user=False） → normalizeBase；normalizeForCheck 另把 \p{Nd} 换成 ASCII 0-9（客户端多做的一步，只给 AMOUNT_RE、EXTRA_RE 用）
//   AMOUNT_RE、EXTRA_RE     → AMOUNT_RE、EXTRA_RE、EXTRA_CS（后端用 (?-i:MM)、(?-i:Rs) 的两段，这里另放一个区分大小写的正则）
//   big_numbers 和它用到的 _unit_exempt、_money_in_sentence、_money_label_before、eng_money → bigNumbers、unitExempt、moneyInSentence、
//                              moneyLabelBefore、engMoney
//   amount_hit、is_identifier、find_violation → amountHit、isIdentifier、findViolation
//   FORBIDDEN_KEYS、ENG_MONEY、ID_POSITIONS → 同名常量
// Python 的字符串下标按码位算，JS 按 UTF-16 算：只有"资金词要落在数字前面 20 个字以内"和"百分号要在 3 个字以内"
// 这两处数字数，这里都按码位数（Array.from），和后端一样。
// 后端是"写之前挡"，这里是"收之前挡"：任何一处命中，整份拒收，不落地、不显示。
// 两边逐条一致由 tests/privacy_gate.test.ts 核对（样例和后端的判定由 scripts/e2e/make_privacy_vector.py 用后端代码生成）。

const NUM = String.raw`[-+−]?\d[\d,，]*(?:\.\d+)?\s*`
const CN = '零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟萬億'
const CUR = String.raw`(?<![A-Za-z])(?:RMB|CNY|USD|HKD)(?![A-Za-z])`
const SEP = `,，${String.fromCharCode(0x20, 0xa0, 0x3000)}`

export const AMOUNT_RE = new RegExp(
  [
    String.raw`(?<![a-zA-Z])aum(?![a-zA-Z])[_\s:=：-]*[0-9a-zA-Z.]*`,
    String.raw`(?<![0-9a-zA-Z.])1e[5-9](?![0-9a-zA-Z])(?:\s*档)?`,
    String.raw`(?:[$¥￥＄]|${CUR})\s*\d[\d,，]*(?:\.\d+)?`,
    String.raw`(?<![A-Za-z0-9_.])\d{1,3}(?:[${SEP}]\d{3})+(?!\d)`,
    String.raw`(?<![A-Za-z0-9_.])\d[\d,，]*(?:\.\d+)?\s*(?:kw|mil|shares?|[wkm])(?![A-Za-z0-9_])`,
    String.raw`[${CN}]+\s*(?:kw|[wk])(?![A-Za-z0-9_])`,
    String.raw`${NUM}(?:万股|亿股|千股|万手|万元|亿元|千元|百万|千万|个亿|万|亿|萬股|億股|萬元|億元|萬|億|美元|港元|人民币|${CUR}|元|块|圆)`,
    String.raw`${NUM}股(?![东票份价本权息])`,
    String.raw`${NUM}手(?![续册])`,
    String.raw`[${CN}半]+[来多余几]?\s*个?\s*(?:万股|亿股|千股|百股|万手|万元|亿元|千元|百元|美元|港元|元|块|圆|万|亿)`,
    String.raw`${NUM}[千百](?:万|元|块|股|手)?(?!分)`,
    String.raw`[${CN}]+[来多余几]?\s*股(?![东票份价本权息])`,
    String.raw`[${CN}]+[来多余几]?\s*手(?![续册])`,
  ].join('|'),
  'i',
)

// ---- 事后改动 21、22：加固
const SYM = '€£₹₩₽₺₫₦₱₴₪₡₲₵₸₭₮₼₾฿¢'
const CODES = 'EUR|JPY|GBP|AUD|CAD|CHF|SGD|NZD|KRW|INR|TWD|MOP|THB|RUB|SEK|NOK|DKK|MYR|IDR|PHP|VND|BRL|MXN|ZAR|TRY|AED|SAR'
const CNCUR = '港币|港幣|港元|日元|日圓|欧元|歐元|英镑|英鎊|美金|美圆|澳元|澳币|澳幣|新元|新加坡元|韩元|韓元|卢比|盧比|台币|台幣|新台币|新台幣|卢布|盧布'
const ANUM = String.raw`\d[\d,]*(?:\.\d+)?`
const WORDCUR = String.raw`円|yen|dollars?|bucks|euros?|lakhs?|crores?|millions|billions|rupees?|grand`

export const EXTRA_RE = new RegExp(
  [
    String.raw`[${SYM}]\s*\d[\d,.]*|\d[\d,.]*\s*[${SYM}$¥￥＄]`,
    String.raw`(?<![A-Za-z0-9])(?:${CODES})\s*\d[\d,.]*(?![A-Za-z0-9])`,
    String.raw`(?<![A-Za-z0-9.])\d[\d,.]*\s*(?:${CODES})(?![A-Za-z0-9])`,
    String.raw`(?:${ANUM}|[${CN}]+)\s*(?:${CNCUR})`,
    String.raw`(?:${CNCUR})\s*\d[\d,.]*`,
    String.raw`${ANUM}\s*[萬億]`,
    String.raw`[${CN}半]+\s*[萬億]`,
    String.raw`${ANUM}\s*(?:thousand|million|billion|trillion|mn|bn|${WORDCUR})(?![A-Za-z])`,
    String.raw`\d+(?:\.\d+)?\s*[x×*]\s*10\s*(?:\^|\*\*)\s*(?:[4-9]|1\d)(?!\d)`,
    String.raw`(?<![A-Za-z0-9_.])\d+(?:\.\d+)?[eE]\+?(?:[4-9]|1\d)(?![A-Za-z0-9_.])`,
    String.raw`(?<![\d.])\d{1,3}(?:\.\d{3}){2,}(?![\d.])`,
    String.raw`(?<![A-Za-z0-9_.'])\d{1,3}(?:['_]\d{3})+(?![\d_'])`,
  ].join('|'),
  'i',
)
/** 后端 EXTRA_RE 里区分大小写的两段：数字后面跟 MM；Rs 或 Rs. 后面跟数字 */
export const EXTRA_CS = new RegExp([String.raw`${ANUM}\s*MM(?![A-Za-z])`, String.raw`(?<![A-Za-z])Rs\.?\s*\d[\d,.]*`].join('|'))

// ---- 裸大数字（第 15 条）。照后端用 \p{Nd}（Python 的 \d 认所有十进制数字），号段、年份、后缀首位是 ASCII 字面量
const BIG5 = /(?<![A-Za-z0-9_./])\p{Nd}{5,}(?:\.\p{Nd}+)?(?![A-Za-z0-9_])/gu
const CODE6 = /^(?:00[0-3]|30[012]|60[0135]|68[89]|43\p{Nd}|8[378]\p{Nd}|92\p{Nd}|399|159|51[0-8]|56[0-3]|58[89]|200|900|93\p{Nd})\p{Nd}{3}$/u
const EXCHANGE = /\.(SH|SZ|BJ|CSI)(?![A-Za-z0-9])/y
const EXCHANGE_FIRST: Record<string, string[]> = { SH: ['5', '6', '90'], SZ: ['0', '1', '2', '3'], BJ: ['4', '8', '92'], CSI: ['93'] }
const LABEL_GAP = /[\s:=]*$/
const DATE8 = /^(?:19|20)\p{Nd}{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\p{Nd}|3[01])$/u
const UNIT_AFTER = /\s*(?:个交易日|交易日|基点|个月|小时|分钟|点|条|只|家|个|次|笔|项|篇|名|位|行|页|字|人|户|天|日|期|周|月|年|秒|倍|(?:bps|bp|pts|pt)(?![A-Za-z]))/iy
const UNIT_COMPOUND = ['条记录', '条公告', '条新闻', '只股票', '家公司', '笔成交', '笔交易', '次交易']
const MONEY_NEXT = new RegExp(String.raw`\s*(?:[元块圆円万亿萬億股手份张$¥￥＄${SYM}]|${CNCUR}|(?:${CODES})(?![A-Za-z]))`, 'iy')
const MONEY_WORDS_CN = '市值|本金|资金|余额|净值|名义|账户|户头|持仓|仓位|成本|规模|总资产|净资产|金额|现金|保证金|市价|估值|盈亏|浮盈|浮亏|盈利|亏损|年薪|月薪|工资|存款|贷款|负债|融资|投入|本钱'
const MONEY_BEFORE = new RegExp(MONEY_WORDS_CN)
const MONEY_LABELS = MONEY_WORDS_CN.split('|')
const SENT_END = '。;!?\n'
const MARKET = /资金面|资金流|北向资金|南向资金|主力资金|融资融券|两融余额/g
export const ENG_MONEY: ReadonlySet<string> = new Set([
  'nav', 'cash', 'pnl', 'cost', 'costs', 'balance', 'equity', 'capital', 'value', 'amount', 'principal', 'aum', 'asset', 'assets', 'fund', 'funds',
  'money', 'notional', 'salary', 'deposit', 'loan', 'debt', 'margin', 'profit', 'loss', 'gain', 'worth', 'networth', 'budget', 'position', 'holding',
  'holdings', 'mv', 'bal', 'mktval', 'marketvalue', 'exposure',
])
const ASCII_WORD_ALL = /[A-Za-z0-9_]+/g
const ASCII_WORD_CHAR = /^[A-Za-z0-9_]$/
const WORD_PARTS = /[A-Z]+(?![a-z])|[A-Z]?[a-z]+/g
const TIME_UNITS = new Set(['天', '日', '个交易日', '交易日', '周', '个月', '月', '年', '小时', '分钟', '秒', '期'])
const TIME_SUFFIX = ['以后', '以前', '以内', '之后', '之前', '之内', '后', '前', '内', '里']
export const MONEY_SPAN = 20
const CLAUSE_CUT = ',、:'
const INDEX_NAME = /指数|成指|综指|沪指|深指|创业板指|恒指|纳指|道指|标普|日经|沪深300|中证|上证50|上证180|深证100|科创50|北证50/
const PUNCT = /^\p{P}$/u
const SPACE = /^\s$/

/** 一个 ASCII 词含英文资金词：整个词小写在表里，或按下划线、数字、大小写切开后有一段在表里（后端 eng_money） */
export function engMoney(word: string): boolean {
  if (ENG_MONEY.has(word.toLowerCase())) return true
  return (word.match(WORD_PARTS) ?? []).some((x) => ENG_MONEY.has(x.toLowerCase()))
}

/** Python 的 str.rfind(c, 0, end)：在 t[0:end) 里找最后一次出现，没有返回 -1 */
function rfind(t: string, c: string, end: number): number {
  return end <= 0 ? -1 : t.lastIndexOf(c, end - 1)
}
function lastCut(t: string, chars: string, end: number): number {
  let m = -1
  for (const c of chars) m = Math.max(m, rfind(t, c, end))
  return m
}

/** 数字前面有资金词（同一句里、数字前面 MONEY_SPAN 个字以内；clauseOnly 时只看同一分句）。后端 _money_in_sentence */
export function moneyInSentence(t: string, start: number, clauseOnly = false): boolean {
  let cut = lastCut(t, SENT_END, start) + 1
  if (clauseOnly) cut = Math.max(cut, lastCut(t, CLAUSE_CUT, start) + 1)
  const sent = Array.from(t.slice(cut, start).replace(MARKET, (x) => ' '.repeat(Array.from(x).length)))
  let w0 = Math.max(0, sent.length - MONEY_SPAN)
  while (w0 > 0 && w0 < sent.length && ASCII_WORD_CHAR.test(sent[w0 - 1]) && ASCII_WORD_CHAR.test(sent[w0])) w0++
  const window = sent.slice(w0).join('')
  return MONEY_BEFORE.test(window) || (window.match(ASCII_WORD_ALL) ?? []).some(engMoney)
}

/** 数字后面的计数或单位词，三条都满足才不算金额（后端 _unit_exempt） */
export function unitExempt(t: string, start: number, end: number): boolean {
  UNIT_AFTER.lastIndex = end
  const m = UNIT_AFTER.exec(t)
  if (!m) return false
  const mEnd = end + m[0].length
  let after = mEnd
  const unit = m[0].trimStart()
  if (TIME_UNITS.has(unit)) {
    const suf = TIME_SUFFIX.find((x) => t.startsWith(x, after))
    after += suf ? suf.length : 0
  }
  const nxt = after < t.length ? t[after] : ''
  const compound = UNIT_COMPOUND.some((x) => t.startsWith(x, mEnd - unit.length))
  if (!compound) {
    const boundary = nxt === '' || SPACE.test(nxt) || PUNCT.test(nxt) || after > mEnd
    MONEY_NEXT.lastIndex = after
    if (!boundary || MONEY_NEXT.test(t)) return false
  }
  const clause = t.slice(lastCut(t, SENT_END + CLAUSE_CUT, start) + 1, start)
  const indexPoints = unit === '点' && INDEX_NAME.test(clause)
  return !moneyInSentence(t, start, compound || indexPoints)
}

/** 数字前面只隔空白、冒号、等号就是资金词：这时号段形状的 6 位数不当代码（后端 _money_label_before） */
export function moneyLabelBefore(t: string, s: number): boolean {
  let head = t.slice(0, s)
  head = head.slice(0, head.search(LABEL_GAP))
  if (MONEY_LABELS.some((w) => head.endsWith(w))) return true
  const w = /[A-Za-z0-9_]+$/.exec(head)
  return w !== null && engMoney(w[0])
}

/** 裸大数字的位置（后端 big_numbers）。t 是 normalizeBase 之后的文字 */
export function bigNumbers(t: string): [number, number][] {
  const out: [number, number][] = []
  for (const m of t.matchAll(BIG5)) {
    const s = m.index!
    const e = s + m[0].length
    const d = m[0].split('.')[0]
    const n = Array.from(d).length
    if (n === 6 && m[0] === d) {
      EXCHANGE.lastIndex = e
      const x = EXCHANGE.exec(t)
      if (x && EXCHANGE_FIRST[x[1]].some((f) => d.startsWith(f))) continue
    }
    if (n === 6 && CODE6.test(d) && moneyLabelBefore(t, s)) {
      out.push([s, e])
      continue
    }
    if (d[0] === '0' || DATE8.test(d) || (n === 14 && DATE8.test(Array.from(d).slice(0, 8).join(''))) || (n === 6 && CODE6.test(d))) continue
    if (/^\s*[%％]/.test(Array.from(t.slice(e)).slice(0, 3).join('')) || unitExempt(t, s, e)) continue
    if (s >= 2 && (t[s - 1] === '-' || t[s - 1] === ':') && /^[A-Za-z0-9]$/.test(t[s - 2])) {
      const w = /[A-Za-z0-9_]+$/.exec(t.slice(0, s - 1))
      if (w && !engMoney(w[0])) continue
    }
    out.push([s, e])
  }
  return out
}

export const FORBIDDEN_KEYS: ReadonlySet<string> = new Set([
  'shares', 'est_shares', 'suggested_shares', 'suggested_shares_note', 'sellable_today', 'sellable_next_session',
  'est_value', 'market_value', 'equity', 'cash', 'aum', 'capital', 'budget', 'budget_left_before', 'budget_left',
  'gross', 'fees', 'cost', 'cost_basis', 'avg_cost', 'diluted_cost', 'unrealized_pnl', 'realized_pnl', 'net_cash',
  'cash_needed', 'estimated_sell', 'position', 'holdings_mv', 'cap_amount', 'cash_after', 'fee_total', 'commission',
  'slippage', 'stamp', 'transfer', 'amount',
])

// ---- 归一化（对照表第 2 节，页面那一层）
const ENCLOSED = /[\u2460-\u24ff\u2776-\u2793\u3251-\u325f\u32b1-\u32bf\u{1F100}-\u{1F10C}]/gu
const KEYCAP = /[0-9#*]\uFE0F?\u20E3|[0-9]\u20DD/g
const INVISIBLE = /[\p{Cf}\p{Mn}\p{Me}\u115F\u1160\u3164\uFFA0\u2800]/gu

/**
 * 后端的 normalize（页面那一层）：圈号、括号、带点的数字（列表编号）各换成一个空格，键帽和"数字 + U+20DD"整个换成一个空格，
 * NFKC，再去掉 Cf、Mn、Me 和填充字符（U+115F、U+1160、U+3164、U+FFA0、U+2800）。先 NFKC 再去 Mn，é 不会被拆。
 */
export function normalizeBase(s: string): string {
  return s.replace(ENCLOSED, ' ').replace(KEYCAP, ' ').normalize('NFKC').replace(INVISIBLE, '')
}

/**
 * 检查用的文字：normalizeBase 之后，再把所有 Unicode 十进制数字（\p{Nd}：阿拉伯-印度、波斯、天城文等）换成 ASCII 0-9。
 * 后者是客户端多做的一步：JS 正则的 \d 只认 ASCII，后端 Python 的 \d 本来就认这些数字。只用于检查，显示和落地的仍是原文。
 */
export function normalizeForCheck(s: string): string {
  return asciiDigits(normalizeBase(s))
}

const ND = /\p{Nd}/u
const ND_ALL = /\p{Nd}/gu

/** 所有 Unicode 十进制数字换成 ASCII 0-9。每一种十进制数字都是从 0 到 9 连续排的 10 个码位，往前数到这一串的开头，取余 10 就是它的值 */
export function asciiDigits(s: string): string {
  return s.replace(ND_ALL, (c) => {
    const cp = c.codePointAt(0)!
    if (cp >= 0x30 && cp <= 0x39) return c
    let start = cp
    while (start > 0 && ND.test(String.fromCodePoint(start - 1))) start--
    return String((cp - start) % 10)
  })
}

/** 总检查（后端 amount_hit）：原有规则加上加固的规则，都在归一化之后的文字上查 */
export function amountHit(text: string): boolean {
  const base = normalizeBase(text)
  const n = asciiDigits(base)
  return AMOUNT_RE.test(n) || EXTRA_RE.test(n) || EXTRA_CS.test(n) || bigNumbers(base).length > 0
}

// ---- 标识符按位置和形状豁免（事后改动 23.1）
const SHAPES: Record<string, RegExp> = {
  h64: /^(?=.*[a-f])[0-9a-f]{64}$/,
  ver: /^[0-9a-f]{7,12}$/,
  ref: /^[0-9a-f]{16}$/,
  h32: /^[0-9a-f]{32}$/,
  h10: /^[0-9a-f]{10}$/,
}
export const ID_POSITIONS: Readonly<Record<string, string>> = {
  hash: 'h64', prev_hash: 'h64', digest: 'h64', old_sha256: 'h64', new_sha256: 'h64', 'source.sha256': 'h64',
  'items[*].rationale_sha256': 'h64', code_version: 'ver', ref: 'ref', 'view_ref.ref': 'ref', 'batch.id': 'h32', batch_id: 'h32',
  'data.view_ref.ref': 'ref', 'data.cards[*].view_ref.ref': 'ref', 'data.on_lists[*].view_ref.ref': 'ref', 'data.freeze_hash': 'h64',
  'data.head': 'h64', 'data.days[*].items[*].hash': 'h10',
}

function position(path: string): string {
  return path.replace(/\[\d+\]/g, '[*]').replace(/^\$(?:\[\*\])?\.?/, '')
}

/** 这个位置上、形状对的值是标识符，不做金额检查（后端 is_identifier）。位置从传进来的那个对象的根算起 */
export function isIdentifier(path: string, value: unknown): boolean {
  const shape = ID_POSITIONS[position(path)]
  return shape !== undefined && typeof value === 'string' && SHAPES[shape].test(value)
}

/** 第一处违规的路径；没有违规返回 null。只给路径，不回显内容 */
export function findViolation(x: unknown, path = '$'): string | null {
  if (Array.isArray(x)) {
    for (let i = 0; i < x.length; i++) {
      const hit = findViolation(x[i], `${path}[${i}]`)
      if (hit) return hit
    }
    return null
  }
  if (typeof x === 'object' && x !== null) {
    for (const [k, v] of Object.entries(x)) {
      // 键名在禁用表里：后端看原文的小写，这里另外看归一化之后的小写（全角写的键名也拦）
      if (FORBIDDEN_KEYS.has(k.toLowerCase()) || FORBIDDEN_KEYS.has(normalizeForCheck(k).toLowerCase())) return `${path}.${k}（禁用键名）`
      if (amountHit(k)) return `${path}.<键名>（金额样式）`
      if (isIdentifier(`${path}.${k}`, v)) continue
      const hit = findViolation(v, `${path}.${k}`)
      if (hit) return hit
    }
    return null
  }
  if (typeof x === 'string' && amountHit(x)) return `${path}（金额样式）`
  return null
}
