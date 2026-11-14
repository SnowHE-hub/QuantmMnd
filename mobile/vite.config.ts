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

export default defineConfig({
  plugins: [react(), cspPlugin()],
  base: './',
  define: { __QM_BUILD__: JSON.stringify(buildInfo()) },
  server: { host: '127.0.0.1', port: 5183, strictPort: true },
  build: {
    // 国行系统 WebView 的版本还没有在真机上读到，产物目标取保守值。
    target: ['chrome87'],
    outDir: 'dist',
    sourcemap: false,
  },
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.test.{ts,tsx}'],
    setupFiles: ['tests/setup.ts'],
    restoreMocks: true,
  },
})
