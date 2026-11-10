import { useEffect } from 'react'
import { Capacitor, registerPlugin } from '@capacitor/core'

// 禁止截图和录屏的原生薄层（安卓的 FLAG_SECURE）。实现在
// android/app/src/main/java/app/qmm/client/PrivacyScreenPlugin.java，不依赖任何第三方插件。

interface PrivacyScreenPlugin {
  setSecure(options: { enabled: boolean }): Promise<{ enabled: boolean }>
}

const PrivacyScreen = registerPlugin<PrivacyScreenPlugin>('PrivacyScreen')

let holders = 0

async function apply(enabled: boolean): Promise<void> {
  if (!Capacitor.isNativePlatform()) return
  try {
    await PrivacyScreen.setSecure({ enabled })
  } catch {
    // 设置失败时不能假装成功：留在控制台，页面由调用方决定是否显示内容。
    console.warn('PrivacyScreen.setSecure failed')
  }
}

/**
 * 页面显示个人层内容期间禁止截图。多个页面同时要求时，全部离开后才解除。
 * active 为 false 时不要求。
 */
export function useSecureScreen(active: boolean): void {
  useEffect(() => {
    if (!active) return
    holders += 1
    if (holders === 1) void apply(true)
    return () => {
      holders -= 1
      if (holders === 0) void apply(false)
    }
  }, [active])
}
