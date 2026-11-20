/// <reference types="vitest/config" />
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import { execFileSync } from 'node:child_process'

// 构建信息：提交号和构建时刻，显示在设置页。拿不到提交号（不在 git 仓库里构建）就写"未知"。
function buildInfo(): { commit: string; builtAt: string } {
  let commit = '未知'
  try {
    commit = execFileSync('git', ['rev-parse', '--short', 'HEAD'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim() || '未知'
    const dirty = execFileSync('git', ['status', '--porcelain', '--', '.'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim()
    if (dirty) commit += '+改动'
  } catch {
    commit = '未知'
  }
  return { commit, builtAt: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z') }
}

// 打包产物只加载 APK 里的本地资源：不允许远程脚本、远程样式、远程连接。
// 网络请求以后走原生通道（CapacitorHttp），不经过 WebView 的 fetch，所以 connect-src 只留 'self'。
const CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data:",
  "font-src 'self'",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
  "frame-src 'none'",
].join('; ')

function cspPlugin(): Plugin {
  return {
    name: 'qm-csp',
    apply: 'build',
    transformIndexHtml(html) {
      return html.replace(
        '<!--QM_CSP-->',
        `<meta http-equiv="Content-Security-Policy" content="${CSP}" />`,
      )
    },
  }
}

// S12（D20；批次 3 预登记第 22 节）：只有 production 模式（`npm run build`，装机用的联网包）不带示例；
// 示例包（`npm run build:example`）、开发、测试都带。
// P3-56（预登记第 25 节）：装机验证页（Probe）同样只在非 production 模式里有；验证包（`npm run build:probe`，
// 模式 probe）带验证页、不带示例（这个测试应用按规矩可以在站长同意后装真机）
const FIXTURES = /[\\/]src[\\/]fixtures[\\/]/

export default defineConfig(({ mode }) => ({
  plugins: [react(), cspPlugin()],
  base: './',
  define: { __QM_BUILD__: JSON.stringify(buildInfo()), __QM_EXAMPLE__: JSON.stringify(mode !== 'production' && mode !== 'probe'), __QM_PROBE__: JSON.stringify(mode !== 'production') },
  server: { host: '127.0.0.1', port: 5183, strictPort: true },
  build: {
    // 国行系统 WebView 的版本还没有在真机上读到，产物目标取保守值。
    target: ['chrome87'],
    outDir: 'dist',
    sourcemap: false,
    rollupOptions: {
      // 示例数据的生成器没有副作用：没人引用时整个 fixtures 目录不进包（联网包里就是这样）
      treeshake: { moduleSideEffects: (id: string) => !FIXTURES.test(id) },
    },
  },
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.test.{ts,tsx}'],
    setupFiles: ['tests/setup.ts'],
    restoreMocks: true,
    // Judge P3-27：全局超时 10 秒（vitest 默认 5 秒）。依据：两份克隆并发跑全量，24 次里 15 秒名单外的用例最长 4,884 毫秒，
    // 10 秒留两倍余量；单独跑时最慢的用例在 2.5 秒以内。已知更慢的 29 条另设 15 秒（tests/timeouts.ts）。见预登记 16.6
    testTimeout: 10_000,
  },
}))
