/** @type {import('tailwindcss').Config} */
// 颜色取自《页面样机》的 CSS 变量，去掉了其中的红和绿（主控裁决：不用红绿表示好坏或涨跌）。
// 状态用中性的状态色加图标和文字。
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        bg: 'var(--bg)',
        ink: 'var(--ink)',
        sub: 'var(--sub)',
        line: 'var(--line)',
        paper: 'var(--paper)',
        soft: 'var(--soft)',
        accent: { DEFAULT: 'var(--accent)', soft: 'var(--accent-soft)' },
        amber: { DEFAULT: 'var(--amber)', soft: 'var(--amber-soft)' },
        grey: { soft: 'var(--grey-soft)' },
      },
      fontFamily: {
        sans: ['-apple-system', '"Segoe UI"', '"PingFang SC"', '"MiSans"', '"Microsoft YaHei"', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
