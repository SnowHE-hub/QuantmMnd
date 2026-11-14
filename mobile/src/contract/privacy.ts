// 金额样式的检查，照后端账本隐私闸写（v2/app-backend-b5 的 quantmind/v2/decision_ledger/privacy.py）。
//
// 对应关系（后端 → 这里）：
//   AMOUNT_RE        → AMOUNT_RE（同一个正则，逐段照抄；Python 的 re.IGNORECASE → JS 的 i 标志；rf 字符串里的变量原样展开）
//   FORBIDDEN_KEYS   → FORBIDDEN_KEYS（同一组键名）
//   find_violation   → findViolation（同样递归：键名在禁用表里、键名有金额样式、字符串值有金额样式，返回第一处的路径）
//   ratio.check_page → src/data/holdings.ts 的 checkHoldingsPage（键恰好是白名单、值的类型和范围、动作在诊断动作集合里、名称不超过 40 字、
//                      代码不重复，最后整页过 findViolation）
// 后端是"写之前挡"，这里是"收之前挡"：任何一处命中，整份拒收，不落地、不显示。

const NUM = String.raw`[-+−]?\d[\d,，]*(?:\.\d+)?\s*`
const CN = '零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟萬億'
const CUR = String.raw`(?<![A-Za-z])(?:RMB|CNY|USD|HKD)(?![A-Za-z])`

export const AMOUNT_RE = new RegExp(
  [
    String.raw`(?<![a-zA-Z])aum(?![a-zA-Z])[_\s:=：-]*[0-9a-zA-Z.]*`,
    String.raw`(?<![0-9a-zA-Z.])1e[5-9](?![0-9a-zA-Z])(?:\s*档)?`,
    String.raw`(?:[$¥￥＄]|${CUR})\s*\d[\d,，]*(?:\.\d+)?`,
    String.raw`(?<![A-Za-z0-9_.])\d{1,3}(?:[,，  　]\d{3})+(?!\d)`,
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

export const FORBIDDEN_KEYS: ReadonlySet<string> = new Set([
  'shares', 'est_shares', 'suggested_shares', 'suggested_shares_note', 'sellable_today', 'sellable_next_session',
  'est_value', 'market_value', 'equity', 'cash', 'aum', 'capital', 'budget', 'budget_left_before', 'budget_left',
  'gross', 'fees', 'cost', 'cost_basis', 'avg_cost', 'diluted_cost', 'unrealized_pnl', 'realized_pnl', 'net_cash',
  'cash_needed', 'estimated_sell', 'position', 'holdings_mv', 'cap_amount', 'cash_after', 'fee_total', 'commission',
  'slippage', 'stamp', 'transfer', 'amount',
])

/** 零宽字符：U+200B、U+200C、U+200D、U+2060、U+FEFF。夹在数字和单位中间（数字和"万"之间夹一个零宽空格）会让正则对不上 */
const ZERO_WIDTH = new RegExp(`[${String.fromCharCode(0x200b, 0x200c, 0x200d, 0x2060, 0xfeff)}]`, 'g')

/**
 * 检查之前的归一化（Judge C5 复核的 F-1）：先去掉零宽字符，再做 NFKC（全角数字、全角字母变成半角，"８５３４９２元"→"853492元"，"ＲＭＢ"→"RMB"）。
 * 这是客户端比后端多做的一步：后端的 privacy.py 不做归一化（Python 的 \d 本来就认全角数字，但不认全角字母，也不去零宽字符）。
 * 只用于检查；显示和落地的仍是原文。
 */
export function normalizeForCheck(s: string): string {
  return asciiDigits(s.replace(ZERO_WIDTH, '').normalize('NFKC'))
}

const ND = /\p{Nd}/u
const ND_ALL = /\p{Nd}/gu

/**
 * 所有 Unicode 十进制数字（\p{Nd}：阿拉伯-印度数字、波斯数字、天城文数字等）一律换成 ASCII 0-9。NFKC 不转这些，
 * 而 JS 正则的 \d 只认 ASCII，不换的话"٨٥٣٤٩٢元"能过金额检查。只用于检查。
 * Unicode 里每一种十进制数字都是从 0 到 9 连续排的 10 个码位（有几处几组首尾相接），所以往前数到这一串的开头，取余 10 就是它的值。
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

/** 第一处违规的路径；没有违规返回 null。只给路径，不回显内容。键名和文字都先归一化再查 */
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
      const nk = normalizeForCheck(k)
      if (FORBIDDEN_KEYS.has(nk.toLowerCase())) return `${path}.${k}（禁用键名）`
      if (AMOUNT_RE.test(nk)) return `${path}.<键名>（金额样式）`
      const hit = findViolation(v, `${path}.${k}`)
      if (hit) return hit
    }
    return null
  }
  if (typeof x === 'string' && AMOUNT_RE.test(normalizeForCheck(x))) return `${path}（金额样式）`
  return null
}
