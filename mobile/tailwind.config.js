/** @type {import('tailwindcss').Config} */
// 颜色取自《页面样机》的 CSS 变量。状态标签只用灰色和琥珀色，不用红绿表示涨跌以外的含义。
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
        bad: { DEFAULT: 'var(--bad)', soft: 'var(--bad-soft)' },
        ok: { DEFAULT: 'var(--ok)', soft: 'var(--ok-soft)' },
        grey: { soft: 'var(--grey-soft)' },
      },
      fontFamily: {
        sans: ['-apple-system', '"Segoe UI"', '"PingFang SC"', '"MiSans"', '"Microsoft YaHei"', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
