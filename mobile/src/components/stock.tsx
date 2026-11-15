import { createContext, useContext } from 'react'

// 股票的写法（C10，站长要求；C11 按主控裁决 D9 定成"名称（代码.后缀）"，例如"贵州茅台（600519.SH）"）：
// 只要页面上出现股票，名称在前、代码带交易所后缀放在全角括号里，名称是主，代码是辅。
// 代码照原样显示，不省略后缀，也不由页面补后缀（补错了比不补更糟）。
// C10.1（Judge C-4）：示例模式下，每个代码旁边都有一枚"示例"标签，免得截图只截到代码时被当成真实持仓或真实建议。
// 示例模式由外壳用 ExampleMode 声明；联网模式不声明，就没有这枚标签。

export const ExampleMode = createContext(false)

/** 一枚"示例"小标签。只在示例模式出现 */
export function ExampleTag({ stacked = false }: { stacked?: boolean }) {
  const on = useContext(ExampleMode)
  if (!on) return null
  return (
    <span data-testid="example-tag" className={`${stacked ? 'mt-0.5' : 'ml-1'} inline-flex items-center rounded-full bg-amber-soft px-1.5 align-[1px] text-micro font-semibold text-amber`}>
      示例
    </span>
  )
}

/** 文字里有股票代码时，示例模式在后面跟一枚"示例"标签（标题这类由电脑写好的整句用它） */
const CODE = /\d{6}\.(SH|SZ|BJ)/
export function WithExample({ text }: { text: string }) {
  return (
    <>
      {text}
      {CODE.test(text) ? <ExampleTag /> : null}
    </>
  )
}

/** 纯文字的写法：名称（代码.后缀） */
export function stockLabel(name: string | null | undefined, ticker: string | null | undefined): string {
  return `${name || '名称缺'}（${ticker || '代码缺'}）`
}

/** 单独一个代码（表格里的代码列）。示例标签放在代码下面一行，表格不至于挤 */
export function StockCode({ ticker }: { ticker: string }) {
  return (
    <span className="num inline-flex flex-col items-start whitespace-nowrap">
      <span>{ticker}</span>
      <ExampleTag stacked />
    </span>
  )
}

export function StockName({ name, ticker, big = false }: { name: string | null | undefined; ticker: string | null | undefined; big?: boolean }) {
  return (
    <span data-testid="stock-name" className="inline-flex flex-wrap items-baseline">
      <span className={`font-semibold text-ink ${big ? 'text-title' : 'text-section'}`}>{name || '名称缺'}</span>
      <span className={`num text-sub ${big ? 'text-body' : 'text-caption'}`}>
        （{ticker || '代码缺'}）{ticker ? <ExampleTag /> : null}
      </span>
    </span>
  )
}
