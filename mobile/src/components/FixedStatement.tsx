import { FIXED_STATEMENT } from '../copy/words'

// 固定声明（产品方案 4.2）。放在候选页、个股详情、记分牌的顶部（C5 起都放了），设置页的"关于和声明"里也有一份。
// 文字只有一份，在 copy/words.ts 里，这里不接受改写：没有 children，也没有可以换文字的参数。
// 用中性的边框和图标，不用红绿。

export function FixedStatement() {
  return (
    <div role="note" data-testid="fixed-statement" className="mx-gutter my-2.5 flex gap-2.5 rounded-btn bg-raised px-3.5 py-3 text-caption text-ink">
      <span aria-hidden className="mt-px flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-surface text-[12px] font-bold text-accent">
        ※
      </span>
      <span>{FIXED_STATEMENT}</span>
    </div>
  )
}
