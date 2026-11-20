import { compactWan, display, signOf } from '../util/fixed'
import { haptic } from '../app/haptics'

// 金额的显示（C12，裁决补充 D3'）。
// - 数值是字符串定点小数，显示只加千分位和符号（util/fixed.ts 的 display），不经过 Number。
// - 浮动盈亏照 A 股习惯红涨绿跌，并且一定带 +/− 号：不能只靠颜色区分（色盲、黑白截图）。
// - "眼睛"隐藏时显示 ****，DOM 里、读屏标签里都没有金额（不是视觉上藏起来，是根本不画）。
// - 这是全应用唯一用红绿色的地方（text-pnl-up / text-pnl-down）。

export const HIDDEN = '****'

/** 一个金额。hidden 时整个换成 ****，读屏读"金额已隐藏" */
export function Money({ value, hidden, pnl = false, className = '', testId = 'money', suffix = '', compact = false }: { value: string | null; hidden: boolean; pnl?: boolean; className?: string; testId?: string; /** 绝对值不小于一百万时写成"123.46万"（持仓表的行里用；总市值永远写全） */ compact?: boolean; /** 跟在数字后面、同一个颜色的符号（百分比的 %）。外部评审第二轮：深色模式下 % 曾是白色 */ suffix?: string }) {
  if (hidden) {
    return (
      <span data-testid={testId} data-hidden="1" aria-label="金额已隐藏" className={`num text-sub ${className}`}>
        {HIDDEN}
      </span>
    )
  }
  if (value === null) {
    return (
      <span data-testid={testId} className={`num text-sub ${className}`}>
        —
      </span>
    )
  }
  const s = signOf(value)
  const color = !pnl ? 'text-ink' : s > 0 ? 'text-pnl-up' : s < 0 ? 'text-pnl-down' : 'text-sub'
  return (
    <span data-testid={testId} data-sign={pnl ? String(s) : undefined} className={`num ${color} ${className}`}>
      {(compact ? compactWan(value, pnl) : null) ?? display(value, pnl)}
      {suffix}
    </span>
  )
}

/** 眼睛图标：睁眼（显示中）/ 闭眼（已隐藏） */
function Eye({ closed }: { closed: boolean }) {
  return (
    <svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12s-3.5 6.5-9.5 6.5S2.5 12 2.5 12z" />
      <circle cx="12" cy="12" r="2.8" />
      {closed ? <path d="M4 20L20 4" /> : null}
    </svg>
  )
}

/** "眼睛"按钮：一键隐藏或显示全部金额。选择记在本机（useAmountsHidden） */
export function EyeButton({ hidden, onToggle }: { hidden: boolean; onToggle: () => void }) {
  return (
    <button
      type="button"
      data-testid="amounts-eye"
      aria-pressed={hidden}
      aria-label={hidden ? '显示金额' : '隐藏金额'}
      onClick={() => {
        haptic('light') // 规格 6.3：眼睛切换
        onToggle()
      }}
      className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-full text-sub"
    >
      <Eye closed={hidden} />
    </button>
  )
}

// "眼睛"的选择记在本机：只存一个"隐藏/显示"的标记，不存任何金额。读写失败（隐私模式、被清掉）时按"显示"处理。
export const HIDE_KEY = 'qm.amounts.hidden'

export function readHidden(): boolean {
  try {
    return window.localStorage.getItem(HIDE_KEY) === '1'
  } catch {
    return false
  }
}

export function writeHidden(v: boolean): void {
  try {
    window.localStorage.setItem(HIDE_KEY, v ? '1' : '0')
  } catch {
    // 记不住就算了：这次运行里照样隐藏
  }
}

// 今日页那一处总市值另记一个标记（主控裁决补充三 D16）：缺省隐藏，点开才显示；持仓页还用上面那个（缺省显示）。
// 也只存"显示/隐藏"，不存任何金额。读写失败时按"隐藏"处理。
export const TODAY_SHOW_KEY = 'qm.amounts.today.shown'

export function readTodayShown(): boolean {
  try {
    return window.localStorage.getItem(TODAY_SHOW_KEY) === '1'
  } catch {
    return false
  }
}

export function writeTodayShown(v: boolean): void {
  try {
    window.localStorage.setItem(TODAY_SHOW_KEY, v ? '1' : '0')
  } catch {
    // 记不住就算了：下次打开还是隐藏
  }
}
