import type { CapacitorConfig } from '@capacitor/cli'

// 应用只加载打包在 APK 里的本地资源。不配置 server.url，不允许跳转到任何外部站点。
const config: CapacitorConfig = {
  appId: 'app.qmm.client',
  appName: 'QM',
  webDir: 'dist',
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
