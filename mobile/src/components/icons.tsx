// 内联 SVG 图标（C10）。路径是自己画的 24×24 线条图标，不引图标库、不加运行时依赖。
// 颜色一律 currentColor，跟着文字色或状态色走。图标只是辅助，旁边总有文字；默认对读屏隐藏。

type P = { className?: string; size?: number; strokeWidth?: number }

function Svg({ className, size = 20, strokeWidth = 1.8, children, fill = 'none', name }: P & { children: React.ReactNode; fill?: string; name: string }) {
  return (
    <svg
      data-icon-name={name}
      aria-hidden="true"
      focusable="false"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill={fill}
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
    >
      {children}
    </svg>
  )
}

/** 今日：日历上一个点 */
export const IconToday = (p: P) => (
  <Svg {...p} name="today">
    <rect x="3.5" y="5" width="17" height="15.5" rx="3" />
    <path d="M3.5 10h17M8 3v4M16 3v4" />
    <circle cx="12" cy="15.2" r="1.6" fill="currentColor" stroke="none" />
  </Svg>
)
/** 账本：打开的本子 */
export const IconLedger = (p: P) => (
  <Svg {...p} name="ledger">
    <path d="M12 6.5C10.2 5 7.6 4.5 4 4.8v13.4c3.6-.3 6.2.2 8 1.7 1.8-1.5 4.4-2 8-1.7V4.8c-3.6-.3-6.2.2-8 1.7z" />
    <path d="M12 6.5v13.4" />
  </Svg>
)
/** 决策：带勾的清单 */
export const IconDecisions = (p: P) => (
  <Svg {...p} name="decisions">
    <rect x="4.5" y="4" width="15" height="17" rx="3" />
    <path d="M8 9.5l1.5 1.5L12 8.5M8 15.5l1.5 1.5 2.5-2.5M14.5 10h2M14.5 16h2" />
  </Svg>
)
/** 裁判：天平 */
export const IconJudge = (p: P) => (
  <Svg {...p} name="judge">
    <path d="M12 4v16M7 20h10M5 7h14" />
    <path d="M5 7l-2.5 6a2.5 2.5 0 0 0 5 0L5 7zM19 7l-2.5 6a2.5 2.5 0 0 0 5 0L19 7z" />
  </Svg>
)
/** 我：人像 */
export const IconMe = (p: P) => (
  <Svg {...p} name="me">
    <circle cx="12" cy="8.5" r="3.8" />
    <path d="M4.5 20c.9-3.6 3.9-5.6 7.5-5.6s6.6 2 7.5 5.6" />
  </Svg>
)
/** 验证：烧瓶 */
export const IconProbe = (p: P) => (
  <Svg {...p} name="probe">
    <path d="M9.5 3.5h5M10.5 3.5v5.2L5.2 18a2 2 0 0 0 1.7 3h10.2a2 2 0 0 0 1.7-3l-5.3-9.3V3.5" />
    <path d="M7.4 14.5h9.2" />
  </Svg>
)

/** 说明：圆里一个 i */
export const IconInfo = (p: P) => (
  <Svg {...p} name="info">
    <circle cx="12" cy="12" r="9" />
    <path d="M12 11v5.5" />
    <circle cx="12" cy="7.8" r="1.1" fill="currentColor" stroke="none" />
  </Svg>
)
/** 留意：三角里一个叹号 */
export const IconAlert = (p: P) => (
  <Svg {...p} name="alert">
    <path d="M10.3 4.2L2.8 17.6A2 2 0 0 0 4.5 20.5h15a2 2 0 0 0 1.7-2.9L13.7 4.2a2 2 0 0 0-3.4 0z" />
    <path d="M12 9.5v4.5" />
    <circle cx="12" cy="17" r="1.1" fill="currentColor" stroke="none" />
  </Svg>
)
/** 出了问题：圆里一个叉 */
export const IconCross = (p: P) => (
  <Svg {...p} name="cross">
    <circle cx="12" cy="12" r="9" />
    <path d="M9 9l6 6M15 9l-6 6" />
  </Svg>
)
/** 离线：断开的云 */
export const IconOffline = (p: P) => (
  <Svg {...p} name="offline">
    <path d="M7.5 18.5h9.8a3.7 3.7 0 0 0 .6-7.3A5.6 5.6 0 0 0 8 9.6a4.5 4.5 0 0 0-.5 8.9z" />
    <path d="M3.5 3.5l17 17" />
  </Svg>
)
/** 时钟 */
export const IconClock = (p: P) => (
  <Svg {...p} name="clock">
    <circle cx="12" cy="12" r="9" />
    <path d="M12 7v5l3.2 2" />
  </Svg>
)
/** 勾 */
export const IconCheck = (p: P) => (
  <Svg {...p} name="check">
    <path d="M5 12.5l4.5 4.5L19 7.5" />
  </Svg>
)
/** 空：托盘 */
export const IconInbox = (p: P) => (
  <Svg {...p} name="inbox">
    <path d="M3.5 13.5l2.7-7.2A2 2 0 0 1 8.1 5h7.8a2 2 0 0 1 1.9 1.3l2.7 7.2V18a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-4.5z" />
    <path d="M3.5 13.5h4.8l1.4 2.5h4.6l1.4-2.5h4.8" />
  </Svg>
)
/** 锁 */
export const IconLock = (p: P) => (
  <Svg {...p} name="lock">
    <rect x="5" y="10.5" width="14" height="10" rx="2.5" />
    <path d="M8 10.5V8a4 4 0 0 1 8 0v2.5" />
  </Svg>
)
export const IconChevronRight = (p: P) => (
  <Svg {...p} name="chevron-right">
    <path d="M9.5 6l6 6-6 6" />
  </Svg>
)
export const IconChevronLeft = (p: P) => (
  <Svg {...p} name="chevron-left">
    <path d="M14.5 6l-6 6 6 6" />
  </Svg>
)
export const IconChevronDown = (p: P) => (
  <Svg {...p} name="chevron-down">
    <path d="M6 9.5l6 6 6-6" />
  </Svg>
)
