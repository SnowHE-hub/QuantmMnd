// D29：构建“示例测试包”——只装模拟器，给需要示例场景的设备脚本（check_secure）用。
// 不改应用 ID、不改任何原生配置：包名照旧是调试包的 app.qmm.client.dev，只是网页资源换成示例包（dist-example），
// 产物复制成文件名带 example 的一份。不传网关地址（-PqmGwHost），所以装上以后进的是示例模式。
//
// 步骤（任何一步失败就停下，退出码非 0）：
//   1. npm run build:example                       → dist-example/
//   2. QM_WEBDIR=dist-example npx cap sync android  → 安卓工程里的网页资源是示例包
//   3. <android>/gradlew(.bat) --offline :app:assembleClientDebug → app-client-debug.apk
//   4. 复制成 app-client-debug-example.apk
//   5. 把安卓工程里的网页资源换回联网包：dist/ 在就 npx cap copy android；不在就删掉 assets/public，
//      免得下一次打包误带示例（会提示先 npm run build）。第 3 步失败时也照样做这一步。
//
// 用法（在 mobile/ 下）：node scripts/device/build_example_apk.mjs [--java-home "C:/Program Files/Java/jdk-17"]
// 不要在悉尼 00:30–05:00 跑（要构建）。
import { spawnSync } from 'node:child_process'
import { copyFileSync, existsSync, rmSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..', '..')
const args = process.argv.slice(2)
const i = args.indexOf('--java-home')
const javaHome = i >= 0 ? args[i + 1] : process.env.JAVA_HOME ?? 'C:/Program Files/Java/jdk-17'
const OUT = join(root, 'android', 'app', 'build', 'outputs', 'apk', 'client', 'debug')
const APK = join(OUT, 'app-client-debug.apk')
const EXAMPLE_APK = join(OUT, 'app-client-debug-example.apk')
const PUBLIC = join(root, 'android', 'app', 'src', 'main', 'assets', 'public')
// P2-11 S-1：Gradle 用全路径（Windows 上是 gradlew.bat），并且离线构建（依赖都已在本机缓存里）
const GRADLEW = join(root, 'android', process.platform === 'win32' ? 'gradlew.bat' : 'gradlew')

function run(label, cmd, opts = {}) {
  console.log(`\n== ${label}: ${cmd}`)
  const r = spawnSync(cmd, { cwd: opts.cwd ?? root, shell: true, stdio: 'inherit', env: { ...process.env, ...(opts.env ?? {}) } })
  return r.status === 0
}

function restoreLive() {
  if (existsSync(join(root, 'dist', 'index.html'))) {
    if (!run('换回联网包的网页资源', 'npx cap copy android', { env: { QM_WEBDIR: 'dist' } })) {
      rmSync(PUBLIC, { recursive: true, force: true })
      console.error('换回联网包失败：已删掉安卓工程里的网页资源。下次打包前先 npm run build && npx cap sync android。')
      return false
    }
    return true
  }
  rmSync(PUBLIC, { recursive: true, force: true })
  console.error('没有 dist/：已删掉安卓工程里的网页资源，免得误带示例。下次打包前先 npm run build && npx cap sync android。')
  return true
}

let ok = run('示例包', 'npm run build:example')
ok = ok && run('同步示例包进安卓工程', 'npx cap sync android', { env: { QM_WEBDIR: 'dist-example' } })
if (ok) {
  rmSync(APK, { force: true })
  ok = run('打调试包', `"${GRADLEW}" --offline :app:assembleClientDebug`, { cwd: join(root, 'android'), env: { JAVA_HOME: javaHome } })
  ok = ok && existsSync(APK)
  if (ok) {
    copyFileSync(APK, EXAMPLE_APK)
    // 原名那份删掉：它带的是示例资源，留着容易被当成联网测试包装上
    rmSync(APK, { force: true })
    console.log(`\n示例测试包：${EXAMPLE_APK}（只装模拟器）`)
  }
}
const restored = restoreLive()
process.exit(ok && restored ? 0 : 1)
