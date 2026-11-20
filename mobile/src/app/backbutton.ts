import { App } from '@capacitor/app'
import { Capacitor } from '@capacitor/core'
import { handleBack } from './backstack'

// 安卓系统返回键（Judge P2-6 → 主控 D28；批次 3 预登记第 18 节）。
// Capacitor 安卓壳本身不把返回键交给网页；装了 @capacitor/app 并监听 backButton 以后，返回键由这里处理：
//   有层（弹层、二级页）就关最上面一层（backstack.handleBack）；没有层就交给系统，退到后台（minimizeApp）。
// 浏览器和测试里不注册（那里返回走 popstate，见 backstack.ts）。这个包只在这一个文件里引用。

/** 只用到的两个方法；测试里换成替身 */
export interface BackApp {
  addListener: (event: 'backButton', cb: () => void) => Promise<unknown> | unknown
  minimizeApp: () => Promise<unknown> | unknown
}

let installed = false

/** 只给测试用 */
export function resetBackButton(): void {
  installed = false
}

export function installBackButton(app: BackApp = App as unknown as BackApp, isNative: () => boolean = () => Capacitor.isNativePlatform()): void {
  if (installed) return
  let native = false
  try {
    native = isNative()
  } catch {
    native = false
  }
  if (!native) return
  installed = true
  try {
    const r = app.addListener('backButton', () => {
      if (handleBack()) return
      try {
        const m = app.minimizeApp() as { catch?: (cb: () => void) => unknown } | undefined
        if (m && typeof m.catch === 'function') m.catch(() => undefined)
      } catch {
        // 退不到后台就算了，不影响别的
      }
    }) as { catch?: (cb: () => void) => unknown } | undefined
    if (r && typeof r.catch === 'function') r.catch(() => undefined)
  } catch {
    installed = false
  }
}
