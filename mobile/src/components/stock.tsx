// 股票的写法（C10，站长要求）：只要页面上出现股票，一律"名称 + 带交易所后缀的代码"一起显示，名称是主，代码是辅。
// 代码照原样显示，不省略后缀，也不由页面补后缀（补错了比不补更糟）。

/** 纯文字的写法：名称在前，代码在后 */
export function stockLabel(name: string | null | undefined, ticker: string | null | undefined): string {
  return [name || '名称缺', ticker || '代码缺'].join(' ')
}

export function StockName({ name, ticker, big = false }: { name: string | null | undefined; ticker: string | null | undefined; big?: boolean }) {
  return (
    <span data-testid="stock-name" className="inline-flex flex-wrap items-baseline gap-x-1.5">
      <span className={`font-semibold text-ink ${big ? 'text-title' : 'text-section'}`}>{name || '名称缺'}</span>
      <span className={`num text-sub ${big ? 'text-body' : 'text-caption'}`}>{ticker || '代码缺'}</span>
    </span>
  )
}
