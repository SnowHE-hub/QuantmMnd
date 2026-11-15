/** @type {import('tailwindcss').Config} */
// 设计令牌（C10）：颜色、字号、圆角、阴影、间距都在这里和 src/styles/index.css 的 CSS 变量里定，组件里不写死颜色。
// 颜色里没有红和绿（主控裁决：不用红绿表示好坏或涨跌）。状态用中性的状态色加图标和文字。
// 默认色板整个换掉（不是 extend）：组件里写默认色板的类名（白、黑、各种色阶）不会生成任何样式。
const v = (name) => `var(--${name})`
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    colors: {
      transparent: 'transparent',
      current: 'currentColor',
      bg: v('bg'),
      surface: v('surface'),
      raised: v('raised'),
      muted: v('muted'),
      ink: v('ink'),
      sub: v('sub'),
      faint: v('faint'),
      line: v('line'),
      accent: { DEFAULT: v('accent'), strong: v('accent-strong'), soft: v('accent-soft') },
      'on-accent': v('on-accent'),
      amber: { DEFAULT: v('amber'), mark: v('amber-mark'), soft: v('amber-soft') },
      grey: { soft: v('grey-soft') },
      seg: v('seg'),
      strong: v('strong'),
      'on-strong': v('on-strong'),
      scrim: v('scrim'),
      c1: v('c1'),
      c2: v('c2'),
      c3: v('c3'),
      c4: v('c4'),
      c5: v('c5'),
      'bar-neutral': v('bar-neutral'),
      // C12：只给浮动盈亏的数字用（红涨绿跌，一定带 +/− 号）
      'pnl-up': v('pnl-up'),
      'pnl-down': v('pnl-down'),
    },
    extend: {
      fontFamily: {
        sans: ['-apple-system', 'BlinkMacSystemFont', '"PingFang SC"', '"HarmonyOS Sans SC"', '"HarmonyOS Sans"', '"MiSans"', '"Segoe UI"', '"Microsoft YaHei"', 'Roboto', 'sans-serif'],
      },
      // 字号四级以上：大数字、大标题、区块标题、正文、辅助文字、角标
      fontSize: {
        display: ['30px', { lineHeight: '36px', letterSpacing: '-0.01em', fontWeight: '700' }],
        title: ['22px', { lineHeight: '28px', letterSpacing: '-0.005em', fontWeight: '700' }],
        section: ['15px', { lineHeight: '22px', fontWeight: '600' }],
        body: ['14px', { lineHeight: '21px' }],
        caption: ['12px', { lineHeight: '17px' }],
        micro: ['11px', { lineHeight: '15px' }],
      },
      borderRadius: {
        card: '16px',
        btn: '12px',
        inner: '10px',
      },
      boxShadow: {
        card: v('shadow-card'),
        float: v('shadow-float'),
      },
      spacing: {
        gutter: '16px',
      },
    },
  },
  plugins: [],
}
