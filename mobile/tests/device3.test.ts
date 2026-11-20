import { spawnSync } from 'node:child_process'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

// 批次 3：设备脚本按 D29 和新导航改过之后的静态检查（预登记第 6 节、第 24 节）。不需要模拟器；真跑留给 Judge 在模拟器上做。

const root = join(__dirname, '..')
const DEV = join(root, 'scripts', 'device')
const read = (p: string) => readFileSync(p, 'utf8')
const CHECKS = ['check_secure', 'check_c5', 'check_live', 'check_alarm', 'check_tls']
const script = (n: string) => read(join(DEV, `${n}.mjs`))

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n)
    return statSync(p).isDirectory() ? walk(p) : [p]
  })
}
const norm = (p: string) => p.replace(/\\/g, '/')
const SRC_FILES = walk(join(root, 'src')).filter((f) => /\.(ts|tsx)$/.test(f))
const SRC = SRC_FILES.filter((f) => !/\/src\/(fixtures|demo)\//.test(norm(f)))
  .map(read)
  .join('\n')
const FIXTURES = SRC_FILES.filter((f) => /\/src\/fixtures\//.test(norm(f)))
  .map(read)
  .join('\n')
/** 去掉行注释（脚本里的说明可以提旧名字） */
const code = (s: string) => s.replace(/^\s*\/\/.*$/gm, '').replace(/\s\/\/ .*$/gm, '')

describe('语法', () => {
  it('scripts/device 下每个 .mjs 都过 node --check', () => {
    const files = readdirSync(DEV).filter((f) => f.endsWith('.mjs'))
    expect(files.sort()).toEqual(['build_example_apk.mjs', 'build_probe_apk.mjs', 'check_alarm.mjs', 'check_c5.mjs', 'check_live.mjs', 'check_secure.mjs', 'check_tls.mjs', 'emulator_guard.mjs'])
    for (const f of files) {
      const r = spawnSync(process.execPath, ['--check', join(DEV, f)], { encoding: 'utf8' })
      expect([f, r.status, r.stderr]).toEqual([f, 0, ''])
    }
  })
})

describe('D29：只在模拟器上跑，分清两种测试包', () => {
  it('门槛：序列号、已连接、ro.kernel.qemu 或 ro.boot.qemu 为 1；不过就退出码 2', () => {
    const g = read(join(DEV, 'emulator_guard.mjs'))
    expect(g).toContain("serial.startsWith('emulator-')")
    expect(g).toContain("prop('ro.kernel.qemu')")
    expect(g).toContain("prop('ro.boot.qemu')")
    expect(g).toContain("if (kernel !== '1' && boot !== '1') refuse(")
    expect(g).toMatch(/function refuse\(msg\) \{\s*console\.error\(msg\)\s*process\.exit\(2\)/)
  })

  it('每个脚本在第一次安装、第一次启动应用之前过门槛', () => {
    for (const n of CHECKS) {
      const s = code(script(n))
      expect([n, s.includes("from './emulator_guard.mjs'")]).toEqual([n, true])
      const guard = s.indexOf('assertEmulator(ADB, serial)')
      const firstInstall = s.search(/'install'/)
      const firstStart = s.search(/am start/)
      expect([n, guard > 0, guard < firstInstall, guard < firstStart]).toEqual([n, true, true, true])
      // 原来只看序列号的那段去掉了，由门槛统一做
      expect([n, s.includes("console.error('要用 --serial 指明一台模拟器")]).toEqual([n, false])
    }
  })

  it('check_secure 只用示例测试包：文件名带 example，开始核对之前先确认版本页有“示例场景”', () => {
    const s = code(script('check_secure'))
    expect(s).toContain("assertApkKind(apk, 'example')")
    const confirm = s.indexOf("n.text.startsWith('示例场景')")
    expect(confirm).toBeGreaterThan(0)
    expect(confirm).toBeLessThan(s.indexOf("check('"))
  })

  it('其余脚本只用联网测试包：文件名不许带 example；看到“示例”就收尾后退出码 2', () => {
    for (const n of CHECKS.filter((x) => x !== 'check_secure')) {
      const s = code(script(n))
      expect([n, s.includes("assertApkKind(apk, 'live')")]).toEqual([n, true])
      const firstWait = s.indexOf('await waitText(/配对这台手机/)')
      const wrong = s.indexOf('if (/示例/.test(t)) {')
      expect([n, firstWait > 0, wrong > firstWait, wrong < s.indexOf('check(', firstWait)]).toEqual([n, true, true, true])
      expect([n, s.includes('throw new WrongPackage(')]).toEqual([n, true])
      expect([n, /if \(wrongPackage\) \{\s*console\.error\(wrongPackage\.message\)\s*process\.exit\(2\)/.test(s)]).toEqual([n, true])
    }
  })

  it('assertApkKind：拿错包时退出码 2', () => {
    const run = (apk: string, kind: string) =>
      spawnSync(process.execPath, ['--input-type=module', '-e', `import { assertApkKind } from ${JSON.stringify('file:///' + norm(join(DEV, 'emulator_guard.mjs')))}; assertApkKind(${JSON.stringify(apk)}, ${JSON.stringify(kind)}); console.log('过了')`], { encoding: 'utf8' })
    expect(run('a/app-client-debug.apk', 'example').status).toBe(2)
    expect(run('a/app-client-debug-example.apk', 'live').status).toBe(2)
    expect(run('a/app-client-debug-example.apk', 'example').stdout.trim()).toBe('过了')
    expect(run('a/app-client-debug.apk', 'live').stdout.trim()).toBe('过了')
  })

  it('assertEmulator：序列号不是 emulator- 开头时不碰 adb 就退出码 2', () => {
    const r = spawnSync(process.execPath, ['--input-type=module', '-e', `import { assertEmulator } from ${JSON.stringify('file:///' + norm(join(DEV, 'emulator_guard.mjs')))}; assertEmulator('不存在的adb', 'R58M123'); console.log('过了')`], { encoding: 'utf8' })
    expect(r.status).toBe(2)
    expect(r.stderr).toContain('不对真机运行')
    const r2 = spawnSync(process.execPath, ['--input-type=module', '-e', `import { assertEmulator } from ${JSON.stringify('file:///' + norm(join(DEV, 'emulator_guard.mjs')))}; assertEmulator('不存在的adb', 'emulator-5554'); console.log('过了')`], { encoding: 'utf8' })
    expect(r2.status).toBe(2)
    expect(r2.stdout).not.toContain('过了')
  })

  it('probe_device.ps1：模拟器要序列号和 qemu 属性同时对上', () => {
    const s = read(join(DEV, 'probe_device.ps1'))
    expect(s).toContain("getprop ro.kernel.qemu")
    expect(s).toContain("getprop ro.boot.qemu")
    expect(s).toContain("$isEmulator = ($Serial -like 'emulator-*') -and ($qemuKernel -eq '1' -or $qemuBoot -eq '1')")
  })
})

describe('示例测试包怎么来', () => {
  it('capacitor.config：webDir 从 QM_WEBDIR 读，缺省 dist，只认 dist 和 dist-example；应用 ID 不变', () => {
    const c = read(join(root, 'capacitor.config.ts'))
    expect(c).toContain("const WEB_DIRS = ['dist', 'dist-example', 'dist-probe']")
    expect(c).toContain("const webDir = process.env.QM_WEBDIR ?? 'dist'")
    expect(c).toContain('if (!WEB_DIRS.includes(webDir)) throw new Error(')
    expect(c).toMatch(/^\s*webDir,$/m)
    expect(c).toContain("appId: 'app.qmm.client',")
  })

  it('build_example_apk：示例构建 → 带 QM_WEBDIR=dist-example 同步 → 打包 → 复制成 example 名 → 换回 dist；不传网关地址', () => {
    const s = code(read(join(DEV, 'build_example_apk.mjs')))
    const at = [
      "run('示例包', 'npm run build:example')",
      "run('同步示例包进安卓工程', 'npx cap sync android', { env: { QM_WEBDIR: 'dist-example' } })",
      'run(\'打调试包\', `"${GRADLEW}" --offline :app:assembleClientDebug`',
      'copyFileSync(APK, EXAMPLE_APK)',
      'const restored = restoreLive()',
    ].map((x) => s.indexOf(x))
    expect(at.every((i) => i > 0)).toBe(true)
    expect([...at].sort((a, b) => a - b)).toEqual(at)
    expect(s).toContain("'app-client-debug-example.apk'")
    expect(s).toContain("run('换回联网包的网页资源', 'npx cap copy android', { env: { QM_WEBDIR: 'dist' } })")
    expect(s).not.toMatch(/qmGwHost/)
  })
})

describe('P3-57：装机验证的测试应用怎么来（build_probe_apk.mjs）', () => {
  const PROBE = join(DEV, 'build_probe_apk.mjs')
  it('验证包构建 → 带 QM_WEBDIR=dist-probe 同步 → 打 probe 变体 → 复制成带 probe 的名字 → 换回 dist；不传网关地址', () => {
    const s = code(read(PROBE))
    const at = [
      "run('验证包', 'npm run build:probe')",
      "run('同步验证包进安卓工程', 'npx cap sync android', { env: { QM_WEBDIR: 'dist-probe' } })",
      '`"${GRADLEW}" --offline :app:assembleProbeDebug ${gradleProps.join',
      'copyFileSync(APK, PROBE_APK)',
      'const restored = restoreLive()',
    ].map((x) => s.indexOf(x))
    expect(at.every((i) => i > 0)).toBe(true)
    expect([...at].sort((a, b) => a - b)).toEqual(at)
    expect(s).toContain("const PROBE_APK = join(OUT, 'app-probe-debug-probe.apk')")
    expect(s).toContain("run('换回联网包的网页资源', 'npx cap copy android', { env: { QM_WEBDIR: 'dist' } })")
    expect(s).not.toMatch(/qmGwHost/)
    expect(s).toContain('-PqmProbeCa=')
  })

  const runProbe = (...a: string[]) => spawnSync(process.execPath, [PROBE, ...a], { encoding: 'utf8', cwd: root })

  it('不给 --probe-ca、文件不存在、证书在仓库里：都在构建之前以退出码 2 拒绝', () => {
    const none = runProbe()
    expect([none.status, none.stdout]).toEqual([2, ''])
    expect(none.stderr).toContain('--probe-ca')
    const missing = runProbe('--probe-ca', join(root, '不存在的证书.pem'))
    expect([missing.status, missing.stdout]).toEqual([2, ''])
    // 仓库里的任意一个现有文件冒充证书：要被拒绝，而且没有开始构建（标准输出里没有任何“== 步骤”）
    const inside = runProbe('--probe-ca', join(root, 'package.json'))
    expect([inside.status, inside.stdout]).toEqual([2, ''])
    expect(inside.stderr).toContain('不能放在仓库里')
  })
})

describe('P2-11：模拟器验收后的改动（预登记第 27 节）', () => {
  it('S-1：两个构建脚本调 Gradle 用全路径（Windows 上 gradlew.bat）并加 --offline；不再有裸的 gradlew.bat', () => {
    for (const f of ['build_example_apk.mjs', 'build_probe_apk.mjs']) {
      const s = code(read(join(DEV, f)))
      expect([f, s.includes("const GRADLEW = join(root, 'android', process.platform === 'win32' ? 'gradlew.bat' : 'gradlew')")]).toEqual([f, true])
      expect([f, (s.match(/"\$\{GRADLEW\}" --offline :app:assemble/g) ?? []).length]).toEqual([f, 1])
      expect([f, /run\([^)]*'gradlew\.bat/.test(s)]).toEqual([f, false])
    }
  })

  it('S-2：check_secure 找按钮时认“目标加空格”开头的文字和读屏名（行按钮带右侧值，如“版本 0.1.0”）', () => {
    const s = code(script('check_secure'))
    expect(s).toContain("n.text === text || n.text.startsWith(text + ' ') || n.desc === text || n.desc.startsWith(text + ' ')")
  })

  it('S-3：check_secure 冷启动在设备端循环采样，判定首帧即带 SECURE', () => {
    const s = code(script('check_secure'))
    const at = s.indexOf('am start -n ${ACT} >/dev/null 2>&1; for i in $(seq 1 60); do dumpsys window windows')
    expect(at).toBeGreaterThan(0)
    expect(s).toContain("echo QM_SAMPLE_END; done")
    expect(s).toContain('const coldOk = samples.length > 0 && samples[0] === true && leading >= 1')
    // 不再从电脑这头一次次 adb 往返采样
    expect(s).not.toMatch(/for \(let i = 0; i < 30; i\+\+\) \{\s*const f = secureFlag\(\)/)
  })

  it('S-4：check_c5 六处照新界面', () => {
    const s = code(script('check_c5'))
    expect(s).toContain('/^还有 \\d+ 个对象没有可读的结论/')
    expect(s).toContain("check('S3 列出没有机器可读来源的对象（在弹层里）', /态势 v4/.test(t))")
    expect(s).toContain('t = await waitText(/600000\\.SH/, 20000)')
    expect(s).toMatch(/\/名称\/\.test\(t\) && \/600000\\\.SH\/\.test\(t\) && \/占 \\d\/\.test\(t\) && \/持有 \\d\+ 天\/\.test\(t\)/)
    expect(s).toContain('/成本怎么算/.test(t)')
    expect(s).toContain("const hiddenNow = /金额已隐藏/.test(t) && eyeAt('显示金额') !== null && eyeAt('隐藏金额') === null")
    expect(s).toContain("const flat = t.replace(/\\s+/g, '')")
    expect(s).toContain('/\\d+\\/20天按时/.test(flat)')
    expect(s).toContain('t = await waitText(/这部分内容暂时没有/, 15000)')
    expect(s).not.toMatch(/waitText\(\/诊断动作\/|\/成本口径\/|waitText\(\/还没有生成\/|scrollTo\(\/态势 v4\/\)/)
  })

  it('S-5：check_live 的离线和时钟提示先看横幅、再看系统状态弹层；决策日志看每天那一行的读屏句', () => {
    const s = code(script('check_live'))
    expect(s).toContain('async function statusSheetText()')
    expect(s).toContain("screenText().filter((n) => n.text.startsWith('系统状态')).pop()")
    expect(s).toContain("nodes.filter((n) => n.text.trim() === '知道了').pop()")
    expect(s).toContain('const where = await bannerOrStatus(/联系不上家里的电脑|离线/, t)')
    expect(s).toContain('const where = await bannerOrStatus(/手机时间不准|手机时间与电脑相差过大/, t)')
    expect(s).toContain('t = await waitText(/已记录 \\d+|没有记录/, 20000)')
    expect(s).toContain('/已记录 [1-9]\\d* · 结果可见前 \\d+ · 结果可见后 [1-9]\\d*/.test(t)')
    expect(s).not.toMatch(/条结果可见后\/\.test|\\d\+ 条 · \|没有记录/)
  })

  it('S-6：check_alarm 认 ToggleButton；“清空这台手机”在底部标签栏以上就算找到', () => {
    const s = code(script('check_alarm'))
    expect(s).toContain('/CheckBox|Switch|ToggleButton/.test(n.cls)')
    expect(s).toContain('if (hit && hit.y > 0 && hit.y < h * 0.82) return')
    expect(s).not.toContain('if (hit && hit.y < h * 0.6) return')
  })

  it('读屏句和弹层里的字在界面源码里', () => {
    const decisions = read(join(root, 'src', 'pages', 'Decisions.tsx'))
    expect(decisions).toContain('· 已记录 ${day.recorded} · 结果可见前 ${day.before_visible} · 结果可见后 ${day.late}')
    expect(read(join(root, 'src', 'pages', 'Scoreboard.tsx'))).toContain('个对象没有可读的结论')
    expect(read(join(root, 'src', 'components', 'status.tsx'))).toContain("missing: '这部分内容暂时没有'")
    expect(read(join(root, 'src', 'components', 'ui.tsx'))).toContain("ok = '知道了'")
    expect(read(join(root, 'src', 'components', 'ui.tsx'))).toContain("stale: '系统状态：数据不是今天的'")
    expect(read(join(root, 'src', 'pages', 'Holdings.tsx'))).toContain('left="成本怎么算"')
  })
})

describe('新导航和新文案', () => {
  const tabsInApp = Array.from(read(join(root, 'src', 'App.tsx')).matchAll(/\{ id: '(today|ledger|decisions|judge|me)', text: '([^']+)' \}/g)).map((m) => m[2])

  it('底部标签表和 App.tsx 一致；不再点旧名字“账本”“决策”“裁判”', () => {
    expect(tabsInApp).toEqual(['今日', '持仓', '记录', '记分', '我'])
    for (const n of CHECKS) {
      const s = code(script(n))
      expect([n, s.match(/\b(?:tap|tab|tapText)\('(?:账本|决策|裁判)'\)/g)]).toEqual([n, null])
      const m = s.match(/const TABS = \[([^\]]+)\]/)
      if (m) expect([n, m[1]]).toEqual([n, "'今日', '持仓', '记录', '记分', '我'"])
      const t = s.match(/const TAB = \{([^}]+)\}/)
      if (t) expect([n, Array.from(t[1].matchAll(/(\S+): \[/g)).map((x) => x[1])]).toEqual([n, tabsInApp])
    }
  })

  it('脚本点的文字都在界面源码里（check_secure 点的示例场景名、示例股票名在示例数据里）', () => {
    const missing: string[] = []
    for (const n of CHECKS) {
      const s = code(script(n))
      for (const m of s.matchAll(/\b(?:tap|tapText)\('([^']+)'/g)) {
        const t = m[1].trim()
        const ok = SRC.includes(t) || (n === 'check_secure' && FIXTURES.includes(t))
        if (!ok) missing.push(`${n}: ${t}`)
      }
      for (const m of s.matchAll(/(?:pickScenario|eyeButton)\('([^']+)'\)/g)) {
        if (!SRC.includes(m[1]) && !FIXTURES.includes(m[1])) missing.push(`${n}: ${m[1]}`)
      }
    }
    expect(missing).toEqual([])
  })

  it('第二轮改掉的文案不再拿来当判断：合并 N 条、记为 late、比例版、等权占位、空着：、复盘没有导出、主链、二乘二表、打开本地提醒、保存', () => {
    const OLD = [/合并 \\d\+ 条/, /记为 late/, /\/[^/\n]*比例版[^/\n]*\/\.test/, /等权占位，未经验证\/\.test/, /空着：/, /复盘没有导出/, /主链/, /不给 0/, /打开本地提醒/, /tap\('保存'\)/, /本机清空/, /一、为什么在名单上/, /个股详情\/\.test/]
    for (const n of CHECKS) {
      const s = code(script(n))
      const hit = OLD.filter((re) => re.test(s)).map(String)
      expect([n, hit]).toEqual([n, []])
    }
  })

  it('有内容的标志在界面源码里都找得到', () => {
    for (const w of ['项待决定', '需要你决定', '今天没有需要你做的事', '的待决定（不是今天的）', '没有待决定的事']) {
      const piece = w === '的待决定（不是今天的）' ? ' 的待决定（不是今天的）' : w
      expect([w, SRC.includes(piece) || SRC.includes(w)]).toEqual([w, true])
    }
    for (const w of ['待决定提醒', '没收到数据时提醒我', '清空这台手机', '天按时', '首个看点之前没有前瞻数', '为什么在名单上', '什么能证明这是错的', '系统层面', '这只股票', '补记', '条结果可见后', '已经清空', '示例场景']) {
      expect([w, SRC.includes(w) || read(join(root, 'src', 'App.tsx')).includes(w)]).toEqual([w, true])
    }
  })
})
