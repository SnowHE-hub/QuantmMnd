// 禁止截图的端到端核对，只在模拟器上跑。
//
// 做的事：装上（可选）并冷启动正式应用的调试包，逐页切换，每一页同时看两样：
//   1. 窗口属性里有没有 SECURE 标志（dumpsys window）；
//   2. 真的截一张屏，数非黑像素。
// 期望：
//   冷启动后窗口一出现就带 SECURE（默认开，不等网页来要求）；网页确认首页只有公开卡片之后才关掉；
//   今日页有个人持仓卡时、我的持仓、决策日志：带 SECURE，截屏全黑；
//   纸面、记分、我、只有公开卡片的今日页：不带 SECURE，截屏有内容。
// 后端 v1 的快照里没有个人持仓卡，所以用示例场景"含个人持仓卡"来验证今日页那一条。
// C12、D16：示例场景"含持仓金额"：今日页的总市值默认藏着（****，页面上没有金额），可以截图；点"眼睛"显示之后禁止截图；
//   再点一次藏回去，又可以截图。
// C11.1：从持仓行进入的个股详情，禁止截图保持开着。
// D19：同一个场景里的我的持仓，点眼睛把金额藏起来之后仍禁止截图（持仓页是个人页，眼睛不解除禁截图）。
// 任何一项不符，退出码为 1。
//
// 用法：node scripts/device/check_secure.mjs --serial emulator-5554 [--apk <app-client-debug-example.apk>]
// D29：要用“示例测试包”（scripts/device/build_example_apk.mjs 生成，文件名带 example，没有网关地址，打开就是示例模式），
// 只装模拟器：序列号以 emulator- 开头，并且 ro.kernel.qemu 或 ro.boot.qemu 是 1，不然拒绝运行。
// 开始核对之前先确认装的是示例测试包（我 › 设置 › 版本 最下面有“示例场景”），不是就退出码 2。
// 批次 3：底部标签是 今日、持仓、记录、记分、我；示例场景在 我 › 设置 › 版本 里。

import { execFileSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { assertApkKind, assertEmulator } from './emulator_guard.mjs'

const args = process.argv.slice(2)
const opt = (name) => {
  const i = args.indexOf(name)
  return i >= 0 ? args[i + 1] : undefined
}
const serial = opt('--serial')
const apk = opt('--apk')
const ADB = opt('--adb') ?? 'D:/Android/Sdk/platform-tools/adb.exe'
const PKG = 'app.qmm.client.dev'
const ACT = `${PKG}/app.qmm.client.MainActivity`

if (!existsSync(ADB)) {
  console.error(`找不到 adb：${ADB}`)
  process.exit(2)
}
// D29：只在模拟器上跑；只装示例测试包
assertEmulator(ADB, serial)
assertApkKind(apk, 'example')

const adb = (a, o = {}) => execFileSync(ADB, ['-s', serial, ...a], { maxBuffer: 64 * 1024 * 1024, env: { ...process.env, MSYS_NO_PATHCONV: '1' }, ...o })
const sh = (cmd) => adb(['shell', cmd]).toString('utf8')
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))


function secureFlag() {
  const out = sh('dumpsys window windows')
  const i = out.indexOf(`${ACT}}:`)
  if (i < 0) return null
  const m = /\bfl=([^\n]*)/.exec(out.slice(i, i + 1500))
  return m ? /\bSECURE\b/.test(m[1]) : null
}

function nonBlackRatio() {
  // 原始格式：宽、高、像素格式（各 4 字节，新系统多一个色彩空间字段），然后是 RGBA。
  const raw = adb(['exec-out', 'screencap'])
  const w = raw.readUInt32LE(0)
  const h = raw.readUInt32LE(4)
  const head = raw.length - w * h * 4
  let n = 0
  let lit = 0
  for (let p = head; p + 3 < raw.length; p += 4 * 7) {
    n += 1
    if (raw[p] + raw[p + 1] + raw[p + 2] > 24) lit += 1
  }
  return { w, h, ratio: lit / n }
}

function nodes() {
  try {
    sh('uiautomator dump /sdcard/qm_ui.xml >/dev/null 2>&1')
    const xml = sh('cat /sdcard/qm_ui.xml')
    sh('rm -f /sdcard/qm_ui.xml')
    const out = []
    for (const m of xml.matchAll(/text="([^"]*)"[^>]*content-desc="([^"]*)"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"/g)) {
      out.push({ text: m[1], desc: m[2], x: (Number(m[3]) + Number(m[5])) / 2, y: (Number(m[4]) + Number(m[6])) / 2 })
    }
    return out
  } catch {
    return []
  }
}

let size = null
async function tapText(text, fallback) {
  // P2-11 S-2：设置页的行按钮读屏名带右侧值（例如“版本 0.1.0”）：文字等于目标、或以“目标加一个空格”开头都算；读屏名同样
  const hit = nodes()
    .filter((n) => n.text === text || n.text.startsWith(text + ' ') || n.desc === text || n.desc.startsWith(text + ' '))
    .pop()
  if (hit) {
    sh(`input tap ${Math.round(hit.x)} ${Math.round(hit.y)}`)
  } else if (fallback) {
    if (!size) size = nonBlackRatio()
    sh(`input tap ${Math.round(size.w * fallback[0])} ${Math.round(size.h * fallback[1])}`)
  } else {
    throw new Error(`屏幕上找不到"${text}"`)
  }
  await sleep(1200)
}

// 底部五个标签的大致位置（界面树读不到时用）。批次 1 起的名字：今日、持仓、记录、记分、我
const TAB = { 今日: [0.1, 0.955], 持仓: [0.3, 0.955], 记录: [0.5, 0.955], 记分: [0.7, 0.955], 我: [0.9, 0.955] }
const tab = (name) => tapText(name, TAB[name])

const results = []
function check(name, wantSecure) {
  const flag = secureFlag()
  const shot = nonBlackRatio()
  const black = shot.ratio < 0.01
  const ok = flag === wantSecure && black === wantSecure
  results.push({ name, wantSecure, flag, nonBlack: Number(shot.ratio.toFixed(4)), ok })
  console.log(`${ok ? '符合' : '不符'}  ${name}：期望${wantSecure ? '禁止截图' : '可以截图'}；SECURE=${flag}；非黑像素 ${(shot.ratio * 100).toFixed(2)}%`)
}

if (apk) {
  if (!existsSync(apk)) {
    console.error(`找不到 APK：${apk}`)
    process.exit(2)
  }
  console.log(adb(['install', '-r', apk]).toString().trim().split('\n').pop())
}

// ---- 先确认装的是示例测试包：我 › 设置 › 版本 最下面有“示例场景”（联网包里没有示例模式，S12） ----
const openVersionPage = async () => {
  await tab('我')
  await tapText('设置')
  await tapText('版本')
  for (let i = 0; i < 6; i++) sh('input swipe 500 1800 500 500 120')
  await sleep(600)
}
sh(`am force-stop ${PKG}`)
await sleep(500)
adb(['shell', `am start -n ${ACT}`])
await sleep(4000)
await openVersionPage()
if (!nodes().some((n) => n.text.startsWith('示例场景'))) {
  console.error('我 › 设置 › 版本 里没有“示例场景”：装的不是示例测试包（用 scripts/device/build_example_apk.mjs 构建）。')
  sh(`am force-stop ${PKG}`)
  process.exit(2)
}

// ---- 冷启动：窗口一出现就要带 SECURE ----
sh(`am force-stop ${PKG}`)
await sleep(500)
// P2-11 S-3：在设备端循环细采样。一条 adb shell 里先启动，紧接着循环取本应用窗口的 fl= 那一行，每次之间输出分隔符；
// 从电脑这头一次次 adb 往返太慢，会错过最早的几帧。
// 期望：第一份采到窗口的样本就带 SECURE（首帧即带）；网页确认首页只有公开卡片之后才变成不带。
// 所以不带 SECURE 的样本只能出现在带 SECURE 的样本之后，不能出现在最前面。
const coldRaw = sh(
  `am start -n ${ACT} >/dev/null 2>&1; for i in $(seq 1 60); do dumpsys window windows | grep -A40 '${ACT}}:' | grep -m1 ' fl='; echo QM_SAMPLE_END; done`,
)
const samples = coldRaw
  .split('QM_SAMPLE_END')
  .map((b) => (/\bfl=/.test(b) ? /\bSECURE\b/.test(b.slice(b.indexOf('fl='))) : null))
  .filter((x) => x !== null)
const lead = samples.findIndex((x) => !x)
const leading = lead < 0 ? samples.length : lead
const coldOk = samples.length > 0 && samples[0] === true && leading >= 1
results.push({ name: '冷启动', wantSecure: true, samples: samples.length, leadingSecure: leading, ok: coldOk })
console.log(`${coldOk ? '符合' : '不符'}  冷启动：设备端采样 ${samples.length} 次，首帧${samples[0] === true ? '带' : '不带'} SECURE，最前面连续 ${leading} 次带（内容画出来之前就已经禁止截图）`)
await sleep(2500)

// ---- 逐页 ----
// 批次 3（3.3）：示例场景在 我 › 设置 › 版本 的最下面。换场景后整棵树重建，回到今日页
const pickScenario = async (label) => {
  await openVersionPage()
  await tapText(label)
}

check('今日页（正常场景，只有公开卡片）', false)
await tab('持仓')
check('持仓 › 纸面', false)
await tapText('我的持仓')
check('持仓 › 我的持仓', true)
// C11.1（主控对 Judge C11 S-8 的裁定）：从持仓行进入个股详情，"这只票在我的持仓里"本身是个人内容，禁止截图保持开着
await tapText('示例甲')
// 个股详情的顶栏左边是返回按钮（读屏名“返回”）；页面上不一定有“个股详情”四个字
if (!nodes().some((n) => n.desc === '返回' || n.text === '返回')) throw new Error('点了持仓行，没有进到个股详情（找不到返回按钮）')
check('我的持仓 › 从持仓行进入的个股详情', true)
await tab('记录')
check('记录 › 决策日志', true)
await tab('记分')
check('记分', false)
await tab('我')
check('我（系统健康）', false)

// 含个人持仓卡的示例场景：今日页要禁止截图；离开再回来仍然是
await pickScenario('含个人持仓卡')
check('今日页（含个人持仓卡）', true)
await tab('记分')
check('从含个人持仓卡的今日页切到记分', false)
await tab('今日')
check('回到今日页（含个人持仓卡）', true)

// C12、D16（主控裁决补充三）：含持仓金额的示例场景。今日页的总市值默认藏着（****），不算个人内容，可以截图；
// 点"眼睛"显示之后算个人内容，要禁止截图；再点一次藏回去，又可以截图
await pickScenario('含持仓金额')
// WebView 把按钮的无障碍名（aria-label）放在 text 或 content-desc 里，版本不同位置不同，两处都看
const eyeButton = (label) => nodes().filter((n) => n.desc === label || n.text === label).pop()
const shownOnScreen = () => /持仓总市值\s*[0-9][0-9,]*\.[0-9]{2}/.test(nodes().map((n) => n.text).join('\n'))
if (!eyeButton('显示金额') || shownOnScreen()) throw new Error('今日页的总市值默认不是藏着的（找不到"显示金额"按钮，或者屏幕上有金额）')
check('今日页（含持仓金额，总市值默认藏着）', false)
{
  const eye = eyeButton('显示金额')
  sh(`input tap ${Math.round(eye.x)} ${Math.round(eye.y)}`)
  await sleep(1500)
  if (!eyeButton('隐藏金额')) throw new Error('点了眼睛，总市值没有显示出来（找不到"隐藏金额"按钮）')
}
check('今日页（含持仓金额，点眼睛显示之后）', true)
{
  const eye = eyeButton('隐藏金额')
  sh(`input tap ${Math.round(eye.x)} ${Math.round(eye.y)}`)
  await sleep(1500)
  if (!eyeButton('显示金额')) throw new Error('再点眼睛，总市值没有藏回去')
}
check('今日页（含持仓金额，再点眼睛藏回去之后）', false)
// D19（主控裁决补充四）：持仓页是个人页，眼睛把金额藏起来不解除禁截图
await tab('持仓')
await tapText('我的持仓')
check('我的持仓（含持仓金额，显示着金额）', true)
{
  // 金额块在比例版下面：往下滑到"隐藏金额"按钮出现在屏幕里（不在屏幕里的元素 bounds 是全 0）
  let eye = null
  for (let i = 0; i < 8 && !eye; i++) {
    eye = nodes().filter((n) => (n.desc === '隐藏金额' || n.text === '隐藏金额') && n.y > 0).pop() ?? null
    if (!eye) {
      sh('input swipe 500 1600 500 900 300')
      await sleep(700)
    }
  }
  if (!eye) throw new Error('我的持仓页上找不到"隐藏金额"按钮')
  sh(`input tap ${Math.round(eye.x)} ${Math.round(eye.y)}`)
  await sleep(1500)
  if (!eyeButton('显示金额')) throw new Error('我的持仓页点了眼睛，金额没有藏起来')
}
check('我的持仓（含持仓金额，点眼睛藏起来之后）', true)
{
  const eye = eyeButton('显示金额')
  sh(`input tap ${Math.round(eye.x)} ${Math.round(eye.y)}`)
  await sleep(1200)
}

// 空场景：今日页没有任何卡
await pickScenario('空')
check('今日页（空场景）', false)

sh(`am force-stop ${PKG}`)
const bad = results.filter((r) => !r.ok)
console.log(bad.length === 0 ? `结果：${results.length} 项全部符合` : `结果：${bad.length} 项不符`)
process.exit(bad.length === 0 ? 0 : 1)
