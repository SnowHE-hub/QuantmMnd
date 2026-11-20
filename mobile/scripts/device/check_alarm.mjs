// 本地提醒和死人开关的端到端核对，只在模拟器上跑。
//
// 准备同 check_live.mjs：WSL 里起联调网关（带 TLS 和控制文件），用同一张测试 CA 和 -PqmGwHost=10.0.2.2 构建调试包。
//
// 这个脚本连日期一起拨（Judge C11.1 复核 12.6 第 4 条）。原来只拨钟点，结果取决于跑的那一天：应用按"应有数据的日子"
// 的名单决定哪天提醒，模拟器当天不在名单里，提醒和死人开关按设计都不响。现在分两天做，日期只往后拨，拨日期的同时用
// 控制文件的 shift 把联调网关的时钟拨到同一时刻（配对、同步照常走 TLS 和签名；测试证书要在那两天有效）：
//   第一天：隔了周末之后的第一个交易日（周一）。不在"应有数据的日子"里，在"补提醒的日子"里。
//   第二天：它后面的第一个周二到周六。在"应有数据的日子"里。
// 每一天都先拨好日期和钟点、再同步，然后从应用存下的提醒设置里读出两份名单来核对，名单是空的就判不符：
// 名单为空时原生一侧按"每天都提醒"处理，那样下面几项会白白通过（2026-11-16 上午那一遍就是这样过的，见 README）。
// 钟点在一天里只往后拨到下一步之前不再打开应用：应用开着时把钟往回拨超过 1 分钟，它会把手上的快照当作不可信清掉。
//
// 核对的内容：
//   第一天（周一）
//   A 配对并同步之后，在"我 › 设置"里拨开“待决定提醒”（一拨就保存；钟点用缺省的 07:40 和 09:00）：系统里排上了两个闹钟
//   N1 两份名单都不是空的；今天不在"应有数据的日子"里，在"补提醒的日子"里
//   K 补提醒（主控裁决补充三 D15，只核对原生一侧）：把"那批数据的应到日（周六）同步到了、那天数出 2 条待决定"写进提醒设置，
//     杀掉进程，等提醒到点：通知写"今天有 2 条待决定，请打开查看"，VISIBILITY_PRIVATE、公开版本不带条数。
//     然后把闹钟的广播直接投给接收器：条数是 0（都决定了）不发；条数是应到日之前数的不发；应到日起没有同步到不发；
//     改回去再投一次，发（对照，说明前三次不是广播没送到）。
//   N 反向用例：今天不在"应有数据的日子"里、今天也没有同步到当天的数据。到死人开关时刻不发；把广播直接投给接收器仍然不发；
//     只把今天写进名单再投一次，发（对照：差别只在名单）。
//   第二天（周二到周六）
//   P 拨到名单里的日子，冷启动重新同步：今天在"应有数据的日子"里，闹钟还排着
//   B 数据不是今天的（合成数据的数据日是几天前）：把进程杀掉（不是"强行停止"），把钟点拨到提醒时刻前一分钟：
//     到点后提醒不发（C11 起提醒只在今天有待决定时才发）
//   C 再杀掉进程，把钟点拨到死人开关时刻前一分钟：到点后出现"系统可能缺席"那一句（死人开关照发）
//   D 同一天把钟点拨回死人开关时刻之前：不会再发第二次
//   G 今天有待决定（C11.1，只核对原生一侧）：把"今天的数据到了、今天数出 2 条待决定"写进提醒设置，杀掉进程，等提醒到点：
//     通知写"今天有 2 条待决定，请打开查看"，并且是 VISIBILITY_PRIVATE、带不含条数的公开版本。
//   E 重启模拟器：闹钟重新排上
//   F 在设置页里清空这台手机：闹钟取消
// K、G 两段和几次"直接投广播"只核对原生一侧：合成数据的数据日是几天前，应用自己不会报"今天的数据到了"，
// 所以把那几样直接写进提醒设置；网页一侧怎么数、怎么交给原生由单元测试核对（tests/live.test.tsx、tests/reminders.test.ts）。
// 通知权限用 pm grant 直接给（模拟器上省掉点系统弹窗这一步；真机上是设置页里点"允许通知"时系统来问）。
// 任何一项不符，退出码为 1。D29：只在模拟器上跑（序列号以 emulator- 开头，ro.kernel.qemu 或 ro.boot.qemu 为 1），
// 用联网测试包；装的是示例测试包就退出码 2。结束时把模拟器的钟和网关的钟都拨回来。
//
// 用法：
//   node scripts/device/check_alarm.mjs --serial emulator-5554 --apk <调试包> \
//     --info //wsl.localhost/Ubuntu/tmp/qm_e2e_info.json --ctl //wsl.localhost/Ubuntu/tmp/qm_e2e_ctl [--skip-reboot]
//     [--follow-date YYYY-MM-DD] [--due-date YYYY-MM-DD]    两天各用哪一天（缺省按上面的规则从模拟器当天往后找）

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
const skipReboot = args.includes('--skip-reboot')
const ADB = opt('--adb') ?? 'D:/Android/Sdk/platform-tools/adb.exe'
const PKG = 'app.qmm.client.dev'
const ACT = `${PKG}/app.qmm.client.MainActivity`
// C11 起提醒写条数：今天有 N 条待决定，请打开查看（只在今天有待决定时发）
const REMINDER = /今天有 \d+ 条待决定，请打开查看/
const DEADMAN = '系统可能缺席'
const PUBLIC = '有待决定事项'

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
    // P2-11 S-6：设置页短，滑不到屏幕上 60% 以内；在底部标签栏以上（不超过屏幕高的 82%）就算找到
    if (hit && hit.y > 0 && hit.y < h * 0.82) return
    sh(`input swipe 500 ${Math.round(h * 0.6)} 500 ${Math.round(h * (hit ? 0.45 : 0.3))} 300`)
    await sleep(800)
  }
  throw new Error(`滑到底也找不到"${text}"，或者它一直在屏幕最下面`)
}

// 批次 3：今日页有内容的标志。第二轮起没有“合并 N 条”这句；概览卡写“项待决定”，下面是“需要你决定”或“今天没有需要你做的事”，
// 数据不是今天的时候小标题写“MM-DD 的待决定（不是今天的）”或“MM-DD 没有待决定的事”
const CONTENT = /项待决定|需要你决定|今天没有需要你做的事|的待决定（不是今天的）|没有待决定的事/
const results = []
/** D29：装错了测试包（示例包）。收尾之后以退出码 2 结束 */
let wrongPackage = null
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

// ---- 时间：模拟器镜像允许 root。拨时间之前先关掉自动对时，结束时恢复。
const p2 = (n) => String(n).padStart(2, '0')
function root() {
  adb(['root'])
  execFileSync(ADB, ['-s', serial, 'wait-for-device'])
}
const deviceDate = () => sh('date +%Y-%m-%d').trim()
const deviceClock = () => sh('date +%H:%M:%S').trim()
const deviceMs = () => Number(sh('date +%s').trim()) * 1000
/**
 * 把联调网关的时钟拨到和模拟器一样（控制文件的 shift）。拨过日期之后还要配对、同步：签名的时间差超过 5 分钟网关不收。
 * 等信息文件里的 shift 变成这个数才返回（网关每半秒看一次控制文件）。
 */
async function syncGatewayClock() {
  const shift = Math.round((deviceMs() - Date.now()) / 1000)
  writeFileSync(ctlPath, `shift ${shift}`)
  for (let i = 0; i < 20; i++) {
    await sleep(500)
    try {
      if (Number(info().shift) === shift) return shift
    } catch {
      // 信息文件正在写
    }
  }
  throw new Error('联调网关没有照 shift 拨钟（控制文件没有被读走）')
}
/** 拨日期和钟点（模拟器本地时间），并把网关的钟跟上 */
async function setDeviceClock(date, hhmm, ss = '00') {
  root()
  sh('settings put global auto_time 0')
  const [y, m, d] = date.split('-')
  sh(`date ${m}${d}${hhmm.replace(':', '')}${y}.${ss}`)
  await sleep(1000)
  return syncGatewayClock()
}
/** 只拨钟点，日期不变 */
async function setLocalClock(hhmm, ss = '00') {
  return setDeviceClock(deviceDate(), hhmm, ss)
}
function restoreClock() {
  root()
  const t = new Date()
  sh(`TZ=UTC date ${p2(t.getUTCMonth() + 1)}${p2(t.getUTCDate())}${p2(t.getUTCHours())}${p2(t.getUTCMinutes())}${t.getUTCFullYear()}.${p2(t.getUTCSeconds())}`)
  sh('settings put global auto_time 1')
}

// ---- 日期：两天各用哪一天
const addDays = (date, n) => {
  const d = new Date(`${date}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}
const weekday = (date) => new Date(`${date}T00:00:00Z`).getUTCDay()
const WEEK = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']
const dayDiff = (a, b) => Math.round((Date.parse(`${a}T00:00:00Z`) - Date.parse(`${b}T00:00:00Z`)) / 86400000)
/** 从 from 起（含）第一个满足条件的日子 */
function firstDay(from, ok) {
  for (let i = 0; i < 14; i++) if (ok(weekday(addDays(from, i)))) return addDays(from, i)
  throw new Error('两周之内找不到合适的日子')
}

// ---- 提醒设置（shared_prefs/qm_alarm.xml）：读名单、改几样。改之前一定先杀掉进程：进程活着时设置在它的内存里，改文件不算数
const readPrefs = () => sh(`run-as ${PKG} sh -c 'cat shared_prefs/qm_alarm.xml 2>/dev/null; true'`)
const listOf = (xml, name) => {
  const m = new RegExp(`<string name="${name}">([^<]*)</string>`).exec(xml)
  return m && m[1] ? m[1].split(',') : []
}
/** 原生一侧的 QmAlarmLogic.isDue：名单为空算每天；今天在名单里算；今天晚于名单最后一天也算 */
const isDue = (today, dates) => dates.length === 0 || dates.includes(today) || today > dates.reduce((a, b) => (a > b ? a : b), '')
/** set：{ 名字: ['int'|'long'|'string', 值] }；remove：要删掉的名字 */
async function patchPrefs(set, remove = []) {
  await killProcess()
  let xml = readPrefs()
  for (const name of [...remove, ...Object.keys(set)]) {
    xml = xml.replace(new RegExp(`\\s*<(int|long|boolean) name="${name}" value="[^"]*" />`, 'g'), '').replace(new RegExp(`\\s*<string name="${name}">[^<]*</string>`, 'g'), '')
  }
  const lines = Object.entries(set).map(([name, [type, value]]) => (type === 'string' ? `    <string name="${name}">${value}</string>` : `    <${type} name="${name}" value="${value}" />`))
  xml = xml.replace('</map>', `${lines.length > 0 ? '\n' + lines.join('\n') : ''}\n</map>`)
  execFileSync(ADB, ['-s', serial, 'shell', `run-as ${PKG} sh -c 'cat > shared_prefs/qm_alarm.xml'`], { input: xml, env })
  return readPrefs()
}
/** 把闹钟的广播直接投给接收器（接收器不对外，要 root）。返回投完之后这一类的通知在不在 */
async function deliver(kind, text) {
  root()
  const out = sh(`am broadcast -n ${PKG}/app.qmm.client.QmAlarmReceiver -a app.qmm.client.QM_ALARM --es kind ${kind}`)
  if (!/Broadcast completed/.test(out)) throw new Error(`广播没有投出去：${out.trim().slice(0, 120)}`)
  await sleep(4000)
  return posted(text)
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
  // ---- 定下两天 ----
  root()
  const realToday = deviceDate()
  const followDate = opt('--follow-date') ?? firstDay(realToday, (w) => w === 1)
  const dueDate = opt('--due-date') ?? firstDay(addDays(followDate, 1), (w) => w >= 2 && w <= 6)
  for (const d of [followDate, dueDate]) if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) throw new Error(`日期写法不对：${d}`)
  if (followDate < realToday || dueDate <= followDate) throw new Error(`日期只往后拨：今天 ${realToday}，第一天 ${followDate}，第二天 ${dueDate}`)
  console.log(`模拟器今天 ${realToday}（${WEEK[weekday(realToday)]}）。第一天用 ${followDate}（${WEEK[weekday(followDate)]}），第二天用 ${dueDate}（${WEEK[weekday(dueDate)]}）`)

  try {
    adb(['uninstall', PKG])
  } catch {
    // 本来就没装
  }
  console.log(adb(['install', '-r', apk]).toString().trim().split('\n').pop())
  sh(`pm grant ${PKG} android.permission.POST_NOTIFICATIONS`)

  // ================================================================= 第一天：不在"应有数据的日子"里，在"补提醒的日子"里
  // 先拨好日期和钟点（网关的钟跟上），再配对、同步：这样应用算名单、记同步时刻用的都是这一天
  await setDeviceClock(followDate, '07:30')
  sh(`am start -n ${ACT}`)

  // ---- 配对 ----
  let t = await waitText(/配对这台手机/)

  // D29、S12：先确认装的是联网测试包。示例测试包打开就是示例数据，这里不该看到任何“示例”
  if (/示例/.test(t)) {
    // 抛出去，让下面的 finally 照常收尾（恢复网络、时钟、卸载等），收尾之后以退出码 2 结束
    throw new WrongPackage('屏幕上有“示例”：装的不是联网测试包（npm run build 之后 cap sync 再打的调试包）。')
  }
  writeFileSync(ctlPath, 'paircode')
  await sleep(2500)
  const code = info().pairing_code_live
  let field
  for (let i = 0; i < 10 && !field; i++) {
    field = screenText().filter((n) => /EditText/.test(n.cls))[0]
    if (!field) await sleep(1000)
  }
  if (!field) throw new Error('找不到配对码输入框')
  sh(`input tap ${Math.round(field.x)} ${Math.round(field.y)}`)
  await sleep(600)
  sh(`input text ${code}`)
  await sleep(600)
  sh('input keyevent 4')
  await sleep(600)
  await tap('配对')
  t = await waitText(CONTENT, 30000)
  check('准备：配对并同步到内容', CONTENT.test(t), `模拟器 ${deviceDate()} ${deviceClock()}`)
  check('准备：还没打开提醒时系统里没有这个应用的闹钟', alarms() === 0, `${alarms()} 个`)

  // ---- A 打开提醒 ----
  // 钟点往后拨到提醒时刻之前，这样保存时排上的就是今天的 07:40 和 09:00
  await setLocalClock('07:36')
  await sleep(1500)
  await openSettings()
  // 批次 3（3.3）：设置页第一组“提醒”：待决定提醒（开关）、提醒时间、没收到数据时提醒我。开关一拨就保存，没有“保存”按钮，
  // 保存成功不出提示（规格 4.10）；“死人开关”是界面禁词，页面上叫“没收到数据时提醒我”
  t = await waitText(/待决定提醒/, 10000)
  check('A1 设置页里有待决定提醒和“没收到数据时提醒我”', /待决定提醒/.test(t) && /没收到数据时提醒我/.test(t))
  // P2-11 S-6：模拟器上开关是 android.widget.ToggleButton（文字“待决定提醒 今天有待决定的事才提醒”）
  const box = screenText().filter((n) => /CheckBox|Switch|ToggleButton/.test(n.cls))[0]
  if (!box) throw new Error('找不到“待决定提醒”的开关')
  sh(`input tap ${Math.round(box.x)} ${Math.round(box.y)}`)
  await sleep(2500)
  t = allText()
  check('A2 拨开开关就保存了：没有“没有保存成功”，也没有“系统没有允许通知”的提示', !/没有保存成功/.test(t) && !/系统没有允许通知/.test(t))
  check('A3 系统里排上了两个闹钟', alarms() >= 2, `${alarms()} 处`)

  // ---- N1 名单 ----
  let prefs = readPrefs()
  const dates1 = listOf(prefs, 'dates')
  const follow1 = listOf(prefs, 'followups')
  const anchor = (follow1.find((x) => x.startsWith(`${followDate}:`)) ?? '').slice(11)
  check(
    'N1 两份名单都不是空的；今天不在"应有数据的日子"里（今天不该响死人开关）',
    deviceDate() === followDate && dates1.length > 0 && follow1.length > 0 && !isDue(followDate, dates1),
    `今天 ${deviceDate()}；应有数据的日子 ${dates1.length} 个（${dates1.slice(0, 4).join('、')}…）；补提醒的日子 ${follow1.length} 个`,
  )
  check('K0 今天在"补提醒的日子"里，带着那批数据的应到日', /^\d{4}-\d{2}-\d{2}$/.test(anchor) && anchor < followDate, anchor ? `${followDate} 对应应到日 ${anchor}（${WEEK[weekday(anchor)]}）` : `名单开头：${follow1.slice(0, 3).join('、')}`)
  if (!anchor) throw new Error(`${followDate} 不在补提醒的名单里（可能是节假日）：用 --follow-date 换一天`)

  // ---- K 补提醒（D15）：周五的待决定项，下一个交易日早上还没决定完 ----
  // 应到日那天的同一个钟点：在应到日零点之后，在今天零点之前
  const anchorMs = deviceMs() - dayDiff(followDate, anchor) * 86400000
  const beforeAnchorMs = anchorMs - 24 * 3600 * 1000
  const GOOD = { pending_n: ['int', 2], pending_ms: ['long', anchorMs], last_fresh_ms: ['long', anchorMs] }
  clearNotifications()
  prefs = await patchPrefs(GOOD, ['fired_reminder'])
  check('K1 提醒设置里写上了"应到日那天同步到了、那天数出 2 条待决定"', /name="pending_n" value="2"/.test(prefs) && prefs.includes(`name="pending_ms" value="${anchorMs}"`) && prefs.includes(`name="last_fresh_ms" value="${anchorMs}"`) && listOf(prefs, 'followups').length === follow1.length)
  await setLocalClock('07:39', '20')
  const gotK = await waitPosted(REMINDER, 6 * 60 * 1000)
  const noteK = mineNotes().find((x) => REMINDER.test(x)) ?? ''
  check('K2 下一个交易日早上还有 2 条没决定：到点再提醒一次，还是"今天有 2 条待决定，请打开查看"', gotK && noteK.includes('今天有 2 条待决定'), `模拟器 ${deviceDate()} ${deviceClock()}`)
  check('K3 这条通知是 VISIBILITY_PRIVATE，公开版本只写"有待决定事项"；这时没有死人开关那一句', /vis=PRIVATE/.test(noteK) && noteK.includes(PUBLIC) && !posted(DEADMAN), noteK ? '' : '没有找到这条通知')
  // 下面几次把广播直接投给接收器（不等闹钟）：每次先清通知、去掉"今天发过"的标记
  clearNotifications()
  await patchPrefs({ ...GOOD, pending_n: ['int', 0] }, ['fired_reminder'])
  check('K4 都决定了（0 条）：不再提醒', !(await deliver('reminder', REMINDER)))
  await patchPrefs({ ...GOOD, pending_ms: ['long', beforeAnchorMs] }, ['fired_reminder'])
  check('K5 条数是应到日之前数的（上一批的）：不提醒', !(await deliver('reminder', REMINDER)))
  await patchPrefs({ ...GOOD, last_fresh_ms: ['long', beforeAnchorMs] }, ['fired_reminder'])
  check('K6 应到日起没有同步到那批数据：不提醒', !(await deliver('reminder', REMINDER)))
  await patchPrefs(GOOD, ['fired_reminder'])
  check('K7 对照：改回"2 条、应到日数的、同步到了"再投一次：发', await deliver('reminder', REMINDER))
  clearNotifications()

  // ---- N 反向用例：名单里没有今天，死人开关不响 ----
  const deadBefore = await killProcess()
  check('N2 进程已经杀掉，闹钟还在', deadBefore && alarms() >= 2, `${alarms()} 处`)
  await setLocalClock('08:59', '20')
  // 等过 09:00 再多等两分半（不精确闹钟可能晚到）
  const gotN = await waitPosted(DEADMAN, 210 * 1000)
  prefs = readPrefs()
  check(
    'N3 名单里没有今天：到了死人开关时刻也不发（今天没有同步到当天的数据）',
    !gotN && !posted(DEADMAN) && deviceClock() >= '09:02:00' && !/fired_deadman/.test(prefs) && Number((/name="last_fresh_ms" value="(\d+)"/.exec(prefs) ?? [])[1] ?? 0) < deviceMs() - 9 * 3600 * 1000,
    `模拟器 ${deviceDate()} ${deviceClock()}`,
  )
  check('N4 把死人开关的广播直接投给接收器：仍然不发', !(await deliver('deadman', DEADMAN)) && !/fired_deadman/.test(readPrefs()))
  // 对照：只把今天写进名单，别的都不动，再投一次
  await patchPrefs({ dates: ['string', [...dates1, followDate].sort().join(',')] }, ['fired_deadman'])
  const gotCtl = await deliver('deadman', DEADMAN)
  check('N5 对照：只把今天写进名单再投一次：发"系统可能缺席"（差别只在名单）', gotCtl && /fired_deadman">/.test(readPrefs()))
  // 名单改回去，通知清掉
  await patchPrefs({ dates: ['string', dates1.join(',')] }, ['fired_deadman'])
  clearNotifications()

  // ================================================================= 第二天：在"应有数据的日子"里
  await killProcess()
  await setDeviceClock(dueDate, '07:30')
  sh(`am start -n ${ACT}`)
  t = await waitText(CONTENT, 40000)
  await sleep(4000)
  prefs = readPrefs()
  const dates2 = listOf(prefs, 'dates')
  check('P1 拨到第二天，冷启动之后同步到内容', CONTENT.test(t) && deviceDate() === dueDate, `模拟器 ${deviceDate()} ${deviceClock()}`)
  check('P2 名单不是空的，今天在"应有数据的日子"里，不在"补提醒的日子"里', dates2.length > 0 && dates2.includes(dueDate) && !listOf(prefs, 'followups').some((x) => x.startsWith(`${dueDate}:`)), `应有数据的日子 ${dates2.length} 个（${dates2.slice(0, 4).join('、')}…）`)
  check('P3 提醒还开着，两个闹钟还排着', /name="enabled" value="true"/.test(prefs) && alarms() >= 2, `${alarms()} 处`)

  // ---- B 数据不是今天的：提醒不发 ----
  clearNotifications()
  const dead1 = await killProcess()
  check('B1 进程已经杀掉', dead1, pid() || '没有进程')
  check('B2 进程杀掉之后闹钟还在', alarms() >= 2, `${alarms()} 处`)
  await setLocalClock('07:39', '20')
  // 等过了 07:40 再多等一会儿（不精确闹钟可能晚到）
  const got1 = await waitPosted(REMINDER, 4 * 60 * 1000)
  check('B3 数据不是今天的：到了提醒时刻也不发提醒', !got1 && mineNotes().length === 0, `模拟器 ${deviceDate()} ${deviceClock()}，挂着 ${mineNotes().length} 条`)
  check('B4 这时死人开关那一句也还没有出现', !posted(DEADMAN))

  // ---- C 死人开关 ----
  await killProcess()
  await setLocalClock('08:59', '20')
  const got2 = await waitPosted(DEADMAN, 6 * 60 * 1000)
  check('C1 今天在名单里、到死人开关时刻还没有同步到当天的数据：出现"系统可能缺席"那一句', got2 && listOf(readPrefs(), 'dates').includes(deviceDate()), `模拟器 ${deviceDate()} ${deviceClock()}`)
  const dm = mineNotes()
  check('C2 死人开关的通知只有一条，里面没有数字，并且是 VISIBILITY_PRIVATE', dm.length === 1 && !/android\.(title|text)=[^\n]*[0-9]/.test(dm[0] ?? '') && /vis=PRIVATE/.test(dm[0] ?? ''), `${dm.length} 条`)

  // ---- D 同一天不发第二次 ----
  // 通知还挂着，所以看两样：那条通知的发出时刻没有变；设置里"今天已经发过"的日期还是今天
  const whenOf = () => {
    const all = mineNotes().flatMap((x) => [...x.matchAll(/\bwhen=(\d+)/g)].map((m) => m[1])).sort()
    return all.length > 0 ? all.join(',') : null
  }
  const when1 = whenOf()
  const firedBefore = (/fired_deadman">([^<]*)</.exec(readPrefs()) ?? [])[1]
  await setLocalClock('08:59', '30')
  await sleep(100 * 1000)
  const when2 = whenOf()
  check('D1 同一天把时间拨回死人开关时刻之前再等到点：不发第二次', when1 !== null && when1 === when2 && firedBefore === deviceDate(), `通知时刻 ${when1} → ${when2}，已发日期 ${firedBefore}`)

  // ---- G 今天有待决定：提醒写条数，锁屏只显示公开版本 ----
  // 合成数据的数据日是几天前，应用自己不会报"今天的数据到了"。所以这一段只核对原生一侧：把"今天的数据到了、今天数出 2 条待决定"
  // 写进提醒设置（网页一侧怎么数、怎么交给原生，由单元测试核对：tests/c11.test.tsx、tests/live.test.tsx），杀掉进程，等提醒到点。
  {
    clearNotifications()
    await setLocalClock('07:36')
    await sleep(1500)
    const nowMs = deviceMs()
    const back = await patchPrefs({ pending_n: ['int', 2], pending_ms: ['long', nowMs], last_fresh_ms: ['long', nowMs] }, ['fired_reminder'])
    check('G1 提醒设置里写上了"今天的数据到了、今天数出 2 条待决定"；今天在名单里', /name="pending_n" value="2"/.test(back) && back.includes(`value="${nowMs}"`) && listOf(back, 'dates').includes(deviceDate()))
    await setLocalClock('07:39', '20')
    const got3 = await waitPosted(REMINDER, 6 * 60 * 1000)
    const note = mineNotes().find((x) => REMINDER.test(x)) ?? ''
    check('G2 今天有待决定：到点出现"今天有 2 条待决定，请打开查看"', got3 && note.includes('今天有 2 条待决定'), `模拟器 ${deviceDate()} ${deviceClock()}`)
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

  // ---- F 清空这台手机 ----
  restoreClock()
  await sleep(1000)
  await openSettings()
  // 批次 3（3.3）：“清空这台手机”是设置页“这台手机”组里的一行，点开是底部弹层；弹层标题和确认按钮都写“清空这台手机”，
  // 按钮在最下面（取最后一个）
  await scrollTo('清空这台手机')
  await tap('清空这台手机')
  await sleep(800)
  await tap('清空这台手机', 'last')
  t = await waitText(/配对这台手机/, 15000)
  check('F1 清空这台手机之后回到配对页，并写明已经清空', /配对这台手机/.test(t) && /已经清空/.test(t))
  check('F2 闹钟取消了', alarms() === 0, `${alarms()} 处`)
  const vault = sh(`run-as ${PKG} sh -c 'ls files/vault 2>/dev/null'`).split(/\s+/).filter(Boolean)
  check('F3 vault 目录清空', vault.length === 0, vault.join(' ') || '空')
  const left = sh(`run-as ${PKG} sh -c 'cat shared_prefs/qm_alarm.xml 2>/dev/null; true'`)
  check('F4 提醒设置清掉了（钟点、两份名单都没有了）', !/minute_reminder|enabled|name="dates"|name="followups"/.test(left))
} catch (e) {
  if (e instanceof WrongPackage) wrongPackage = e
  else check('脚本中途出错', false, String(e && e.message ? e.message : e))
} finally {
  try {
    restoreClock()
    writeFileSync(ctlPath, 'shift 0')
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
