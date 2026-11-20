import { useEffect, useState } from 'react'

/** 等这么久才画块，免得一闪（规格 3.11） */
export const SKELETON_DELAY_MS = 150

function Bar({ w, h, className = '' }: { w: string; h: number; className?: string }) {
  return <div data-skel className={`skel rounded-tag ${className}`} style={{ width: w, height: h }} />
}

/**
 * 骨架屏（规格 3.11、6.1）：只在联网模式、手上没有任何快照、第一次同步还没结束时出现。
 * 形状照今日页画：概览卡三条，加三张待办卡（标题条、两行文字条、右下一个按钮块）。
 * 等 150ms 才画块；整块 aria-busy，读屏念“正在读取”。微光只动透明度，减少动态效果时不动（index.css）。
 */
export function Skeleton() {
  const [shown, setShown] = useState(false)
  useEffect(() => {
    const t = window.setTimeout(() => setShown(true), SKELETON_DELAY_MS)
    return () => window.clearTimeout(t)
  }, [])
  return (
    <div data-testid="skeleton" aria-busy="true" role="status" aria-label="正在读取" data-shown={shown ? '1' : '0'}>
      <span className="sr-only">正在读取</span>
      {shown ? (
        <div aria-hidden="true">
          <div className="mx-gutter mb-3 space-y-3 rounded-card bg-surface p-4 shadow-e1">
            <Bar w="40%" h={16} />
            <Bar w="62%" h={34} />
            <Bar w="48%" h={14} />
          </div>
          {[0, 1, 2].map((i) => (
            <div key={i} data-skel-card className="mx-gutter mb-3 rounded-card bg-surface p-4 shadow-e1">
              <Bar w="56%" h={20} />
              <Bar w="92%" h={14} className="mt-3" />
              <Bar w="74%" h={14} className="mt-2" />
              <div className="mt-3 flex justify-end">
                <div data-skel className="skel rounded-btn" style={{ width: 84, height: 44 }} />
              </div>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  )
}
