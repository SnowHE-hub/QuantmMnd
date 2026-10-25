import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'path';
import { liveRunnerPlugin } from './live_runner';

// 后端地址默认 8780（主控的只读接口）；子代理的测试服务用 QM_API_TARGET 指到 8790–8799，例如
//   QM_API_TARGET=http://127.0.0.1:8791 npx vite --port 5181 --strictPort --host 127.0.0.1
const API_TARGET = process.env.QM_API_TARGET || 'http://127.0.0.1:8780';

export default defineConfig({
  plugins: [react(), liveRunnerPlugin()],
  // 页头显示“后端在线（地址）”用：告诉页面 /api 实际代理到哪个后端（不再写死“WSL 8780 在线”）
  define: { __QM_API_TARGET__: JSON.stringify(API_TARGET) },
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    port: 5173,
    host: '127.0.0.1', // 只在本机监听（原来 host: true 对局域网开放，加上命令执行台等于远程执行）
    strictPort: true,
    proxy: {
      '/api': {
        target: API_TARGET,
        changeOrigin: true,
      },
    },
  },
});
