// P3-56、P3-57：构建装机验证的测试应用（安卓 probe 变体，调试版包名 app.qmm.probe.dev）。
// 网页资源用验证包（dist-probe：带验证页、不带示例），所以这个测试应用可以按原规矩在站长同意后装真机
// （scripts/device/probe_device.ps1 -InstallProbe … -AllowPhysical）。不改应用 ID、不改任何原生配置，不传网关地址。
//
// 步骤（任何一步失败就停下，退出码非 0）：
//   1. npm run build:probe                         → dist-probe/
//   2. QM_WEBDIR=dist-probe npx cap sync android    → 安卓工程里的网页资源是验证包
//   3. <android>/gradlew(.bat) --offline :app:assembleProbeDebug -PqmProbeCa=… → app-probe-debug.apk
//   4. 复制成 app-probe-debug-probe.apk，原名那份删掉
//   5. 把安卓工程里的网页资源换回联网包：dist/ 在就 npx cap copy android；不在就删掉 assets/public，
//      免得下一次打正式应用误带验证页（会提示先 npm run build）。第 3 步失败时也照样做这一步。
//
// 用法（在 mobile/ 下）：
//   node scripts/device/build_probe_apk.mjs --probe-ca <仓库之外的测试 CA 公钥证书> \
//     [--probe-host 10.0.2.2] [--probe-port 8443] [--probe-bad-port 8444] [--java-home "C:/Program Files/Java/jdk-17"]
// 测试证书用 scripts/probe/make_test_ca.sh 生成到仓库之外。不要在悉尼 00:30–05:00 跑（要构建）。
import { spawnSync } from 'node:child_process'
import { copyFileSync, existsSync, rmSync } from 'node:fs'
import { dirname, isAbsolute, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..', '..')
const repo = join(root, '..')
const args = process.argv.slice(2)
const opt = (name) => {
  const i = args.indexOf(name)
  return i >= 0 ? args[i + 1] : undefined
}
const javaHome = opt('--java-home') ?? process.env.JAVA_HOME ?? 'C:/Program Files/Java/jdk-17'
const probeCa = opt('--probe-ca')
const OUT = join(root, 'android', 'app', 'build', 'outputs', 'apk', 'probe', 'debug')
const APK = join(OUT, 'app-probe-debug.apk')
const PROBE_APK = join(OUT, 'app-probe-debug-probe.apk')
const PUBLIC = join(root, 'android', 'app', 'src', 'main', 'assets', 'public')
// P2-11 S-1：Gradle 用全路径（Windows 上是 gradlew.bat），并且离线构建（依赖都已在本机缓存里）
const GRADLEW = join(root, 'android', process.platform === 'win32' ? 'gradlew.bat' : 'gradlew')

function refuse(msg) {
  console.error(msg)
  process.exit(2)
}

// 测试 CA：必须给、文件要在、并且在仓库之外（和 build.gradle 的规矩一致）
if (!probeCa) refuse('要用 --probe-ca 指明测试 CA 公钥证书（仓库之外；用 scripts/probe/make_test_ca.sh 生成）。')
if (!existsSync(probeCa)) refuse(`找不到测试 CA：${probeCa}`)
// 另一个盘符时 relative 给的是绝对路径，也算在仓库之外
const rel = relative(resolve(repo), resolve(probeCa))
const insideRepo = rel === '' || (!rel.startsWith('..') && !isAbsolute(rel))
if (insideRepo) refuse(`测试 CA 不能放在仓库里：${probeCa}`)

const gradleProps = [`-PqmProbeCa="${resolve(probeCa)}"`]
for (const [flag, prop] of [
  ['--probe-host', 'qmProbeHost'],
  ['--probe-port', 'qmProbePort'],
  ['--probe-bad-port', 'qmProbeBadPort'],
]) {
  const v = opt(flag)
  if (v !== undefined) gradleProps.push(`-P${prop}=${v}`)
}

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
  console.error('没有 dist/：已删掉安卓工程里的网页资源，免得误带验证页。下次打包前先 npm run build && npx cap sync android。')
  return true
}

let ok = run('验证包', 'npm run build:probe')
ok = ok && run('同步验证包进安卓工程', 'npx cap sync android', { env: { QM_WEBDIR: 'dist-probe' } })
if (ok) {
  rmSync(APK, { force: true })
  ok = run('打测试应用', `"${GRADLEW}" --offline :app:assembleProbeDebug ${gradleProps.join(' ')}`, { cwd: join(root, 'android'), env: { JAVA_HOME: javaHome } })
  ok = ok && existsSync(APK)
  if (ok) {
    copyFileSync(APK, PROBE_APK)
    rmSync(APK, { force: true })
    console.log(`\n装机验证的测试应用：${PROBE_APK}`)
  }
}
const restored = restoreLive()
process.exit(ok && restored ? 0 : 1)
