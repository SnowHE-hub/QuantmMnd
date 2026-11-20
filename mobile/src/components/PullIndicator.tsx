import { PULL_ARM_PX, type PullState } from '../app/pullrefresh'

/** 指示最多往下走这么远 */
const MAX_OFFSET = 56
/** 同步进行时停在这里 */
const BUSY_OFFSET = 40

/**
 * 下拉刷新的指示（规格 6.2）：顶栏下面一个 24 的圆环（accent），叠在内容上面，内容不动。
 * 跟手（拉的距离的一半，最多 56）；没过阈值时圆环按进度画一段，过了画满；同步进行时转动；结束后收起 200ms。
 * 只动 transform 和 opacity；减少动态效果时不转（index.css）。读屏不念：同步状态由顶栏状态按钮说明。
 */
export function PullIndicator({ state }: { state: PullState }) {
  const { phase, dist, armed } = state
  const offset = phase === 'busy' ? BUSY_OFFSET : phase === 'drag' ? Math.min(dist / 2, MAX_OFFSET) : 0
  const progress = phase === 'busy' || armed ? 1 : Math.min(dist / PULL_ARM_PX, 1)
  const C = 2 * Math.PI * 9
  return (
    <div className="relative h-0" aria-hidden="true">
      <div
        data-testid="ptr"
        data-phase={phase}
        data-armed={armed ? '1' : '0'}
        data-drag={phase === 'drag' ? '1' : '0'}
        className="ptr pointer-events-none absolute left-1/2 top-0 z-10 -ml-4 flex h-8 w-8 items-center justify-center rounded-full bg-surface shadow-e1"
        style={{ transform: `translateY(${phase === 'idle' ? -40 : offset - 32}px)`, opacity: phase === 'idle' ? 0 : 1 }}
      >
        <svg width="24" height="24" viewBox="0 0 24 24" className={phase === 'busy' ? 'ptr-spin' : undefined}>
          <circle
            cx="12"
            cy="12"
            r="9"
            fill="none"
            stroke="var(--accent)"
            strokeWidth="2"
            strokeLinecap="round"
            strokeDasharray={phase === 'busy' ? `${C * 0.7} ${C}` : `${C * progress} ${C}`}
            transform="rotate(-90 12 12)"
          />
        </svg>
      </div>
    </div>
  )
}
