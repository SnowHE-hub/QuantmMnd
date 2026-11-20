/// <reference types="vite/client" />

/** 构建信息：提交号和构建时刻，由 vite.config.ts 在打包时写入 */
declare const __QM_BUILD__: { commit: string; builtAt: string }

/**
 * S12（D20；批次 3 预登记第 22 节）：这个包带不带示例模式。vite.config.ts 按构建模式写入：
 * `npm run build`（production）是联网包，为假；示例包（`npm run build:example`）、开发、测试为真。
 * 判断一律直接写这个常量，压缩时死分支连同里面的字符串一起去掉。
 */
declare const __QM_EXAMPLE__: boolean

/**
 * P3-56（批次 3 预登记第 25 节）：这个包带不带装机验证页（pages/Probe.tsx）。联网包（production）为假；
 * 验证包（`npm run build:probe`）、示例包、开发、测试为真。验证包不带示例（__QM_EXAMPLE__ 为假）。
 */
declare const __QM_PROBE__: boolean
