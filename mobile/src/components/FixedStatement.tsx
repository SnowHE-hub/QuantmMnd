import { FIXED_STATEMENT } from '../copy/words'

// 固定声明（产品方案 4.2）。放在候选页、个股详情、记分牌的顶部；这三页还没有做，现在先出现在设置页的"关于和声明"里。
// 文字只有一份，在 copy/words.ts 里，这里不接受改写：没有 children，也没有可以换文字的参数。
// 用中性的边框和图标，不用红绿。

export function FixedStatement() {
  return (
    <div role="note" data-testid="fixed-statement" className="mx-3 my-1.5 rounded-[10px] border border-line bg-grey-soft px-3 py-[9px] text-[12.5px] text-ink">
      <span aria-hidden className="mr-1.5">
        ※
      </span>
      {FIXED_STATEMENT}
    </div>
  )
}
