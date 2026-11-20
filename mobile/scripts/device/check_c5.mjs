// C5 的新页面在模拟器上的核对：装在模拟器里的应用，经原生传输层和 TLS，连本机起的后端 B5 联调网关
// （带持仓比例版：gateway_harness.py 加 QM_E2E_HOLDINGS=1，假库、/dev/shm 临时目录）。只在模拟器上跑。
//
// 核对的内容：
//   P 配对之后同步到内容
//   K 今日 › 候选：有固定声明，行上不写“等权占位”；点第一只进个股详情，顶部固定声明，“什么能证明这是错的”各层都在
//   S 记分：记分牌有固定声明，档位空着并写原因，列出没有机器可读来源的对象
//   R 记录 › 对账：20 格（第二轮起没有复盘页）
//   H 持仓 › 我的持仓：设锁屏密码并输对之后显示持仓五列；窗口带 SECURE；vault 里多了 holdings.bin 且是密文
//   H2 电脑上的比例版没了（相当于电脑重启）：再同步之后按缺失显示原因
//   H3 进程活着、断网、时间拨快 25 小时：再显示时持仓内容消失，holdings.bin 删掉
// 任何一项不符，退出码为 1。D29：只在模拟器上跑（序列号以 emulator- 开头，ro.kernel.qemu 或 ro.boot.qemu 为 1），
// 用联网测试包；装的是示例测试包就退出码 2。结束时清掉锁屏密码、恢复自动对时和网络。
//
// 用法：
//   node scripts/device/check_c5.mjs --serial emulator-5554 --apk <调试包> \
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
// C12：这台网关有没有金额版（--amounts on：v2/app-amounts 加 QM_MOBILE_HOLDINGS_AMOUNTS=1；off：没有能力标记的旧网关）
const amountsOn = opt('--amounts') === 'on'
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
/** 点屏幕上文字等于 text（或以它开头）的那一项 */
async function tap(text, pick = 'last', prefix = false) {
  // C10 起有的按钮前面带图标（例如个股详情的返回），精确比较前先去掉首尾空白
  const hits = screenText().filter((n) => (prefix ? n.text.startsWith(text) : n.text.trim() === text))
  if (hits.length === 0) throw new Error(`屏幕上找不到"${text}"`)
  const n = pick === 'first' ? hits[0] : hits[hits.length - 1]
  sh(`input tap ${Math.round(n.x)} ${Math.round(n.y)}`)
  await sleep(1200)
}
/** 往下滑，直到这段文字出现在屏幕的上面六成里 */
async function scrollTo(re) {
  const h = Number((/(\d+)x(\d+)/.exec(sh('wm size')) ?? [])[2] ?? 2400)
  for (let i = 0; i < 14; i++) {
    const hit = screenText().filter((n) => re.test(n.text)).pop()
    if (hit && hit.y > 0 && hit.y < h * 0.6) return true // 不在屏幕里的元素 bounds 是全 0
    sh(`input swipe 540 ${Math.round(h * 0.7)} 540 ${Math.round(h * 0.35)} 300`)
    await sleep(700)
  }
  return false
}
function secureFlag() {
  const out = sh('dumpsys window windows')
  const i = out.indexOf(`${ACT}}:`)
  if (i < 0) return null
  const m = /\bfl=([^\n]*)/.exec(out.slice(i, i + 1500))
  return m ? /\bSECURE\b/.test(m[1]) : null
}
const vault = () => sh(`run-as ${PKG} sh -c 'ls files/vault 2>/dev/null'`).split(/\s+/).filter(Boolean).sort()
async function restart() {
  sh(`am force-stop ${PKG}`)
  await sleep(500)
  sh(`am start -n ${ACT}`)
  await sleep(3500)
}
/** 在"我"页点"现在同步"，等它同步完（按钮从"正在同步"变回"现在同步"） */
async function syncNowAndWait() {
  const audit = winPath(`${info().state_dir}/audit.jsonl`)
  const n0 = syncCount(audit)
  await tap('我')
  await tap('系统健康')
  await scrollTo(/^现在同步$/)
  await tap('现在同步')
  const end = Date.now() + 90000
  await sleep(1500)
  while (Date.now() < end) {
    const t = allText()
    // 网关那一侧要真的收到了这一次同步，按钮也要回到"现在同步"
    if (syncCount(audit) > n0 && /现在同步/.test(t) && !/正在同步/.test(t)) {
      await sleep(2000)
      return true
    }
    await sleep(1000)
  }
  return false
}
/** 网关审计日志里 sync/latest 的次数 */
function syncCount(file) {
  try {
    return readFileSync(file, 'utf8').split(/\r?\n/).filter((l) => l.includes('"sync/latest"')).length
  } catch {
    return 0
  }
}
const winPath = (wsl) => infoPath.replace(/\/tmp\/[^/]+$/, '') + wsl
function setClockOffset(ms) {
  adb(['root'])
  execFileSync(ADB, ['-s', serial, 'wait-for-device'])
  sh('settings put global auto_time 0')
  const t = new Date(Date.now() + ms)
  const p = (n) => String(n).padStart(2, '0')
  sh(`TZ=UTC date ${p(t.getUTCMonth() + 1)}${p(t.getUTCDate())}${p(t.getUTCHours())}${p(t.getUTCMinutes())}${t.getUTCFullYear()}.${p(t.getUTCSeconds())}`)
}
function restoreClock() {
  setClockOffset(0)
  sh('settings put global auto_time 1')
}

const results = []
/** D29：装错了测试包（示例包）。收尾之后以退出码 2 结束 */
let wrongPackage = null
function check(name, ok, detail = '') {
  results.push({ name, ok })
  console.log(`${ok ? '符合' : '不符'}  ${name}${detail ? '：' + detail : ''}`)
}

const PIN = '2580'
let pinSet = false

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

  // ---- P 配对 ----
  let t = await waitText(/配对这台手机/)

  // D29、S12：先确认装的是联网测试包。示例测试包打开就是示例数据，这里不该看到任何“示例”
  if (/示例/.test(t)) {
    // 抛出去，让下面的 finally 照常收尾（恢复网络、时钟、卸载等），收尾之后以退出码 2 结束
    throw new WrongPackage('屏幕上有“示例”：装的不是联网测试包（npm run build 之后 cap sync 再打的调试包）。')
  }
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
  t = await waitText(CONTENT, 30000)
  check('P1 配对后经原生 HTTPS 同步到内容', CONTENT.test(t))

  // ---- K 候选和个股详情 ----
  await tap('候选')
  t = await waitText(/盘前候选/, 8000)
  check('K1 候选页有固定声明', /没有任何前瞻证据/.test(t))
  t = allText()
  // 第二轮起“未经验证”只在候选页页头的 ⓘ 弹层里说一次，行上不再写；“等权占位”是界面禁词（规格 4.14.2）
  check('K2 候选行上不再写“等权占位”', !/等权占位/.test(t))
  // 第二轮起候选行不带“1. ”编号：点第一只写着代码的那一行
  {
    const row = screenText().find((n) => /\d{6}\.(SH|SZ|BJ)/.test(n.text) && n.y > 0)
    if (!row) throw new Error('候选页上找不到带代码的行')
    sh(`input tap ${Math.round(row.x)} ${Math.round(row.y)}`)
    await sleep(1500)
  }
  // 个股详情页上没有“个股详情”四个字（顶栏是返回按钮加股票名）；看小标题“为什么在名单上”
  t = await waitText(/为什么在名单上/, 8000)
  check('K3 点进个股详情，顶部有固定声明', /为什么在名单上/.test(t) && /没有任何前瞻证据/.test(t))
  check('K4 先显示"为什么在名单上"', /为什么在名单上/.test(t))
  await scrollTo(/什么能证明这是错的/)
  await scrollTo(/这只股票/)
  t = allText()
  // 第二轮起两层的标题是“系统层面”“这只股票”
  check('K5 "什么能证明这是错的"的各层都在', /系统层面/.test(t) && /这只股票/.test(t))
  // 返回：用系统返回键（D28：返回键先退出个股详情），顶栏返回按钮只有图标、读屏名“返回”
  sh('input keyevent 4')
  await sleep(1200)

  // ---- S 记分牌 ----
  await tap('记分')
  t = await waitText(/记分牌/, 8000)
  check('S1 记分牌有固定声明', /没有任何前瞻证据/.test(t))
  // 第二轮起档位、前瞻数都空着时合成一句“首个看点之前没有前瞻数。”（“空着：”是界面禁词）
  await scrollTo(/首个看点之前没有前瞻数/)
  t = allText()
  check('S2 档位空着并写原因', /首个看点之前没有前瞻数/.test(t))
  // P2-11 S-4：没有机器可读来源的对象收在“还有 N 个对象没有可读的结论”那一行点开的弹层里
  {
    await scrollTo(/^还有 \d+ 个对象没有可读的结论/)
    const row = screenText().filter((n) => /^还有 \d+ 个对象没有可读的结论/.test(n.text) && n.y > 0).pop()
    if (!row) throw new Error('记分牌上找不到“还有 N 个对象没有可读的结论”')
    sh(`input tap ${Math.round(row.x)} ${Math.round(row.y)}`)
    t = await waitText(/知道了/, 6000)
    const ok = screenText().filter((n) => n.text.trim() === '知道了').pop()
    check('S3 列出没有机器可读来源的对象（在弹层里）', /态势 v4/.test(t))
    if (ok) sh(`input tap ${Math.round(ok.x)} ${Math.round(ok.y)}`)
    else sh('input keyevent 4')
    await sleep(800)
  }

  // ---- R2 复盘：第二轮起导航里没有复盘页了（今日只剩 待办 / 候选），这一条去掉 ----
  await tap('今日')

  // ---- H 我的持仓（要设锁屏密码才能过解锁门） ----
  sh(`locksettings set-pin ${PIN}`)
  pinSet = true
  await restart()
  // D16（主控裁决补充三）：网关有金额时，今日页的总市值默认藏着（****），打开应用不用先确认是本人；
  // 点"眼睛"才算个人内容：这时要用锁屏密码确认，确认之后才显示；再点一次藏回去。
  await waitText(CONTENT, 30000)
  if (amountsOn) {
    const promptUp = () => /BiometricPrompt/.test(sh('dumpsys window | grep mCurrentFocus; true'))
    // 眼睛按钮的无障碍名在 text 或 content-desc 里（WebView 版本不同位置不同），两处都看
    const eyeButton = (label) => {
      try {
        sh('uiautomator dump /sdcard/qm_ui.xml >/dev/null 2>&1')
        const xml = sh('cat /sdcard/qm_ui.xml')
        sh('rm -f /sdcard/qm_ui.xml')
        let hit = null
        for (const m of xml.matchAll(/text="([^"]*)"[^>]*content-desc="([^"]*)"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"/g)) {
          if (m[1] === label || m[2] === label) hit = { x: (Number(m[3]) + Number(m[5])) / 2, y: (Number(m[4]) + Number(m[6])) / 2 }
        }
        return hit
      } catch {
        return null
      }
    }
    const SHOWN = /持仓总市值\s*[0-9][0-9,]*\.[0-9]{2}/
    // 隐藏时的 Money 是 <span aria-label="金额已隐藏">****</span>：WebView 交给无障碍树的是读屏标签"金额已隐藏"，
    // 不是 **** 这四个字符（模拟器上导出过界面核对，交接后预登记 8.2）。两种写法都认，都必须紧跟在"持仓总市值"后面
    const MASKED = /持仓总市值\s*(\*\*\*\*|金额已隐藏)/
    // 金额是读完缓存之后才知道的：先等"持仓总市值"这一行出来，再多等 8 秒，看确认框会不会自己跳出来
    t = await waitText(/持仓总市值/, 20000)
    let asked = false
    for (let i = 0; i < 8 && !asked; i++) {
      asked = promptUp()
      await sleep(1000)
    }
    t = allText()
    check('H0 网关有金额：今日页的总市值默认是 ****，打开应用不要求确认是本人', !asked && MASKED.test(t) && !SHOWN.test(t) && eyeButton('显示金额') !== null, asked ? '确认框自己跳出来了' : '')
    const eye = eyeButton('显示金额')
    if (!eye) throw new Error('今日页上找不到"显示金额"按钮')
    sh(`input tap ${Math.round(eye.x)} ${Math.round(eye.y)}`)
    for (let i = 0; i < 15 && !promptUp(); i++) await sleep(1000)
    const prompted = promptUp()
    await sleep(1000)
    if (prompted) {
      sh(`input text ${PIN}`)
      await sleep(500)
      sh('input keyevent 66')
    }
    t = await waitText(SHOWN, 15000)
    check('H0b 点眼睛之后要求确认是本人，确认之后才显示总市值', prompted && SHOWN.test(t))
    // 藏回去：后面几步会重开应用，留着"显示"的话每次打开都会先问
    const eye2 = eyeButton('隐藏金额')
    if (eye2) sh(`input tap ${Math.round(eye2.x)} ${Math.round(eye2.y)}`)
    await sleep(1500)
    t = allText()
    check('H0c 再点眼睛藏回去：又是 ****', MASKED.test(t) && !SHOWN.test(t) && eyeButton('显示金额') !== null)
  }
  await tap('持仓')
  await tap('我的持仓')
  await sleep(2500)
  // 金额那一步已经确认过（管 5 分钟）时不会再问；只有系统的确认框出来了才输密码
  if (!amountsOn || /确认是你本人|锁屏密码/.test(allText())) {
    sh(`input text ${PIN}`)
    await sleep(500)
    sh('input keyevent 66')
  }
  // P2-11 S-4：表头现在是“名称 / 市值 / 占比 / 浮动盈亏”；每行写“600000.SH 占 75.0% … 持有 11 天”
  t = await waitText(/600000\.SH/, 20000)
  check('H1 输对锁屏密码之后显示持仓：名称、代码、占比、持有天数', /名称/.test(t) && /600000\.SH/.test(t) && /占 \d/.test(t) && /持有 \d+ 天/.test(t))
  if (amountsOn) {
    // C12：新网关打开了金额版：比例版下面多一块金额（总市值、每行市值、成本、浮动盈亏），没有股数、本金
    t = await waitText(/总市值/, 8000)
    // P2-11 S-4：“成本口径”现在是页脚的“成本怎么算”
    check('H1b 金额版并上了：有总市值、市值、成本、浮动盈亏，没有股数和本金', /总市值/.test(t) && /浮动盈亏/.test(t) && /成本怎么算/.test(t) && !/股数|本金/.test(t))
  } else {
    // 旧网关（没有能力标记）：只显示比例，写一句没有金额；页面上没有金额数字的位置
    check('H1b 旧网关：只显示比例，写明没有金额；没有市值、成本、盈亏', /没有金额/.test(t) && !/总市值|市值|股数|成本|盈亏|本金/.test(t))
  }
  check('H1c 我的持仓页的窗口带 SECURE', secureFlag() === true)
  if (amountsOn) {
    // D19（主控裁决补充四）：持仓页点眼睛把金额藏起来，不解除禁截图。藏起来、核对、再点回来（后面几步要看金额）
    const eyeAt = (label) => screenText().filter((n) => n.text === label && n.y > 0).pop() ?? null
    await scrollTo(/^隐藏金额$/) // 金额块在比例版下面，可能要往下滑才在屏幕里
    let e = eyeAt('隐藏金额')
    if (e) sh(`input tap ${Math.round(e.x)} ${Math.round(e.y)}`)
    await sleep(1500)
    t = allText()
    // P2-11 S-4：“总市值（元）”和金额之间隔着眼睛按钮，金额在下一个节点：看按钮换成“显示金额”、并且出现“金额已隐藏”
    const hiddenNow = /金额已隐藏/.test(t) && eyeAt('显示金额') !== null && eyeAt('隐藏金额') === null
    check('H1g 持仓页点眼睛藏起金额：窗口仍带 SECURE（D19）', e !== null && hiddenNow && secureFlag() === true, e === null ? '找不到"隐藏金额"按钮' : hiddenNow ? '' : '点了眼睛，金额没有藏起来')
    e = eyeAt('显示金额')
    if (e) sh(`input tap ${Math.round(e.x)} ${Math.round(e.y)}`)
    await sleep(1500)
  }
  const v = vault()
  const plainHold = sh(`run-as ${PKG} sh -c 'cat files/vault/holdings.bin 2>/dev/null | grep -c -a 600000; true'`).trim()
  check('H1d vault 里多了 holdings.bin，是密文', v.includes('holdings.bin') && plainHold === '0', `${v.join(' ')}；明文命中 ${plainHold}`)
  if (amountsOn) {
    // C12：金额只进加密缓存：vault 里多了 amounts.bin，搜不到明文的字段名和版本号；别处（共享偏好、网页存储、缓存目录）搜不到金额版的字段名
    const plainAmt = sh(`run-as ${PKG} sh -c 'cat files/vault/amounts.bin 2>/dev/null | grep -c -a -e market_value -e ha-1 -e total_market_value; true'`).trim()
    check('H1e vault 里多了 amounts.bin，是密文', v.includes('amounts.bin') && plainAmt === '0', `${v.join(' ')}；明文命中 ${plainAmt}`)
    const elsewhere = sh(`run-as ${PKG} sh -c 'grep -r -l -a -e market_value -e total_market_value shared_prefs app_webview cache files 2>/dev/null | grep -v files/vault/; true'`).trim()
    check('H1f 金额版的字段名不在 vault 之外的任何文件里（网页存储、共享偏好、缓存）', elsewhere === '', elsewhere)
  } else {
    check('H1e 旧网关：vault 里没有 amounts.bin', !v.includes('amounts.bin'), v.join(' '))
  }

  // 决策 › 对账（对账不是个人层，不用再输密码；这时已经解锁过了，也无所谓）
  await tap('记录')
  await sleep(1500)
  await tap('对账')
  // 第二轮起汇总写成大字“N / 20”加“天按时”两段
  t = await waitText(/天按时/, 8000)
  // P2-11 S-4：“N / 20 天按时”拆成了三个节点：去掉空白和换行再匹配
  {
    const flat = t.replace(/\s+/g, '')
    check('R1 对账：最近 20 个交易日，汇总"N / 20 天按时"', /\d+\/20天按时/.test(flat), (/(\d+\/20天按时)/.exec(flat) ?? [])[1] ?? '')
  }

  // ---- H2 电脑上的比例版没了，再同步 ----
  writeFileSync(ctlPath, 'holdings_gone')
  await sleep(2000)
  check('H2a 同步做完', await syncNowAndWait())
  await tap('持仓')
  await tap('我的持仓')
  // P2-11 S-4：缺失时页面写“这部分内容暂时没有”（电脑写的原因在“查看电脑上的原话”里）
  t = await waitText(/这部分内容暂时没有/, 15000)
  check('H2 电脑上没有持仓（相当于重启后还没生成）：按缺失写原因', /这部分内容暂时没有/.test(t) && !/600000\.SH/.test(t))
  writeFileSync(ctlPath, 'holdings')
  await sleep(3000)
  check('H2c 再同步做完', await syncNowAndWait())
  await tap('持仓')
  await tap('我的持仓')
  t = await waitText(/600000\.SH/, 15000)
  check('H2b 重新生成之后再同步：又显示出来', /600000\.SH/.test(t))

  // ---- H3 进程活着，断网，时间拨快 25 小时 ----
  const pid0 = sh(`pidof ${PKG}; true`).trim()
  await tap('纸面')
  sh('svc wifi disable')
  sh('svc data disable')
  await sleep(1500)
  setClockOffset(25 * 3600 * 1000)
  await sleep(1500)
  await tap('我的持仓')
  await sleep(2500)
  // 解锁管 5 分钟；时间拨快之后要重新输密码
  if (/锁屏密码|指纹|确认/.test(allText())) {
    sh(`input text ${PIN}`)
    await sleep(500)
    sh('input keyevent 66')
  }
  t = await waitText(/超过 24 小时|缓存|没有持仓/, 20000)
  const pid1 = sh(`pidof ${PKG}; true`).trim()
  check('H3a 进程没有重启', pid0 !== '' && pid0 === pid1, `${pid0} → ${pid1}`)
  check('H3b 过了 25 小时：持仓内容消失', !/600000\.SH/.test(t), t.replace(/\s+/g, ' ').slice(0, 160))
  await sleep(1500)
  check('H3c holdings.bin 已经删掉', !vault().includes('holdings.bin'), vault().join(' '))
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
