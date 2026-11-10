import { useEffect, useState } from 'react'
import { Capacitor, registerPlugin } from '@capacitor/core'

// 禁止截图和录屏（安卓的 FLAG_SECURE）。
//
// 默认是开的：MainActivity.onCreate 在任何内容画出来之前就加上这个标志。
// 只有页面明确声明"这一页没有个人层内容"时才关掉；页面要求保护时，
// 要等原生一侧确认标志确实在，才允许把个人内容画出来。确认不了就不显示。
//
// 原生实现在 android/app/src/main/java/app/qmm/client/，不依赖任何第三方插件。

interface PrivacyScreenPlugin {
  setSecure(options: { enabled: boolean }): Promise<{ enabled: boolean }>
}

const PrivacyScreen = registerPlugin<PrivacyScreenPlugin>('PrivacyScreen')

/**
 * 保护状态：
 *   ok       要求保护并且已确认打开；或者这一页不需要保护
 *   pending  正在确认，个人内容先不画
 *   failed   确认不了，个人内容不显示
 */
export type SecureState = 'ok' | 'pending' | 'failed'

// 请求按发出的顺序排队交给原生，后发的不会被先发的结果盖掉。
let chain: Promise<unknown> = Promise.resolve()

function request(enabled: boolean): Promise<boolean> {
  const run = async () => {
    const r = await PrivacyScreen.setSecure({ enabled })
    return r.enabled
  }
  const p = chain.then(run, run)
  chain = p.catch(() => undefined)
  return p
}

/**
 * sensitive 为 true：这一页有个人层内容，要求禁止截图，返回确认结果。
 * sensitive 为 false：这一页明确没有个人层内容，可以截图。
 * 不在安卓应用里运行时（开发时的桌面浏览器）没有这个标志可设，直接返回 ok。
 */
export function useSecureScreen(sensitive: boolean): SecureState {
  const native = Capacitor.isNativePlatform()
  // 记下结果是针对哪一次要求的。要求变了而新的确认还没回来时，一律当作还没确认。
  const [result, setResult] = useState<{ for: boolean; state: SecureState } | null>(null)

  useEffect(() => {
    if (!native) return
    let alive = true
    request(sensitive).then(
      (enabled) => {
        if (alive) setResult({ for: sensitive, state: !sensitive || enabled ? 'ok' : 'failed' })
      },
      () => {
        // 关不掉保护没有害处；开不了保护就不能显示个人内容。
        if (alive) setResult({ for: sensitive, state: sensitive ? 'failed' : 'ok' })
      },
    )
    return () => {
      alive = false
    }
  }, [native, sensitive])

  if (!native || !sensitive) return 'ok'
  return result !== null && result.for === sensitive ? result.state : 'pending'
}
