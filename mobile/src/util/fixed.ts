// 金额的定点小数（C12，裁决补充 D3'；mobile_holdings.md 9.3 节）。
// 金额一律是字符串："12345.67"、"-0.50"、"0.00"，恰好两位小数。这里把它换成整数"分"（BigInt）来算，
// 加减、比较、百分比都在整数上做，从不经过 Number 或 parseFloat（浮点会把 0.1 + 0.2 算成 0.30000000000000004）。

/** 后端的写法：可选负号，整数部分 0 或不以 0 开头的 1 到 13 位，恰好两位小数；不收 -0.00 */
export const AMOUNT_RE = /^-?(0|[1-9][0-9]{0,12})\.[0-9]{2}$/

export function isAmount(s: unknown): s is string {
  return typeof s === 'string' && AMOUNT_RE.test(s) && s !== '-0.00'
}

/** 金额字符串 → 分（BigInt）。写法不对返回 null */
export function toCents(s: string): bigint | null {
  if (!isAmount(s)) return null
  const neg = s.startsWith('-')
  const [i, f] = (neg ? s.slice(1) : s).split('.')
  const v = BigInt(i) * BigInt(100) + BigInt(f)
  return neg ? -v : v
}

/** 分 → 金额字符串（后端的写法：0 写 0.00，不写 -0.00） */
export function fromCents(c: bigint): string {
  const neg = c < BigInt(0)
  const a = neg ? -c : c
  const i = a / BigInt(100)
  const f = a % BigInt(100)
  const s = `${i.toString()}.${f.toString().padStart(2, '0')}`
  return neg && a !== BigInt(0) ? `-${s}` : s
}

/** a − b（都是金额字符串）。任一写法不对返回 null */
export function subAmount(a: string, b: string): string | null {
  const x = toCents(a)
  const y = toCents(b)
  return x === null || y === null ? null : fromCents(x - y)
}

/** 各项相加。任一写法不对返回 null */
export function sumAmounts(xs: string[]): string | null {
  let t = BigInt(0)
  for (const s of xs) {
    const c = toCents(s)
    if (c === null) return null
    t += c
  }
  return fromCents(t)
}

/**
 * 百分比，保留两位小数，按"四舍五入（远离零）"，在整数上算：num / den × 100。
 * 例：pctOf("11111.11", "77777.77") = "14.29"。分母为 0 或写法不对返回 null。
 */
export function pctOf(num: string, den: string): string | null {
  const n = toCents(num)
  const d = toCents(den)
  if (n === null || d === null || d === BigInt(0)) return null
  // 百分比 × 100（两位小数）= n × 10000 / d，四舍五入到整数
  const scaled = n * BigInt(10000)
  const neg = (scaled < BigInt(0)) !== (d < BigInt(0))
  const an = scaled < BigInt(0) ? -scaled : scaled
  const ad = d < BigInt(0) ? -d : d
  let q = an / ad
  if ((an % ad) * BigInt(2) >= ad) q += BigInt(1)
  return fromCents(neg ? -q : q)
}

/** 符号：正 1、零 0、负 -1 */
export function signOf(s: string): -1 | 0 | 1 {
  const c = toCents(s)
  if (c === null || c === BigInt(0)) return 0
  return c > BigInt(0) ? 1 : -1
}

/**
 * 显示用：加千分位；带符号时正数写 +、负数写 −（全角减号，读屏读"负"）。只改写法，不改数值。
 * 例：display("-11111.11", true) = "−11,111.11"；display("101234.55") = "101,234.55"
 */
export function display(s: string, signed = false): string {
  const neg = s.startsWith('-')
  const [i, f] = (neg ? s.slice(1) : s).split('.')
  const grouped = i.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  const sign = neg ? '−' : signed && s !== '0.00' ? '+' : ''
  return `${sign}${grouped}.${f}`
}

const WAN = BigInt(1000000)

/**
 * 大数的短写法（设计第二轮，规格 4.5）：绝对值不小于 1,000,000 时写成"123.46万"，否则返回 null（照常写全）。
 * 在整数"分"上算（除以一万，四舍五入到两位小数），不做浮点除法。
 */
export function compactWan(s: string, signed = false): string | null {
  const c = toCents(s)
  if (c === null) return null
  const a = c < BigInt(0) ? -c : c
  if (a < WAN * BigInt(100)) return null
  // 万 × 100 = 分 ÷ 10000，四舍五入
  let q = a / BigInt(10000)
  if ((a % BigInt(10000)) * BigInt(2) >= BigInt(10000)) q += BigInt(1)
  const body = display(fromCents(q))
  const sign = c < BigInt(0) ? '−' : signed ? '+' : ''
  return `${sign}${body}万`
}
