// 金额样式的检查，照后端账本隐私闸写（v2/app-backend-b7 5ed1f8a 的 quantmind/v2/decision_ledger/privacy.py，
// 对照表 docs/v2/privacy_gate.md）。只同步"总检查"这一层：客户端没有用户可以自由输入文字的地方（v1 的记录弹层没有文字框），
// 用户文字那一层（assert_user_text）不用。
//
// 对应关系（后端 → 这里）：
//   normalize        → normalizeBase（NFKC，再去掉 Unicode 类别 Cf、Mn 的字符）；normalizeForCheck 另把 \p{Nd} 换成 ASCII 0-9（客户端多做的一步）
//   AMOUNT_RE        → AMOUNT_RE（原有的 13 段，逐段照抄）
//   EXTRA_RE         → EXTRA_RE（事后改动 21 新加的：货币符号、27 个货币代码、中文货币词、萬億、英文量级、科学计数法、点号千分位）
//   big_numbers      → bigNumbers（裸大数字和它的全部例外）
//   amount_hit       → amountHit
//   FORBIDDEN_KEYS   → FORBIDDEN_KEYS（同一组键名）
//   find_violation   → findViolation
//   ratio.check_page → src/data/holdings.ts 的 checkHoldingsPage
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
    String.raw`${NUM}(?:万股|亿股|千股|万手|万元|亿元|千元|百万|千万|个亿|万|亿|美元|港元|人民币|${CUR}|元|块|圆)`,
    String.raw`${NUM}股(?![东票份价本权息])`,
    String.raw`${NUM}手(?![续册])`,
    String.raw`[${CN}半]+[来多余几]?\s*个?\s*(?:万股|亿股|千股|百股|万手|万元|亿元|千元|百元|美元|港元|元|块|圆|万|亿)`,
    String.raw`${NUM}[千百](?:万|元|块|股|手)?(?!分)`,
    String.raw`[${CN}]+[来多余几]?\s*股(?![东票份价本权息])`,
    String.raw`[${CN}]+[来多余几]?\s*手(?![续册])`,
  ].join('|'),
  'i',
)

// ---- 事后改动 21：加固（对照表第 3 节第 2、4、6、7、8、11、12 条）
const SYM = '€£₹₩₽₺₫₦₱₴₪₡₲₵₸₭₮₼₾฿¢'
const CODES = 'EUR|JPY|GBP|AUD|CAD|CHF|SGD|NZD|KRW|INR|TWD|MOP|THB|RUB|SEK|NOK|DKK|MYR|IDR|PHP|VND|BRL|MXN|ZAR|TRY|AED|SAR'
const CNCUR = '港币|港幣|港元|日元|日圓|欧元|歐元|英镑|英鎊|美金|美圆|澳元|澳币|澳幣|新元|新加坡元|韩元|韓元|卢比|盧比|台币|台幣|新台币|新台幣|卢布|盧布'
const ANUM = String.raw`\d[\d,]*(?:\.\d+)?`

export const EXTRA_RE = new RegExp(
  [
    String.raw`[${SYM}]\s*\d|\d\s*[${SYM}]`,
    String.raw`(?<![A-Za-z0-9])(?:${CODES})\s*\d[\d,.]*(?![A-Za-z0-9])`,
    String.raw`(?<![A-Za-z0-9.])\d[\d,.]*\s*(?:${CODES})(?![A-Za-z0-9])`,
    String.raw`(?:${ANUM}|[${CN}]+)\s*(?:${CNCUR})`,
    String.raw`(?:${CNCUR})\s*\d`,
    String.raw`${ANUM}\s*[萬億]`,
    String.raw`[${CN}]+\s*[萬億]`,
    String.raw`${ANUM}\s*(?:thousand|million|billion|trillion|mn|bn)(?![A-Za-z])`,
    String.raw`(?<![A-Za-z0-9_.])\d+(?:\.\d+)?[eE]\+?(?:[4-9]|1\d)(?![A-Za-z0-9_.])`,
    String.raw`(?<![\d.])\d{1,3}(?:\.\d{3}){2,}(?![\d.])`,
  ].join('|'),
  'i',
)

// 裸大数字（第 15 条）。这三个照后端的写法用 \p{Nd}（Python 的 \d 认所有十进制数字），例外里的号段、年份是 ASCII 字面量，
// 所以在"没有换数字"的文字上查：非 ASCII 数字拼成的代码、日期不享受例外，和后端一样
const BIG5 = /(?<![A-Za-z0-9_.:/])\p{Nd}{5,}(?:\.\p{Nd}+)?(?![A-Za-z0-9_])/gu
const CODE6 = /^(?:00[0-3]|30[01]|60[0135]|68[89]|43\p{Nd}|8[378]\p{Nd}|92\p{Nd})\p{Nd}{3}$/u
const DATE8 = /^(?:19|20)\p{Nd}{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\p{Nd}|3[01])$/u
const PCT_AFTER = /^\s*[%％]/
const ASCII_ALNUM = /^[A-Za-z0-9]$/

export const FORBIDDEN_KEYS: ReadonlySet<string> = new Set([
  'shares', 'est_shares', 'suggested_shares', 'suggested_shares_note', 'sellable_today', 'sellable_next_session',
  'est_value', 'market_value', 'equity', 'cash', 'aum', 'capital', 'budget', 'budget_left_before', 'budget_left',
  'gross', 'fees', 'cost', 'cost_basis', 'avg_cost', 'diluted_cost', 'unrealized_pnl', 'realized_pnl', 'net_cash',
  'cash_needed', 'estimated_sell', 'position', 'holdings_mv', 'cap_amount', 'cash_after', 'fee_total', 'commission',
  'slippage', 'stamp', 'transfer', 'amount',
])

const CF_MN = /[\p{Cf}\p{Mn}]/gu

/** 后端的 normalize：NFKC，再去掉格式字符（Cf）和组合记号（Mn）。先 NFKC 再去 Mn，分开写的 e + U+0301 先合成 é，不会被拆掉 */
export function normalizeBase(s: string): string {
  return s.normalize('NFKC').replace(CF_MN, '')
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

/**
 * 所有 Unicode 十进制数字换成 ASCII 0-9。Unicode 里每一种十进制数字都是从 0 到 9 连续排的 10 个码位（有几处几组首尾相接），
 * 所以往前数到这一串的开头，取余 10 就是它的值。
 */
export function asciiDigits(s: string): string {
  return s.replace(ND_ALL, (c) => {
    const cp = c.codePointAt(0)!
    if (cp >= 0x30 && cp <= 0x39) return c
    let start = cp
    while (start > 0 && ND.test(String.fromCodePoint(start - 1))) start--
    return String((cp - start) % 10)
  })
}

/** 裸大数字的位置（后端 big_numbers）。t 是 normalizeBase 之后的文字。代码、日期、时刻、编号、百分比、小数部分不算 */
export function bigNumbers(t: string): [number, number][] {
  const out: [number, number][] = []
  for (const m of t.matchAll(BIG5)) {
    const s = m.index!
    const e = s + m[0].length
    const d = m[0].split('.')[0]
    const n = [...d].length
    if (d[0] === '0' || DATE8.test(d) || (n === 14 && DATE8.test([...d].slice(0, 8).join(''))) || (n === 6 && CODE6.test(d))) continue
    if (PCT_AFTER.test([...t.slice(e)].slice(0, 3).join(''))) continue
    // 编号里的一段：2026-11-06、pillars-v4-12345
    if (s >= 2 && t[s - 1] === '-' && ASCII_ALNUM.test(t[s - 2])) continue
    out.push([s, e])
  }
  return out
}

/** 总检查（后端 amount_hit）：原有规则加上加固的规则，都在归一化之后的文字上查 */
export function amountHit(text: string): boolean {
  const base = normalizeBase(text)
  const n = asciiDigits(base)
  return AMOUNT_RE.test(n) || EXTRA_RE.test(n) || bigNumbers(base).length > 0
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
      const hit = findViolation(v, `${path}.${k}`)
      if (hit) return hit
    }
    return null
  }
  if (typeof x === 'string' && amountHit(x)) return `${path}（金额样式）`
  return null
}
