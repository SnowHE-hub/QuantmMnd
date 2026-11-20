// 联网模式的端到端核对，只在模拟器上跑：装在模拟器里的应用，经原生传输层和 TLS，连本机起的后端网关。
//
// 准备（见 mobile/README.md 第 3 节）：
//   1. WSL 里起联调网关，带 TLS 和控制文件（gateway_harness.py，证书是仓库之外的测试证书，SAN 里有 10.0.2.2）；
//   2. 用同一张测试 CA 和 -PqmGwHost=10.0.2.2 构建正式应用的调试包。
//
// 核对的内容：
//   A 配对页：窗口带 SECURE；输入一次性配对码之后进入内容页（走的是原生 HTTPS 和 Keystore 签名）
//   B 加密落地：vault 目录里有三份文件，内容是密文（搜不到明文关键字）
//   C 冷启动：断网后重开，不用重新配对，直接看到缓存，并标出离线
//   D 记录：过期快照上的卡点“补记”（第二轮之前叫“记为 late”），网关的临时账本里多出记录
//   E 解锁门：模拟器没有锁屏密码，我的持仓不显示并写明原因
//   F 时钟偏差：把模拟器时间拨快 20 分钟，页面提示手机时间与电脑相差过大
//   G0 缓存期限（进程一直活着）：不重启应用，断网并把时间拨快 25 小时，回到前台后内容消失、快照文件删掉
//   G 缓存期限（冷启动）：断网并把时间拨快 25 小时，缓存不再显示并提示
//   I 决策日志：读同步下来的真数据（不是示例）；设了锁屏密码并输对之后才显示
//   H 吊销：网关吊销设备后，应用回到配对页，vault 目录清空
// 任何一项不符，退出码为 1。D29：只在模拟器上跑（序列号以 emulator- 开头，ro.kernel.qemu 或 ro.boot.qemu 为 1），
// 用联网测试包（npm run build 之后 cap sync 再打的调试包）；装的是示例测试包就退出码 2。
//
// 用法：
//   node scripts/device/check_live.mjs --serial emulator-5554 --apk <调试包> \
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

// P2-11 S-5：顶部只画最重的一条横幅（规格 3.9、D30），被压住的提示在顶栏的“系统状态”弹层里。
// 打开弹层（点读屏名以“系统状态”开头的按钮，等“知道了”出现），读出全部文字，再点“知道了”关上
async function statusSheetText() {
  const btn = screenText().filter((n) => n.text.startsWith('系统状态')).pop()
  if (!btn) return ''
  for (let k = 0; k < 2; k++) {
    sh(`input tap ${Math.round(btn.x)} ${Math.round(btn.y)}`)
    for (let i = 0; i < 8; i++) {
      await sleep(600)
      const nodes = screenText()
      const ok = nodes.filter((n) => n.text.trim() === '知道了').pop()
      if (ok) {
        const text = nodes.map((n) => n.text).join('\n')
        sh(`input tap ${Math.round(ok.x)} ${Math.round(ok.y)}`)
        await sleep(800)
        return text
      }
    }
  }
  return ''
}
/** 先看页面上的横幅，没有再看系统状态弹层 */
async function bannerOrStatus(re, pageText) {
  if (re.test(pageText)) return pageText
  return statusSheetText()
}
// 批次 3：今日页有内容的标志。第二轮起没有“合并 N 条”这句；概览卡写“项待决定”，下面是“需要你决定”或“今天没有需要你做的事”，
// 数据不是今天的时候小标题写“MM-DD 的待决定（不是今天的）”或“MM-DD 没有待决定的事”
const CONTENT = /项待决定|需要你决定|今天没有需要你做的事|的待决定（不是今天的）|没有待决定的事/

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

// 批次 1 起的底部标签：今日、持仓、记录、记分、我
const TABS = ['今日', '持仓', '记录', '记分', '我']
let screenH = 0
async function tap(text, pick = 'last') {
  // C10 起有的按钮前面带图标，文字比较前先去掉首尾空白
  // C11.1：页面里的按钮如果落在屏幕最下面（底部标签栏挡着的那一截），先往上滑一点再点，免得点到标签栏
  if (!screenH) screenH = Number((/(\d+)x(\d+)/.exec(sh('wm size')) ?? [])[2] ?? 2400)
  for (let k = 0; ; k++) {
    const hits = screenText().filter((n) => n.text.trim() === text)
    if (hits.length === 0) throw new Error(`屏幕上找不到"${text}"`)
    const n = pick === 'first' ? hits[0] : hits[hits.length - 1]
    if (!TABS.includes(text) && (n.y > screenH * 0.82 || n.y <= 0) && k < 3) {
      sh(`input swipe 540 ${Math.round(screenH * 0.7)} 540 ${Math.round(screenH * 0.4)} 300`)
      await sleep(800)
      continue
    }
    sh(`input tap ${Math.round(n.x)} ${Math.round(n.y)}`)
    await sleep(1200)
    return
  }
}

function secureFlag() {
  const out = sh('dumpsys window windows')
  const i = out.indexOf(`${ACT}}:`)
  if (i < 0) return null
  const m = /\bfl=([^\n]*)/.exec(out.slice(i, i + 1500))
  return m ? /\bSECURE\b/.test(m[1]) : null
}

const vault = () => sh(`run-as ${PKG} sh -c 'ls files/vault 2>/dev/null'`).split(/\s+/).filter(Boolean).sort()
const wslCount = (file) => {
  try {
    return readFileSync(file, 'utf8').split('\n').filter((l) => l.trim()).length
  } catch {
    return 0
  }
}

const results = []
/** D29：装错了测试包（示例包）。收尾之后以退出码 2 结束 */
let wrongPackage = null
function check(name, ok, detail = '') {
  results.push({ name, ok })
  console.log(`${ok ? '符合' : '不符'}  ${name}${detail ? '：' + detail : ''}`)
}

async function restart() {
  sh(`am force-stop ${PKG}`)
  await sleep(500)
  sh(`am start -n ${ACT}`)
  await sleep(3500)
}

// 时间：模拟器镜像允许 root。拨时间之前先关掉自动对时，结束时恢复。
function setClockOffset(ms) {
  adb(['root'])
  execFileSync(ADB, ['-s', serial, 'wait-for-device'])
  sh('settings put global auto_time 0')
  const t = new Date(Date.now() + ms)
  const p = (n) => String(n).padStart(2, '0')
  const stamp = `${p(t.getUTCMonth() + 1)}${p(t.getUTCDate())}${p(t.getUTCHours())}${p(t.getUTCMinutes())}${t.getUTCFullYear()}.${p(t.getUTCSeconds())}`
  sh(`TZ=UTC date ${stamp}`)
}
function restoreClock() {
  setClockOffset(0)
  sh('settings put global auto_time 1')
}

// 只在模拟器上临时设的锁屏密码，用完清掉
const PIN = '2580'
let pinSet = false

// 网关状态目录在 WSL 里；从信息文件的路径拼出它在 Windows 侧的路径
const winPath = (wsl) => infoPath.replace(/\/tmp\/[^/]+$/, '') + wsl

try {
  // 装一份干净的
  try {
    adb(['uninstall', PKG])
  } catch {
    // 本来就没装
  }
  console.log(adb(['install', '-r', apk]).toString().trim().split('\n').pop())
  sh(`am start -n ${ACT}`)

  // ---- A 配对 ----
  let t = await waitText(/配对这台手机/)

  // D29、S12：先确认装的是联网测试包。示例测试包打开就是示例数据，这里不该看到任何“示例”
  if (/示例/.test(t)) {
    // 抛出去，让下面的 finally 照常收尾（恢复网络、时钟、卸载等），收尾之后以退出码 2 结束
    throw new WrongPackage('屏幕上有“示例”：装的不是联网测试包（npm run build 之后 cap sync 再打的调试包）。')
  }
  check('A1 第一次打开停在配对页', /配对这台手机/.test(t) && !/需要你决定/.test(t))
  check('A2 配对页的窗口带 SECURE', secureFlag() === true)
  // 配对码只有 10 分钟、只能用一次：每次跑之前让网关新生成一个
  writeFileSync(ctlPath, 'paircode')
  await sleep(2500)
  const code = info().pairing_code_live
  const field = screenText().filter((n) => /EditText/.test(n.cls))[0]
  if (!field) throw new Error('找不到配对码输入框')
  sh(`input tap ${Math.round(field.x)} ${Math.round(field.y)}`)
  await sleep(600)
  sh(`input text ${code}`)
  await sleep(600)
  sh('input keyevent 4') // 收起键盘
  await sleep(600)
  await tap('配对')
  t = await waitText(CONTENT, 30000)
  check('A3 配对后经原生 HTTPS 同步到内容', CONTENT.test(t), t.replace(/\s+/g, ' ').slice(0, 80))
  check('A4 屏幕上没有留下配对码', !t.includes(code))
  const i0 = info()
  const audit = winPath(`${i0.state_dir}/audit.jsonl`)
  const actions = winPath(`${i0.state_dir}/actions.jsonl`)
  check('A5 网关一侧记到了这台设备的请求', wslCount(audit) > 5, `审计日志 ${wslCount(audit)} 行`)
  check('A6 过期的快照显示为陈旧（合成数据的数据日是几天前）', /不是今天的/.test(t))

  // ---- B 加密落地 ----
  const v = vault()
  check('B1 vault 目录里有设备编号和快照两份文件', v.includes('device.bin') && v.includes('snapshot.bin'), v.join(' '))
  const plain = sh(`run-as ${PKG} sh -c 'cat files/vault/snapshot.bin | grep -c -a -e paper_orders -e decision_date; true'`).trim()
  const magic = sh(`run-as ${PKG} sh -c 'head -c 4 files/vault/snapshot.bin'`).trim()
  check('B2 快照文件是密文（搜不到明文关键字）', plain === '0' && magic === 'QMV1', `明文命中 ${plain}，文件头 ${magic}`)
  const devPlain = sh(`run-as ${PKG} sh -c 'cat files/vault/device.bin | grep -c -a deviceId; true'`).trim()
  check('B3 设备编号文件是密文', devPlain === '0')
  const anyCode = sh(`run-as ${PKG} sh -c 'grep -r -c -a ${code} files shared_prefs databases 2>/dev/null | grep -v ":0" | wc -l'`).trim()
  check('B4 应用私有目录里搜不到配对码', anyCode === '0')

  // ---- E 解锁门（放在前面做：模拟器没有锁屏密码） ----
  await tap('持仓')
  await tap('我的持仓')
  t = await waitText(/没有设置锁屏密码或指纹|诊断动作/, 8000)
  // 第二轮起页面上不再写“比例版”（禁词）；持仓内容的标志改看表头“诊断动作”
  check('E1 没有锁屏密码时，我的持仓不显示并写明原因', /没有设置锁屏密码或指纹/.test(t) && !/诊断动作/.test(t))
  check('E2 我的持仓页的窗口带 SECURE', secureFlag() === true)
  await tap('今日')

  // ---- D 记录 ----
  const before = wslCount(actions)
  // C10.1：卡片默认折叠；第二轮起已过截止的卡入口写“补记”（原来是“记为 late ›”），点开就是能用的三个按钮。
  // 第二轮起点了选项就直接提交，没有“现在提交”这一步
  await tap('补记', 'first')
  await tap('照做', 'first')
  t = await waitText(/已记录|没记上|待提交/, 20000)
  await sleep(1500)
  const after = wslCount(actions)
  check('D1 记录发到了网关，临时账本的旁注日志多了几行', after > before, `${before} → ${after}`)
  // 第二轮起不写“late”（禁词），补记的卡写“补记不计入主指标”，回执写“结果可见后”
  check('D2 页面显示已记录并标为补记', /已记录/.test(t) && /补记|结果可见后/.test(allText()))

  // ---- C 冷启动（断网） ----
  sh('svc wifi disable')
  sh('svc data disable')
  await sleep(1500)
  const n1 = wslCount(audit)
  await restart()
  t = await waitText(/联系不上家里的电脑|配对这台手机/, 15000)
  check('C1 断网后重开：不用重新配对', !/配对这台手机/.test(t))
  {
    // 离线提示可能被“数据不是今天的”压住，在系统状态弹层里（“离线：最后同步 …”）
    const where = await bannerOrStatus(/联系不上家里的电脑|离线/, t)
    check('C2 直接看到缓存，并标出离线（顶部横幅或系统状态弹层）', CONTENT.test(t) && /联系不上家里的电脑|离线/.test(where), where ? '' : '横幅和系统状态弹层里都没有')
  }
  check('C3 这次重开没有任何请求到达网关', wslCount(audit) === n1)
  sh('svc wifi enable')
  sh('svc data enable')
  await sleep(6000)

  // ---- F 时钟偏差 ----
  setClockOffset(20 * 60 * 1000)
  await restart()
  // D30 起两条同时成立时顶部是“手机时间不准”；之前的包里它在系统状态弹层里。两种都认
  t = await waitText(/手机时间不准|手机时间与电脑相差过大/, 12000)
  {
    const where = await bannerOrStatus(/手机时间不准|手机时间与电脑相差过大/, t)
    check('F1 手机时间拨快 20 分钟：提示手机时间不准（顶部横幅或系统状态弹层）', /手机时间不准|手机时间与电脑相差过大/.test(where), where ? '' : '横幅和系统状态弹层里都没有')
  }
  check('F2 这时没有清掉任何东西', vault().includes('snapshot.bin') && !/配对这台手机/.test(t))

  // ---- G0 缓存 24 小时：进程一直活着（Judge C3 的 BL-1） ----
  // 不重启应用：断网，把时间拨快 25 小时，按 HOME 再回到应用。进程号不变，内容必须消失，快照文件必须删掉。
  setClockOffset(0)
  await restart()
  t = await waitText(CONTENT, 30000)
  const pid0 = sh(`pidof ${PKG}; true`).trim()
  sh('svc wifi disable')
  sh('svc data disable')
  await sleep(1500)
  setClockOffset(25 * 3600 * 1000)
  sh('input keyevent 3')
  await sleep(1500)
  sh(`am start -n ${ACT}`)
  t = await waitText(/超过 24 小时/, 30000)
  const pid1 = sh(`pidof ${PKG}; true`).trim()
  check('G0a 进程没有重启（进程号不变）', pid0 !== '' && pid0 === pid1, `${pid0} → ${pid1}`)
  check('G0b 进程活着过了 25 小时：内容消失，提示缓存已清掉', /超过 24 小时/.test(t) && !CONTENT.test(t))
  check('G0c 快照文件已经删掉，设备编号还在', !vault().includes('snapshot.bin') && vault().includes('device.bin'), vault().join(' '))
  restoreClock()
  sh('svc wifi enable')
  sh('svc data enable')
  await sleep(12000)
  await restart()
  // 网络刚恢复时第一次同步可能还连不上：应用自己会隔一阵再试，这里多等一会儿
  t = await waitText(CONTENT, 75000)
  check('G0d 时间调回来、联上网之后重新同步到内容', CONTENT.test(t), CONTENT.test(t) ? '' : t.replace(/\s+/g, ' ').slice(0, 300))

  // ---- G 缓存 24 小时 ----
  // 断着网做：真实情形是手机离线超过一天。（联着网拨时间的话，网关会先以时钟不对拒绝，那是 F 核对的事）
  sh('svc wifi disable')
  sh('svc data disable')
  await sleep(1500)
  setClockOffset(25 * 3600 * 1000)
  await restart()
  t = await waitText(/超过 24 小时/, 20000)
  check('G1 时间拨快 25 小时：缓存不再显示，并提示已清掉', /超过 24 小时/.test(t) && !CONTENT.test(t))
  check('G2 快照文件已经删掉，设备编号还在', !vault().includes('snapshot.bin') && vault().includes('device.bin'))
  restoreClock()
  sh('svc wifi enable')
  sh('svc data enable')
  await sleep(6000)
  await restart()
  t = await waitText(CONTENT, 30000)
  check('G3 时间调回来之后重新同步到内容，不用重新配对', CONTENT.test(t) && !/配对这台手机/.test(t))

  // ---- I 决策日志读真数据；解锁门的通过路径（给模拟器设一个锁屏密码，结束时清掉） ----
  writeFileSync(ctlPath, 'export') // 让网关把刚才的记录导出进新的一份快照
  await sleep(4000)
  sh(`locksettings set-pin ${PIN}`)
  pinSet = true
  await restart()
  // D16 起今日页的总市值缺省藏着，打开不再弹确认框；万一弹了（例如本机记着"显示"）就先输密码（管 5 分钟），后面的决策日志不再问
  const promptUp = () => /BiometricPrompt/.test(sh('dumpsys window | grep mCurrentFocus; true'))
  for (let i = 0; i < 12 && !promptUp(); i++) await sleep(1000)
  if (promptUp()) {
    await sleep(1000)
    sh(`input text ${PIN}`)
    await sleep(500)
    sh('input keyevent 66')
  }
  await waitText(CONTENT, 30000)
  await tap('记录')
  await sleep(2500)
  if (promptUp()) {
    sh(`input text ${PIN}`)
    await sleep(500)
    sh('input keyevent 66')
  }
  // 第二轮起决策日志是按天的时间线：每天一行“N 条 · 按时”或“N 条 · M 条结果可见后”，没有记录的写“没有记录”。
  // 来源（“来源：…”）收进页脚的 ⓘ，不在页面上；二乘二表不再显示（W4）
  // P2-11 S-5：每天那一行在无障碍树里是读屏句“MM-DD 周X · 待决定 N · 已记录 N · 结果可见前 N · 结果可见后 N”；
  // 看得见的“N 条 · …”是 aria-hidden，读不到
  t = await waitText(/已记录 \d+|没有记录/, 20000)
  check('I1 设了锁屏密码并输对之后，决策日志显示出来', /已记录 \d+|没有记录/.test(t) && !/需要解锁|没有设置锁屏密码或指纹/.test(t), t.replace(/\s+/g, ' ').slice(0, 80))
  check('I2 决策日志没有示例数据的标记', !/示例/.test(t))
  check('I3 重新导出之后，刚才在手机上补记的那几条出现在决策日志里（结果可见后）', /已记录 [1-9]\d* · 结果可见前 \d+ · 结果可见后 [1-9]\d*/.test(t), (/(已记录 \d+ · 结果可见前 \d+ · 结果可见后 \d+)/.exec(t) ?? [])[1] ?? '')
  check('I4 决策日志页的窗口带 SECURE', secureFlag() === true)
  await tap('今日')
  sh(`locksettings clear --old ${PIN}`)
  pinSet = false

  // ---- H 吊销 ----
  writeFileSync(ctlPath, 'revoke')
  await sleep(2500)
  await restart()
  t = await waitText(/这台设备已被吊销|配对这台手机/, 20000)
  check('H0 被吊销后回到的配对页，窗口也带 SECURE（Judge C3）', secureFlag() === true)
  check('H1 吊销后回到配对页，并写明已清空', /配对这台手机/.test(t) && /已被吊销/.test(t) && !CONTENT.test(t))
  check('H2 vault 目录清空', vault().length === 0, vault().join(' ') || '空')
  await restart()
  t = await waitText(/配对这台手机/, 10000)
  check('H3 再重开仍是未配对，没有任何旧内容', /配对这台手机/.test(t) && !CONTENT.test(t))
} catch (e) {
  if (e instanceof WrongPackage) wrongPackage = e
  else check('脚本中途出错', false, String(e && e.message ? e.message : e))
} finally {
  try {
    if (pinSet) sh(`locksettings clear --old ${PIN}`)
    restoreClock()
    sh('svc wifi enable')
    sh('svc data enable')
    sh(`am force-stop ${PKG}`)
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
