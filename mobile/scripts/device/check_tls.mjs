// 证书错误和连不上要分开提示（Judge C3 的变异 N2、装机前清单 E5），只在模拟器上跑。
//
// 准备：联调网关照 check_live.mjs 起好（带 TLS，证书由测试 CA 签发）。另外构建一个"信错了 CA"的调试包：
//   ./gradlew.bat :app:assembleClientDebug -PqmGwHost=10.0.2.2 -PqmGwPort=<TLS 端口> -PqmGwCa=<另一张 CA 的公钥证书，例如 make_test_ca.sh 生成的 other_ca.pem>
// 这个包连得上网关，但网关的证书不是它信任的那张 CA 签的。
//
// 核对的内容：
//   T1 信错了 CA 的包去配对：页面写"证书没有通过校验"，不写"联系不上"
//   T2 网关的审计日志里没有这次配对请求（TLS 握手就断了）
//   T3 断网之后再配对：页面写"联系不上家里的电脑"，不写"证书"
// 任何一项不符，退出码为 1。只接受以 emulator- 开头的序列号，不对真机运行。
//
// 用法：
//   node scripts/device/check_tls.mjs --serial emulator-5554 --apk <信错了 CA 的调试包> \
//     --info //wsl.localhost/Ubuntu/tmp/qm_e2e_info.json --ctl //wsl.localhost/Ubuntu/tmp/qm_e2e_ctl

import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { WrongPackage, assertApkKind, assertEmulator } from './emulator_guard.mjs'

const args = process.argv.slice(2)
const opt = (n) => {
  const i = args.indexOf(n)
  return i >= 0 ? args[i + 1] : undefined
}
const serial = opt('--serial')
const apk = opt('--apk')
const infoPath = opt('--info')
const ctlPath = opt('--ctl')
const ADB = opt('--adb') ?? 'D:/Android/Sdk/platform-tools/adb.exe'
const PKG = 'app.qmm.client.dev'
const ACT = `${PKG}/app.qmm.client.MainActivity`

// D29：只在模拟器上跑（序列号、已连接、ro.kernel.qemu 或 ro.boot.qemu 为 1）；用联网测试包，不用示例测试包
assertEmulator(ADB, serial)
assertApkKind(apk, 'live')
for (const [n, p] of [['--apk', apk], ['--info', infoPath], ['--ctl', ctlPath]]) {
  if (!p || !existsSync(p)) {
    console.error(`${n} 没有给，或者文件不存在`)
    process.exit(2)
  }
}

const env = { ...process.env, MSYS_NO_PATHCONV: '1' }
const adb = (a) => execFileSync(ADB, ['-s', serial, ...a], { maxBuffer: 64 * 1024 * 1024, env })
const sh = (cmd) => adb(['shell', cmd]).toString('utf8')
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const info = () => JSON.parse(readFileSync(infoPath, 'utf8'))
if (sh('getprop ro.kernel.qemu').trim() !== '1') {
  console.error('这台设备不是模拟器（ro.kernel.qemu 不是 1）。不运行。')
  process.exit(2)
}

function screenText() {
  try {
    sh('uiautomator dump /sdcard/qm_ui.xml >/dev/null 2>&1')
    const xml = sh('cat /sdcard/qm_ui.xml')
    sh('rm -f /sdcard/qm_ui.xml')
    const nodes = []
    for (const m of xml.matchAll(/text="([^"]*)"[^>]*class="([^"]*)"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"/g)) {
      nodes.push({ text: m[1], cls: m[2], x: (Number(m[3]) + Number(m[5])) / 2, y: (Number(m[4]) + Number(m[6])) / 2 })
    }
    return nodes
  } catch {
    return []
  }
}
const allText = () => screenText().map((n) => n.text).join('\n')
async function waitText(re, ms = 20000) {
  const end = Date.now() + ms
  let t = ''
  while (Date.now() < end) {
    t = allText()
    if (re.test(t)) return t
    await sleep(700)
  }
  return t
}
async function tap(text) {
  const hits = screenText().filter((n) => n.text === text)
  if (hits.length === 0) throw new Error(`屏幕上找不到"${text}"`)
  const n = hits[hits.length - 1]
  sh(`input tap ${Math.round(n.x)} ${Math.round(n.y)}`)
  await sleep(1200)
}
const wslCount = (file) => {
  try {
    return readFileSync(file, 'utf8').split('\n').filter((l) => l.trim()).length
  } catch {
    return 0
  }
}
const winPath = (wsl) => infoPath.replace(/\/tmp\/[^/]+$/, '') + wsl

const results = []
/** D29：装错了测试包（示例包）。收尾之后以退出码 2 结束 */
let wrongPackage = null
function check(name, ok, detail = '') {
  results.push({ name, ok })
  console.log(`${ok ? '符合' : '不符'}  ${name}${detail ? '：' + detail : ''}`)
}

/** 在配对页输入配对码并点"配对"，返回之后页面上的文字 */
async function tryPair(code, expect) {
  const field = screenText().filter((n) => /EditText/.test(n.cls))[0]
  if (!field) throw new Error('找不到配对码输入框')
  sh(`input tap ${Math.round(field.x)} ${Math.round(field.y)}`)
  await sleep(600)
  sh('input keyevent KEYCODE_MOVE_END')
  for (let i = 0; i < 40; i++) sh('input keyevent KEYCODE_DEL')
  sh(`input text ${code}`)
  await sleep(600)
  sh('input keyevent 4')
  await sleep(600)
  await tap('配对')
  return waitText(expect, 30000)
}

try {
  try {
    adb(['uninstall', PKG])
  } catch {
    // 本来就没装
  }
  console.log(adb(['install', '-r', apk]).toString().trim().split('\n').pop())
  sh('svc wifi enable')
  sh('svc data enable')
  sh(`am start -n ${ACT}`)
  let t = await waitText(/配对这台手机/)

  // D29、S12：先确认装的是联网测试包。示例测试包打开就是示例数据，这里不该看到任何“示例”
  if (/示例/.test(t)) {
    // 抛出去，让下面的 finally 照常收尾（恢复网络、时钟、卸载等），收尾之后以退出码 2 结束
    throw new WrongPackage('屏幕上有“示例”：装的不是联网测试包（npm run build 之后 cap sync 再打的调试包）。')
  }
  writeFileSync(ctlPath, 'paircode')
  await sleep(2500)
  const i0 = info()
  const code = i0.pairing_code_live
  const audit = winPath(`${i0.state_dir}/audit.jsonl`)
  const n0 = wslCount(audit)

  // ---- T1、T2 信错了 CA ----
  t = await tryPair(code, /证书|联系不上/)
  check('T1 信错了 CA：提示证书没有通过校验，不说联系不上', /证书没有通过校验/.test(t) && !/联系不上/.test(t), (/(家里电脑的证书[^\n]*)/.exec(t) ?? [])[1] ?? t.replace(/\s+/g, ' ').slice(0, 120))
  check('T2 这次配对请求没有到达网关（审计日志没有多出行）', wslCount(audit) === n0, `${n0} → ${wslCount(audit)}`)
  check('T2b 还在配对页，没有进入内容', /配对这台手机/.test(allText()))

  // ---- T3 连不上 ----
  sh('svc wifi disable')
  sh('svc data disable')
  await sleep(3000)
  // 等的是新的提示：上一次的证书提示要被这一次的结果换掉
  t = await tryPair(code, /联系不上/)
  check('T3 断网：提示联系不上家里的电脑，不说证书', /联系不上家里的电脑/.test(t) && !/证书/.test(t), (/(联系不上[^\n]*)/.exec(t) ?? [])[1] ?? t.replace(/\s+/g, ' ').slice(0, 120))
} catch (e) {
  if (e instanceof WrongPackage) wrongPackage = e
  else check('脚本中途出错', false, String(e && e.message ? e.message : e))
} finally {
  try {
    sh('svc wifi enable')
    sh('svc data enable')
    sh(`am force-stop ${PKG}`)
    adb(['uninstall', PKG])
  } catch {
    // 收尾失败不影响结论
  }
}

if (wrongPackage) {
  console.error(wrongPackage.message)
  process.exit(2)
}
const bad = results.filter((r) => !r.ok)
console.log(bad.length === 0 ? `结果：${results.length} 项全部符合` : `结果：${results.length} 项里 ${bad.length} 项不符`)
process.exit(bad.length === 0 ? 0 : 1)
