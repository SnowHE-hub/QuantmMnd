// S12（D20；批次 3 预登记第 5 节、第 22 节）：正式构建（联网包）里不许有任何示例内容。
// 依次做：
//   1. 构建示例包到 dist-example/（对照：证明扫描抓得到）；
//   2. 构建验证包到 dist-probe/（P3-56：装机验证的测试应用用；带验证页、不带示例）；
//   3. 构建联网包到 dist/（npm run build，装机用的就是它）；
//   4. 带 QM_S12=1 跑 tests/s12build.test.ts：联网包里逐类一处都不许有，示例包里每类至少一处，
//      验证包里有验证页、没有任何示例内容；
//   5. check:sdk。
// 任何一步失败就停下，退出码非 0。这条检查依赖构建产物，所以不进 vitest 全量（s12build 没有 QM_S12 时整个跳过）。
import { spawnSync } from 'node:child_process'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')

function run(label, cmd, env = {}) {
  console.log(`\n== ${label}: ${cmd}`)
  const r = spawnSync(cmd, { cwd: root, shell: true, stdio: 'inherit', env: { ...process.env, ...env } })
  if (r.status !== 0) {
    console.error(`\nS12 检查没有通过：${label} 失败（退出码 ${r.status}）`)
    process.exit(r.status || 1)
  }
}

run('示例包', 'npm run build:example')
run('验证包', 'npm run build:probe')
run('联网包', 'npm run build')
run('扫描', 'npx vitest run tests/s12build.test.ts', { QM_S12: '1' })
run('第三方组件', 'npm run check:sdk')
console.log('\nS12 检查通过：联网包里没有示例内容；示例包里每一类都扫得到。')
