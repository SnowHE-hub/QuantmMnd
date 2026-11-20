import { useCallback, useEffect, useRef, useState, type TouchEvent } from 'react'
import { backDepth } from './backstack'
import { haptic } from './haptics'

/** 拉过这么远（手指实际移动的距离）才算数：给一次轻触感，松手才同步（规格 6.2） */
export const PULL_ARM_PX = 64
/** 两次下拉触发的同步之间至少隔这么久（规格 6.2） */
export const PULL_GAP_MS = 3000
/** 示例模式没有同步函数：指示转这么久就收起，不发任何请求 */
export const PULL_DEMO_MS = 600

export type PullPhase = 'idle' | 'drag' | 'busy'

export interface PullState {
  phase: PullPhase
  /** 手指往下移动了多少（像素）；不在拉的时候是 0 */
  dist: number
  /** 这一次是不是已经拉过阈值 */
  armed: boolean
}

/**
 * 下拉刷新（规格 6.2、6.3；批次 3 预登记 16、16.1）。挂在外壳滚动容器的触摸事件上。
 * - enabled 为假（设置页、个股详情、验证页）时什么都不做；返回层深度大于 0（弹层、二级页开着）、手指落在对话框里、
 *   容器不在最顶端时，这一次也不响应。
 * - 拉过 64px 给一次轻触感（每次下拉只一次）；松手后调 onRefresh（联网模式就是“现在同步”那个函数）。
 * - 两次调用之间至少隔 3 秒：3 秒内再拉过阈值，只收起不调用。
 * - 没有 onRefresh（示例模式）：转一下就收起，不发请求。
 */
export function usePullRefresh({ enabled, onRefresh, now = Date.now }: { enabled: boolean; onRefresh?: () => unknown; now?: () => number }) {
  const [st, setSt] = useState<PullState>({ phase: 'idle', dist: 0, armed: false })
  const g = useRef<{ y: number; armed: boolean } | null>(null)
  const last = useRef(-Infinity)
  const busy = useRef(false)
  const alive = useRef(true)
  const timer = useRef<number | null>(null)
  const refresh = useRef(onRefresh)
  refresh.current = onRefresh
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      if (timer.current !== null) window.clearTimeout(timer.current)
    }
  }, [])

  const collapse = useCallback(() => {
    g.current = null
    busy.current = false
    if (alive.current) setSt({ phase: 'idle', dist: 0, armed: false })
  }, [])

  const onTouchStart = useCallback(
    (e: TouchEvent<HTMLElement>) => {
      g.current = null
      if (!enabled || busy.current || backDepth() > 0) return
      const t = e.target as Element | null
      if (t && typeof t.closest === 'function' && t.closest('[role="dialog"]')) return
      if (e.currentTarget.scrollTop > 0) return
      const p = e.touches[0]
      if (!p) return
      g.current = { y: p.clientY, armed: false }
    },
    [enabled],
  )

  const onTouchMove = useCallback((e: TouchEvent<HTMLElement>) => {
    const cur = g.current
    if (!cur) return
    const p = e.touches[0]
    if (!p) return
    const dy = p.clientY - cur.y
    // 往上推、或者内容已经滚动了：这一次不是下拉
    if (dy <= 0 || e.currentTarget.scrollTop > 0) {
      g.current = null
      setSt({ phase: 'idle', dist: 0, armed: false })
      return
    }
    if (!cur.armed && dy >= PULL_ARM_PX) {
      cur.armed = true
      haptic('light') // 规格 6.3：下拉过阈值，每次下拉一次
    }
    setSt({ phase: 'drag', dist: dy, armed: cur.armed })
  }, [])

  const onTouchEnd = useCallback(() => {
    const cur = g.current
    g.current = null
    if (!cur) return
    if (!cur.armed) {
      collapse()
      return
    }
    const run = refresh.current
    if (!run) {
      // 示例模式：没有同步，也就没有“两次同步之间”的间隔；转一下就收起
      busy.current = true
      setSt({ phase: 'busy', dist: PULL_ARM_PX, armed: true })
      timer.current = window.setTimeout(() => {
        timer.current = null
        collapse()
      }, PULL_DEMO_MS)
      return
    }
    const t = now()
    if (t - last.current < PULL_GAP_MS) {
      collapse()
      return
    }
    last.current = t
    busy.current = true
    setSt({ phase: 'busy', dist: PULL_ARM_PX, armed: true })
    // 同步的成败由状态点和横幅说明（规格 6.2），这里只管收起
    void Promise.resolve()
      .then(() => run())
      .catch(() => undefined)
      .then(collapse)
  }, [collapse, now])

  // 页面换了（不再允许下拉）：拉到一半的这一次作废
  useEffect(() => {
    if (!enabled && g.current) collapse()
  }, [enabled, collapse])

  // 系统把这次触摸收走了（比如来电）：不算松手，只收起
  const onTouchCancel = useCallback(() => {
    if (g.current) collapse()
  }, [collapse])

  return { state: st, handlers: { onTouchStart, onTouchMove, onTouchEnd, onTouchCancel } }
}
