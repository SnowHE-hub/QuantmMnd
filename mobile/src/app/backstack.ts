import { useEffect, useRef } from 'react'

// 系统返回键（批次 1 遗留 P3-5；规格 6.5、M7；批次 3 预登记第 3 节）。不加依赖，用浏览器历史。
// 在 Capacitor 安卓壳里，系统返回键先让 WebView 后退，历史退到头才把 App 退到后台。所以：
//   打开弹层、进入二级页（个股详情）时压一层历史；返回键触发 popstate，只关最上面那一层；
//   一级页上没有压过的层，返回键交给系统（退到后台）。
// 用别的方式关掉（点遮罩、下拉、“知道了”、页面上的返回按钮）时，自己 history.back() 把那一层消掉，
// 这一次 back 引起的 popstate 由 skip 计数吃掉，不会误关下一层。

interface Layer {
  id: number
  close: () => void
}

const stack: Layer[] = []
let nextId = 1
let skip = 0
let listening = false

function onPop(): void {
  if (skip > 0) {
    skip -= 1
    return
  }
  const top = stack.pop()
  top?.close()
}

function ensureListener(): void {
  if (listening || typeof window === 'undefined') return
  window.addEventListener('popstate', onPop)
  listening = true
}

/** 现在压了几层（只给测试看） */
export function backDepth(): number {
  return stack.length
}

/** 只给测试用：清空（每条测试之间） */
export function resetBackStack(): void {
  stack.length = 0
  skip = 0
}

/**
 * 挂着的这段时间占一层历史：系统返回键先关它。onBack 是关掉这一层要做的事（关弹层、退出二级页）。
 * 组件卸载（用别的方式关掉）时把这一层从历史里消掉。
 */
export function useBackLayer(onBack: () => void): void {
  const cb = useRef(onBack)
  cb.current = onBack
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.history?.pushState !== 'function') return
    ensureListener()
    const layer: Layer = { id: nextId++, close: () => cb.current() }
    stack.push(layer)
    try {
      window.history.pushState({ qmLayer: layer.id }, '')
    } catch {
      // 拿不到历史（极少见）：返回键照系统默认处理
    }
    return () => {
      const i = stack.indexOf(layer)
      if (i < 0) return // 已经被返回键关掉、历史已经退过了
      stack.splice(i, 1)
      if (i === stack.length) {
        // 关的是最上面那一层：把它在历史里的那一格也退掉
        skip += 1
        try {
          window.history.back()
        } catch {
          skip -= 1
        }
      }
    }
  }, [])
}
