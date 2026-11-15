// 示例数据里的股票代码（C10）：形状合法（6 位数字加交易所后缀），名称一律是"示例××"。
// 这些只是示例：页面顶上的示例条写明"示例数据，不是系统输出，也不是任何人的持仓"。
// 编号 n 按余数轮流落在沪市主板、深市主板、创业板，代码里带着编号，方便对照。
export function exCode(n: number): string {
  const two = String(n % 100).padStart(2, '0')
  if (n % 3 === 1) return `6008${two}.SH`
  if (n % 3 === 2) return `0009${two}.SZ`
  return `3007${two}.SZ`
}
