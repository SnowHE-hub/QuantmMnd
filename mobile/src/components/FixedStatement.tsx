import { FIXED_STATEMENT } from '../copy/words'

// 固定声明（产品方案 4.2）。放在候选页、个股详情、记分牌的顶部（C5 起都放了），设置页的"关于和声明"里也有一份。
// 文字只有一份，在 copy/words.ts 里，这里不接受改写：没有 children，也没有可以换文字的参数。
// 设计第二轮（主控对 Q2 的裁定）：文字一字不改，位置仍在首屏；它不是警告也不是操作，所以只是一行 t5 辅助文字，不再有蓝底强调块。

export function FixedStatement() {
  return (
    <p role="note" data-testid="fixed-statement" className="mx-gutter mb-3 mt-0 px-1 text-t5 text-sub">
      {FIXED_STATEMENT}
    </p>
  )
}
