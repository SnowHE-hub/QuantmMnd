import { Capacitor } from '@capacitor/core'
import { Haptics, ImpactStyle, NotificationType } from '@capacitor/haptics'

// 触感反馈（设计第二轮批次 3；规格 6.3、6.4；批次 3 预登记第 2 节）。
// 只在规格 6.3 表里列出的少数确认动作上用：记录展开和选项、记录确认/离线记下/被拒、眼睛切换、分段控件、顶栏子页切换。
// 非原生环境（浏览器、测试）什么都不做；调用失败静默忽略，绝不影响记录流程。跟随系统设置，App 里不另设开关。
// 不放进 src/native（那里和客户端 c78aa62 保持一字不差）。

export type HapticKind = 'light' | 'success' | 'warning'
type Impl = (kind: HapticKind) => unknown

const native: Impl = (kind) =>
  kind === 'light' ? Haptics.impact({ style: ImpactStyle.Light }) : Haptics.notification({ type: kind === 'success' ? NotificationType.Success : NotificationType.Warning })

let override: Impl | null = null

/** 只给测试用：换上一个记录调用的替身；传 null 恢复 */
export function setHapticImpl(f: Impl | null): void {
  override = f
}

export function haptic(kind: HapticKind): void {
  let f: Impl | null = override
  if (f === null) {
    try {
      f = Capacitor.isNativePlatform() ? native : null
    } catch {
      f = null
    }
  }
  if (f === null) return
  try {
    const r = f(kind) as { catch?: (cb: () => void) => unknown } | undefined
    if (r && typeof r.catch === 'function') r.catch(() => undefined)
  } catch {
    // 静默：触感失败不影响任何流程
  }
}
