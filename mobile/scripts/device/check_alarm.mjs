// 本地提醒和死人开关的端到端核对，只在模拟器上跑。
//
// 准备同 check_live.mjs：WSL 里起联调网关（带 TLS 和控制文件），用同一张测试 CA 和 -PqmGwHost=10.0.2.2 构建调试包。
//
// 核对的内容：
//   A 配对并同步之后，在"我 › 设置"里打开本地提醒并保存（钟点用缺省的 07:40 和 09:00）：系统里排上了两个闹钟
//   B 数据不是今天的（合成数据的数据日是几天前）：把进程杀掉（不是"强行停止"），把模拟器的时间拨到提醒时刻前一分钟：
//     到点后提醒不发（C11 起提醒只在今天有待决定时才发）
//   C 再杀掉进程，把时间拨到死人开关时刻前一分钟：到点后出现"系统可能缺席"那一句（死人开关照发）
//   D 同一天把时间拨回死人开关时刻之前：不会再发第二次
//   G 今天有待决定（C11.1，只核对原生一侧）：把"今天的数据到了、今天数出 2 条待决定"写进提醒设置，杀掉进程，等提醒到点：
//     通知写"今天有 2 条待决定，请打开查看"，并且是 VISIBILITY_PRIVATE、带不含条数的公开版本。
//     （不走联网：把手机日期拨回数据应到的那天，测试证书还没生效，TLS 过不去）
//   E 重启模拟器：闹钟重新排上
//   F 在设置页里本机清空：闹钟取消
// 通知权限用 pm grant 直接给（模拟器上省掉点系统弹窗这一步；真机上是设置页里点"允许通知"时系统来问）。
// 任何一项不符，退出码为 1。只接受以 emulator- 开头的序列号，不对真机运行。
//
// 用法：
//   node scripts/device/check_alarm.mjs --serial emulator-5554 --apk <调试包> \
//     --info //wsl.localhost/Ubuntu/tmp/qm_e2e_info.json --ctl //wsl.localhost/Ubuntu/tmp/qm_e2e_ctl [--skip-reboot]

import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'

const args = process.argv.slice(2)
const opt = (n) => {
  const i = args.indexOf(n)
  return i >= 0 ? args[i + 1] : undefined
}
const serial = opt('--serial')
const apk = opt('--apk')
const infoPath = opt('--info')
const ctlPath = opt('--ctl')
const skipReboot = args.includes('--skip-reboot')
const ADB = opt('--adb') ?? 'D:/Android/Sdk/platform-tools/adb.exe'
const PKG = 'app.qmm.client.dev'
const ACT = `${PKG}/app.qmm.client.MainActivity`
// C11 起提醒写条数：今天有 N 条待决定，请打开查看（只在今天有待决定时发）
const REMINDER = /今天有 \d+ 条待决定，请打开查看/
const DEADMAN = '系统可能缺席'
const PUBLIC = '有待决定事项'

if (!serial || !serial.startsWith('emulator-')) {
  console.error('要用 --serial 指明一台模拟器（序列号以 emulator- 开头）。这个脚本不对真机运行。')
  process.exit(2)
}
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
const TABS = ['今日', '账本', '决策', '裁判', '我']
let screenH = 0
async function tap(text, pick = 'last') {
  // C11.1：页面里的按钮落在屏幕最下面（底部标签栏挡着的那一截）时，先往上滑一点再点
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
/** 往下滑，直到屏幕上出现这段文字 */
/** 往下滑，直到这段文字出现在屏幕的上面六成里（太靠下会被底部的标签栏挡住，点不到） */
async function scrollTo(text) {
  const h = Number((/(\d+)x(\d+)/.exec(sh('wm size')) ?? [])[2] ?? 2400)
  for (let i = 0; i < 14; i++) {
    const hit = screenText().filter((n) => n.text === text).pop()
    if (hit && hit.y < h * 0.6) return
    sh(`input swipe 500 ${Math.round(h * 0.6)} 500 ${Math.round(h * (hit ? 0.45 : 0.3))} 300`)
    await sleep(800)
  }
  throw new Error(`滑到底也找不到"${text}"，或者它一直在屏幕最下面`)
}

const results = []
function check(name, ok, detail = '') {
  results.push({ name, ok })
  console.log(`${ok ? '符合' : '不符'}  ${name}${detail ? '：' + detail : ''}`)
}

const pid = () => sh(`pidof ${PKG}; true`).trim()
/** 系统里属于这个应用的闹钟条数（dumpsys alarm 里带接收器动作名的行） */
// 只数还排着的：转储后半截的"Removal history""Top Alarms""Alarm Stats"里是已经取消或发过的，不算
const alarms = () => {
  const dump = sh('dumpsys alarm')
  const end = dump.indexOf('Removal history:')
  return ((end >= 0 ? dump.slice(0, end) : dump).match(/app\.qmm\.client\.QM_ALARM/g) ?? []).length
}
/** 现在挂着的通知里有没有这句话（文字或正则） */
const posted = (text) => {
  const d = sh('dumpsys notification --noredact')
  return typeof text === 'string' ? d.includes(text) : text.test(d)
}
/** 这个应用现在挂着的通知（每条一段转储） */
const mineNotes = () => sh('dumpsys notification --noredact').split('NotificationRecord(').filter((x) => x.includes(`pkg=${PKG}`) && !x.includes('tag=ranker_group'))
const clearNotifications = () => sh('service call notification 1 >/dev/null 2>&1; cmd notification snooze --for 1 x >/dev/null 2>&1; true')

/** 把进程杀掉但不是"强行停止"：强行停止会连闹钟一起取消，那是系统的规矩 */
async function killProcess() {
  sh('input keyevent 3') // 回到桌面
  await sleep(1500)
  sh(`am kill ${PKG}`)
  await sleep(1500)
  if (pid() !== '') {
    adb(['root'])
    execFileSync(ADB, ['-s', serial, 'wait-for-device'])
    sh(`kill -9 ${pid()}; true`)
    await sleep(1500)
  }
  return pid() === ''
}

// 时间：模拟器镜像允许 root。拨时间之前先关掉自动对时，结束时恢复。
function setLocalClock(hhmm, ss = '00') {
  adb(['root'])
  execFileSync(ADB, ['-s', serial, 'wait-for-device'])
  sh('settings put global auto_time 0')
  const md = sh('date +%m%d').trim()
  const y = sh('date +%Y').trim()
  sh(`date ${md}${hhmm.replace(':', '')}${y}.${ss}`)
}
function restoreClock() {
  adb(['root'])
  execFileSync(ADB, ['-s', serial, 'wait-for-device'])
  const t = new Date()
  const p = (n) => String(n).padStart(2, '0')
  sh(`TZ=UTC date ${p(t.getUTCMonth() + 1)}${p(t.getUTCDate())}${p(t.getUTCHours())}${p(t.getUTCMinutes())}${t.getUTCFullYear()}.${p(t.getUTCSeconds())}`)
  sh('settings put global auto_time 1')
}

async function waitPosted(text, ms) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    if (posted(text)) return true
    await sleep(3000)
  }
  return false
}

async function openSettings() {
  sh(`am start -n ${ACT}`)
  await waitText(/今日|配对这台手机/, 20000)
  await tap('我')
  await tap('设置')
}

try {
  try {
    adb(['uninstall', PKG])
  } catch {
    // 本来就没装
  }
  console.log(adb(['install', '-r', apk]).toString().trim().split('\n').pop())
  sh(`pm grant ${PKG} android.permission.POST_NOTIFICATIONS`)
  sh(`am start -n ${ACT}`)

  // ---- 配对 ----
  let t = await waitText(/配对这台手机/)
  writeFileSync(ctlPath, 'paircode')
  await sleep(2500)
  const code = info().pairing_code_live
  const field = screenText().filter((n) => /EditText/.test(n.cls))[0]
  if (!field) throw new Error('找不到配对码输入框')
  sh(`input tap ${Math.round(field.x)} ${Math.round(field.y)}`)
  await sleep(600)
  sh(`input text ${code}`)
  await sleep(600)
  sh('input keyevent 4')
  await sleep(600)
  await tap('配对')
  t = await waitText(/合并 \d+ 条/, 30000)
  check('准备：配对并同步到内容', /合并 \d+ 条/.test(t))
  check('准备：还没打开提醒时系统里没有这个应用的闹钟', alarms() === 0, `${alarms()} 个`)

  // ---- A 打开提醒 ----
  // 先把时间拨到提醒时刻之前，这样保存时排上的就是今天的 07:40 和 09:00
  setLocalClock('07:36')
  await sleep(1500)
  await openSettings()
  t = await waitText(/打开本地提醒/, 10000)
  check('A1 设置页里有本地提醒和死人开关', /打开本地提醒/.test(t) && /死人开关时刻/.test(t))
  const box = screenText().filter((n) => /CheckBox/.test(n.cls))[0]
  if (!box) throw new Error('找不到"打开本地提醒"的勾选框')
  sh(`input tap ${Math.round(box.x)} ${Math.round(box.y)}`)
  await sleep(800)
  await tap('保存')
  t = await waitText(/已保存/, 8000)
  check('A2 保存之后页面写"已保存"，没有"系统不允许发通知"的提示', /已保存。到点会发一条固定文案的通知/.test(t) && !/系统现在不允许/.test(t))
  check('A3 系统里排上了两个闹钟', alarms() >= 2, `${alarms()} 处`)

  // ---- B 数据不是今天的：提醒不发 ----
  clearNotifications()
  const dead1 = await killProcess()
  check('B1 进程已经杀掉', dead1, pid() || '没有进程')
  check('B2 进程杀掉之后闹钟还在', alarms() >= 2, `${alarms()} 处`)
  setLocalClock('07:39', '20')
  // 等过了 07:40 再多等一会儿（不精确闹钟可能晚到）
  const got1 = await waitPosted(REMINDER, 4 * 60 * 1000)
  check('B3 数据不是今天的：到了提醒时刻也不发提醒', !got1 && mineNotes().length === 0, `模拟器时间 ${sh('date +%H:%M:%S').trim()}，挂着 ${mineNotes().length} 条`)
  check('B4 这时死人开关那一句也还没有出现', !posted(DEADMAN))

  // ---- C 死人开关 ----
  await killProcess()
  setLocalClock('08:59', '20')
  const got2 = await waitPosted(DEADMAN, 6 * 60 * 1000)
  check('C1 到死人开关时刻、今天还没有同步到当天的数据：出现"系统可能缺席"那一句', got2, `模拟器时间 ${sh('date +%H:%M:%S').trim()}`)
  const dm = mineNotes()
  check('C2 死人开关的通知只有一条，里面没有数字，并且是 VISIBILITY_PRIVATE', dm.length === 1 && !/android\.(title|text)=[^\n]*[0-9]/.test(dm[0] ?? '') && /vis=PRIVATE/.test(dm[0] ?? ''), `${dm.length} 条`)

  // ---- D 同一天不发第二次 ----
  // 通知还挂着，所以看两样：那条通知的发出时刻没有变；设置里"今天已经发过"的日期还是今天
  const whenOf = () => {
    const all = mineNotes().flatMap((x) => [...x.matchAll(/\bwhen=(\d+)/g)].map((m) => m[1])).sort()
    return all.length > 0 ? all.join(',') : null
  }
  const when1 = whenOf()
  const firedBefore = (/fired_deadman">([^<]*)</.exec(sh(`run-as ${PKG} sh -c 'cat shared_prefs/qm_alarm.xml'`)) ?? [])[1]
  setLocalClock('08:59', '30')
  await sleep(100 * 1000)
  const when2 = whenOf()
  check('D1 同一天把时间拨回死人开关时刻之前再等到点：不发第二次', when1 !== null && when1 === when2 && firedBefore === sh('date +%Y-%m-%d').trim(), `通知时刻 ${when1} → ${when2}，已发日期 ${firedBefore}`)

  // ---- G 今天有待决定：提醒写条数，锁屏只显示公开版本 ----
  // 合成数据的数据日是几天前，测试 CA 的证书又是最近签的：把手机日期拨回数据应到的那天，TLS 就过不去（证书还没生效），
  // 同步不成。所以这一段只核对原生一侧：把"今天的数据到了、今天数出 2 条待决定"写进提醒设置（网页一侧怎么数、怎么交给原生，
  // 由单元测试核对：tests/c11.test.tsx、tests/live.test.tsx），杀掉进程，等提醒到点。
  {
    clearNotifications()
    setLocalClock('07:36')
    await sleep(1500)
    await killProcess()
    const nowMs = Number(sh('date +%s').trim()) * 1000
    const xml = sh(`run-as ${PKG} sh -c 'cat shared_prefs/qm_alarm.xml'`)
    const kept = xml
      .replace(/\s*<(int|long) name="(pending_n|pending_ms|last_fresh_ms)" value="[^"]*" \/>/g, '')
      .replace(/\s*<string name="fired_reminder">[^<]*<\/string>/g, '')
    const patched = kept.replace('</map>', `    <int name="pending_n" value="2" />\n    <long name="pending_ms" value="${nowMs}" />\n    <long name="last_fresh_ms" value="${nowMs}" />\n</map>`)
    execFileSync(ADB, ['-s', serial, 'shell', `run-as ${PKG} sh -c 'cat > shared_prefs/qm_alarm.xml'`], { input: patched, env })
    const back = sh(`run-as ${PKG} sh -c 'cat shared_prefs/qm_alarm.xml'`)
    check('G1 提醒设置里写上了"今天的数据到了、今天数出 2 条待决定"', /name="pending_n" value="2"/.test(back) && back.includes(`value="${nowMs}"`))
    setLocalClock('07:39', '20')
    const got3 = await waitPosted(REMINDER, 6 * 60 * 1000)
    const note = mineNotes().find((x) => REMINDER.test(x)) ?? ''
    check('G2 今天有待决定：到点出现"今天有 2 条待决定，请打开查看"', got3 && note.includes('今天有 2 条待决定'), `模拟器时间 ${sh('date +%H:%M:%S').trim()}`)
    check('G3 这条通知是 VISIBILITY_PRIVATE，锁屏上的公开版本只写"有待决定事项"、不带数字', /vis=PRIVATE/.test(note) && note.includes(PUBLIC), note ? '' : '没有找到这条通知')
  }

  // ---- E 重启 ----
  if (!skipReboot) {
    restoreClock()
    adb(['reboot'])
    execFileSync(ADB, ['-s', serial, 'wait-for-device'])
    for (let i = 0; i < 90; i++) {
      if (sh('getprop sys.boot_completed; true').trim() === '1') break
      await sleep(2000)
    }
    // 开机广播要过一阵才发到各个应用：最多等两分钟
    for (let i = 0; i < 40 && alarms() < 2; i++) await sleep(3000)
    check('E1 重启之后没有打开应用，闹钟已经重新排上', alarms() >= 2, `${alarms()} 处`)
    sh('input keyevent KEYCODE_WAKEUP')
    sh('wm dismiss-keyguard')
    await sleep(2000)
  }

  // ---- F 本机清空 ----
  restoreClock()
  await sleep(1000)
  await openSettings()
  await scrollTo('本机清空')
  await tap('本机清空')
  await scrollTo('清空这台手机')
  await tap('清空这台手机')
  t = await waitText(/配对这台手机/, 15000)
  check('F1 本机清空之后回到配对页，并写明已经清空', /配对这台手机/.test(t) && /已经清空/.test(t))
  check('F2 闹钟取消了', alarms() === 0, `${alarms()} 处`)
  const vault = sh(`run-as ${PKG} sh -c 'ls files/vault 2>/dev/null'`).split(/\s+/).filter(Boolean)
  check('F3 vault 目录清空', vault.length === 0, vault.join(' ') || '空')
  const prefs = sh(`run-as ${PKG} sh -c 'cat shared_prefs/qm_alarm.xml 2>/dev/null; true'`)
  check('F4 提醒设置清掉了', !/minute_reminder|enabled/.test(prefs))
} catch (e) {
  check('脚本中途出错', false, String(e && e.message ? e.message : e))
} finally {
  try {
    restoreClock()
    sh(`am force-stop ${PKG}`)
  } catch {
    // 收尾失败不影响结论
  }
}

const bad = results.filter((r) => !r.ok)
console.log(bad.length === 0 ? `结果：${results.length} 项全部符合` : `结果：${results.length} 项里 ${bad.length} 项不符`)
process.exit(bad.length === 0 ? 0 : 1)
