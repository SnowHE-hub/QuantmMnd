import { createContext, useContext } from 'react'
import { Tag } from './ui'

// 股票的写法（C10，站长要求；C11 按主控裁决 D9 定成"名称（代码.后缀）"，例如"贵州茅台（600519.SH）"）：
// 只要页面上出现股票，名称在前、代码带交易所后缀放在全角括号里，名称是主，代码是辅。
// 代码照原样显示，不省略后缀，也不由页面补后缀（补错了比不补更糟）。
// C10.1（Judge C-4）：示例模式下，每个代码旁边都有一枚"示例"标签，免得截图只截到代码时被当成真实持仓或真实建议。
// 示例模式由外壳用 ExampleMode 声明；联网模式不声明，就没有这枚标签。

export const ExampleMode = createContext(false)

/** 一枚"示例"小标签：灰描边（不是警告，不用琥珀）。只在示例模式出现 */
export function ExampleTag({ stacked = false }: { stacked?: boolean }) {
  const on = useContext(ExampleMode)
  if (!on) return null
  // S12：联网包里没有示例模式，这枚标签连同“示例”两个字都不进包
  return __QM_EXAMPLE__ ? <Tag testId="example-tag" className={stacked ? 'mt-0.5' : 'ml-1'}>示例</Tag> : null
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

/**
 * 股票的名称和代码。标题和句子里：名称（代码.后缀），名称 t3/500、代码 t5 辅助色；
 * stacked（列表里）：名称一行、代码一行（规格 2.1，D9 允许）。
 */
export function StockName({ name, ticker, stacked = false }: { name: string | null | undefined; ticker: string | null | undefined; big?: boolean; stacked?: boolean }) {
  if (stacked) {
    return (
      <span data-testid="stock-name" className="flex min-w-0 flex-col">
        <span className="flex items-center text-t3 text-ink">
          <span className="truncate">{name || '名称缺'}</span>
          {ticker ? <ExampleTag /> : null}
        </span>
        <span className="num text-t5 text-sub">{ticker || '代码缺'}</span>
      </span>
    )
  }
  return (
    <span data-testid="stock-name" className="inline-flex flex-wrap items-baseline">
      <span className="text-t3 font-medium text-ink">{name || '名称缺'}</span>
      <span className="num text-t5 text-sub">
        （{ticker || '代码缺'}）{ticker ? <ExampleTag /> : null}
      </span>
    </span>
  )
}
