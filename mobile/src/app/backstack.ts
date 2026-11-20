import { useEffect, useRef } from 'react'

// 系统返回键（批次 1 遗留 P3-5；规格 6.5、M7；批次 3 预登记第 3、18 节）。
// 层（弹层、二级页）只放在内存里的栈上；只要还有层开着，浏览器历史里就保持恰好一格占位：
//   栈从空变非空、历史里还没有占位：pushState 一格；
//   栈变空、历史里有占位：退掉那一格。放到微任务里做，等同一次提交里的卸载和挂载都完成再看，
//     所以“关 A 开 B”、严格模式的“挂上、卸掉、再挂上”都不会退（Judge P2-7）；
//   系统返回（popstate）：占位被用掉了，关最上面一层；还有层就再补一格。
// 任意一层的开、关、卸载、替换都只改栈，不再每层压一格、退一格（P3-44）。
// handleBack() 给别的返回键来源用（@capacitor/app 的 backButton，D28）：有层就关最上面一层并返回 true；没有层返回 false。

interface Layer {
  close: () => void
}

const stack: Layer[] = []
/** 历史里有没有我们压的那一格 */
let placeholder = false
/** 我们自己退掉占位、还没收到的 popstate 次数 */
let ownBacks = 0
let syncQueued = false
let listening = false

function canUseHistory(): boolean {
  return typeof window !== 'undefined' && typeof window.history?.pushState === 'function'
}

function pushPlaceholder(): void {
  // 自己退占位的那一下还没落地（popstate 没到）时不压：压了会和那次后退搅在一起。等 popstate 到了再补（onPop）
  if (placeholder || ownBacks > 0 || !canUseHistory()) return
  try {
    window.history.pushState({ qmBack: true }, '')
    placeholder = true
  } catch {
    // 拿不到历史：返回键照系统默认处理
  }
}

/** 栈空了就退掉占位；放在微任务里，等这一次提交的卸载、挂载都做完 */
function scheduleSync(): void {
  if (syncQueued) return
  syncQueued = true
  queueMicrotask(() => {
    syncQueued = false
    if (stack.length === 0 && placeholder && canUseHistory()) {
      placeholder = false
      ownBacks += 1
      try {
        window.history.back()
      } catch {
        ownBacks -= 1
      }
    } else if (stack.length > 0) {
      pushPlaceholder()
    }
  })
}

function onPop(): void {
  if (ownBacks > 0) {
    // 自己退占位引起的；这期间又有层开了，就补回一格
    ownBacks -= 1
    if (stack.length > 0) pushPlaceholder()
    return
  }
  // 系统返回：占位被用掉了
  placeholder = false
  const top = stack.pop()
  top?.close()
  if (stack.length > 0) pushPlaceholder()
}

function ensureListener(): void {
  if (listening || typeof window === 'undefined') return
  window.addEventListener('popstate', onPop)
  listening = true
}

/** 别的返回键来源（D28）：有层就关最上面一层，返回 true；没有层返回 false，由调用方交给系统 */
export function handleBack(): boolean {
  const top = stack.pop()
  if (!top) return false
  top.close()
  scheduleSync()
  return true
}

/** 现在有几层（只给测试看） */
export function backDepth(): number {
  return stack.length
}

/** 历史里有没有占位（只给测试看） */
export function hasPlaceholder(): boolean {
  return placeholder
}

/** 只给测试用：清空（每条测试之间） */
export function resetBackStack(): void {
  stack.length = 0
  placeholder = false
  ownBacks = 0
  syncQueued = false
}

/**
 * 挂着的这段时间占一层：系统返回键先关它。onBack 是关掉这一层要做的事（关弹层、退出二级页）。
 * 卸载（用别的方式关掉）时只从栈里拿掉，不动历史；栈空了由微任务统一退掉占位。
 */
export function useBackLayer(onBack: () => void): void {
  const cb = useRef(onBack)
  cb.current = onBack
  useEffect(() => {
    ensureListener()
    const layer: Layer = { close: () => cb.current() }
    stack.push(layer)
    pushPlaceholder()
    return () => {
      const i = stack.indexOf(layer)
      if (i >= 0) stack.splice(i, 1)
      scheduleSync()
    }
  }, [])
}
