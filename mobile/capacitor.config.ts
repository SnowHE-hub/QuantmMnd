import type { CapacitorConfig } from '@capacitor/cli'

// D29：同步进安卓工程的网页目录。缺省是联网包（dist）；示例测试包（只装模拟器，给 check_secure 用）
// 由 scripts/device/build_example_apk.mjs 带 QM_WEBDIR=dist-example 同步；装机验证的测试应用（probe 变体）
// 带 QM_WEBDIR=dist-probe 同步（P3-56）。只认这三个值，别的直接报错
const WEB_DIRS = ['dist', 'dist-example', 'dist-probe']
const webDir = process.env.QM_WEBDIR ?? 'dist'
if (!WEB_DIRS.includes(webDir)) throw new Error(`QM_WEBDIR 只能是 ${WEB_DIRS.join(' 或 ')}，现在是 ${webDir}`)

// 应用只加载打包在 APK 里的本地资源。不配置 server.url，不允许跳转到任何外部站点。
const config: CapacitorConfig = {
  appId: 'app.qmm.client',
  appName: 'QM',
  webDir,
  // 不往系统日志里写插件调用和控制台输出（审查 B2 表第三行）。
  loggingBehavior: 'none',
  android: {
    allowMixedContent: false,
    captureInput: false,
    webContentsDebuggingEnabled: false,
  },
  server: {
    androidScheme: 'https',
    allowNavigation: [],
    cleartext: false,
  },
}

export default config
