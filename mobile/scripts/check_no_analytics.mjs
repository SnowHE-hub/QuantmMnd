// 检查应用里没有第三方统计、崩溃上报、广告、厂商推送组件。查四层：
//   1. package.json 的直接依赖必须在白名单里；
//   2. package-lock.json 的整棵依赖树里没有黑名单里的包名；
//   3. 安卓工程的 Gradle 文件里没有黑名单里的坐标或插件；
//   4. 如果给了 APK（--apk 路径，可多次），解开它：
//        扫每个 classes*.dex 的字符串表，找黑名单里的类名前缀；
//        扫清单以外的资源和网页资源，找黑名单里的域名。
// 任何一层命中，退出码为 1。
//
// 用法：node scripts/check_no_analytics.mjs [--apk path/to/app.apk]...

import { readFileSync, existsSync, readdirSync, statSync } from 'node:fs'
import { join, dirname, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { inflateRawSync } from 'node:zlib'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')

// 运行时依赖的白名单。加任何一个新依赖都要先改这里，等于要人看一眼。
// d3-scale、d3-shape：设计第二轮批次 2.1 的图表（规格 5.7，用户 2026-11-17 批准）；只是纯函数，没有网络请求
// @capacitor/haptics 8.0.2：设计第二轮批次 3 的触感（规格 6.3，主控 11-20 转达已批）；只调系统振动，不联网
// @capacitor/app 8.1.2：系统返回键（主控 D28，用户 11-21 批准）；只用 backButton 和 minimizeApp，不联网
const ALLOWED_RUNTIME = new Set(['@capacitor/android', '@capacitor/app', '@capacitor/core', '@capacitor/haptics', 'd3-scale', 'd3-shape', 'react', 'react-dom'])

// npm 包名里的片段
const NPM_BLOCK = [
  'firebase', 'sentry', 'bugsnag', 'crashlytics', 'amplitude', 'mixpanel', 'segment', 'analytics',
  'appcenter', 'datadog', 'newrelic', 'posthog', 'umeng', 'bugly', 'jpush', 'getui', 'onesignal',
  'appsflyer', 'adjust', 'flurry', 'admob', 'push-notifications', 'rollbar', 'logrocket', 'hotjar',
  'matomo', 'countly', 'instabug', 'talkingdata', 'growingio', 'sensorsdata', 'aliyun-push', 'mipush',
]

// dex 字符串表里的类名前缀（Lcom/xxx/ 形式）和 Gradle 坐标前缀
const CLASS_BLOCK = [
  'com/google/firebase', 'com/google/android/gms', 'com/google/android/datatransport', 'com/crashlytics',
  'io/sentry', 'com/bugsnag', 'com/tencent/bugly', 'com/umeng', 'com/tencent/stat', 'com/tencent/android/tpush',
  'com/xiaomi/mipush', 'com/xiaomi/push', 'com/huawei/hms', 'com/huawei/agconnect', 'com/heytap/msp', 'com/vivo/push',
  'com/meizu/cloud/pushsdk', 'cn/jpush', 'cn/jiguang', 'com/igexin', 'com/getui', 'com/onesignal', 'com/appsflyer',
  'com/adjust/sdk', 'com/flurry', 'com/amplitude', 'com/mixpanel', 'com/segment/analytics', 'com/microsoft/appcenter',
  'com/datadog', 'com/newrelic', 'com/posthog', 'com/facebook/appevents', 'com/facebook/ads', 'com/google/ads',
  'com/google/android/play', 'com/baidu/mobstat', 'com/talkingdata', 'com/growingio', 'com/sensorsdata',
  'com/alibaba/sdk/android/push', 'com/alibaba/sdk/android/man', 'com/instabug', 'com/rollbar', 'com/bytedance/applog',
]
const GRADLE_BLOCK = [
  'com.google.gms', 'com.google.firebase', 'google-services', 'crashlytics', 'io.sentry', 'com.bugsnag',
  'com.tencent.bugly', 'com.umeng', 'com.huawei.hms', 'com.huawei.agconnect', 'cn.jiguang', 'com.getui',
  'com.xiaomi', 'com.heytap', 'com.vivo', 'com.onesignal', 'com.appsflyer', 'com.amplitude', 'com.mixpanel',
  'com.microsoft.appcenter',
]
// 资源和网页产物里的上报域名
const HOST_BLOCK = [
  'google-analytics.com', 'googletagmanager.com', 'firebaseio.com', 'firebaseinstallations.googleapis.com',
  'crashlytics.com', 'sentry.io', 'bugsnag.com', 'umeng.com', 'bugly.qq.com', 'app-measurement.com',
  'doubleclick.net', 'amplitude.com', 'mixpanel.com', 'segment.io', 'appcenter.ms', 'datadoghq.com',
  'jpush.cn', 'getui.com', 'xmpush.xiaomi.com', 'push.hicloud.com', 'onesignal.com', 'appsflyer.com',
]

const problems = []
const notes = []

// 1、2：npm
const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'))
for (const name of Object.keys(pkg.dependencies ?? {})) {
  if (!ALLOWED_RUNTIME.has(name)) problems.push(`package.json 里有白名单之外的运行时依赖：${name}`)
}
for (const [name, ver] of Object.entries({ ...pkg.dependencies, ...pkg.devDependencies })) {
  if (!/^\d+\.\d+\.\d+/.test(ver)) problems.push(`依赖没有锁到确切版本：${name}@${ver}`)
}
const lockPath = join(root, 'package-lock.json')
if (!existsSync(lockPath)) {
  problems.push('没有 package-lock.json')
} else {
  const lock = JSON.parse(readFileSync(lockPath, 'utf8'))
  const names = Object.keys(lock.packages ?? {})
    .filter((k) => k.startsWith('node_modules/'))
    .map((k) => k.slice(k.lastIndexOf('node_modules/') + 'node_modules/'.length))
  let n = 0
  for (const name of new Set(names)) {
    n += 1
    const low = name.toLowerCase()
    for (const b of NPM_BLOCK) {
      if (low.includes(b)) problems.push(`依赖树里有黑名单包：${name}（匹配 ${b}）`)
    }
  }
  notes.push(`npm 依赖树：${n} 个包，运行时直接依赖 ${Object.keys(pkg.dependencies ?? {}).length} 个`)
}

// 3：Gradle
function gradleFiles(dir, out = []) {
  if (!existsSync(dir)) return out
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) {
      if (['build', '.gradle', 'node_modules', 'src'].includes(name)) continue
      gradleFiles(p, out)
    } else if (name.endsWith('.gradle') || name.endsWith('.gradle.kts')) out.push(p)
  }
  return out
}
const gfiles = [
  ...gradleFiles(join(root, 'android')),
  join(root, 'node_modules', '@capacitor', 'android', 'capacitor', 'build.gradle'),
].filter(existsSync)
for (const f of gfiles) {
  const lines = readFileSync(f, 'utf8').split(/\r?\n/)
  lines.forEach((line, i) => {
    const code = line.replace(/\/\/.*$/, '')
    for (const b of GRADLE_BLOCK) {
      if (code.includes(b)) problems.push(`Gradle 文件里有黑名单坐标：${relative(root, f)}:${i + 1} ${b}`)
    }
  })
}
notes.push(`Gradle 文件：${gfiles.length} 个`)
if (existsSync(join(root, 'android', 'app', 'google-services.json'))) {
  problems.push('存在 android/app/google-services.json')
}

// 4：APK
function readZip(buf) {
  // 从中央目录读条目；只支持 stored 和 deflate，APK 只用这两种。
  let eocd = -1
  for (let i = buf.length - 22; i >= Math.max(0, buf.length - 65557); i--) {
    if (buf.readUInt32LE(i) === 0x06054b50) { eocd = i; break }
  }
  if (eocd < 0) throw new Error('不是 zip')
  const count = buf.readUInt16LE(eocd + 10)
  let p = buf.readUInt32LE(eocd + 16)
  const entries = []
  for (let n = 0; n < count; n++) {
    if (buf.readUInt32LE(p) !== 0x02014b50) throw new Error('中央目录损坏')
    const method = buf.readUInt16LE(p + 10)
    const csize = buf.readUInt32LE(p + 20)
    const nlen = buf.readUInt16LE(p + 28)
    const elen = buf.readUInt16LE(p + 30)
    const clen = buf.readUInt16LE(p + 32)
    const off = buf.readUInt32LE(p + 42)
    const name = buf.toString('utf8', p + 46, p + 46 + nlen)
    entries.push({ name, method, csize, off })
    p += 46 + nlen + elen + clen
  }
  return entries.map((e) => ({
    name: e.name,
    data() {
      const ln = buf.readUInt16LE(e.off + 26)
      const le = buf.readUInt16LE(e.off + 28)
      const start = e.off + 30 + ln + le
      const raw = buf.subarray(start, start + e.csize)
      return e.method === 0 ? raw : inflateRawSync(raw)
    },
  }))
}

function dexStrings(dex) {
  // dex 头：string_ids_size 在 0x38，string_ids_off 在 0x3c。每个字符串是 uleb128 长度加 MUTF-8。
  if (dex.toString('latin1', 0, 4) !== 'dex\n') throw new Error('不是 dex')
  const size = dex.readUInt32LE(0x38)
  const off = dex.readUInt32LE(0x3c)
  const out = []
  for (let i = 0; i < size; i++) {
    let p = dex.readUInt32LE(off + i * 4)
    while (dex[p] & 0x80) p++
    p++
    let q = p
    while (dex[q] !== 0) q++
    out.push(dex.toString('latin1', p, q))
  }
  return out
}

const apks = []
for (let i = 2; i < process.argv.length; i++) {
  if (process.argv[i] === '--apk' && process.argv[i + 1]) apks.push(process.argv[++i])
}
for (const apk of apks) {
  if (!existsSync(apk)) {
    problems.push(`找不到 APK：${apk}`)
    continue
  }
  const entries = readZip(readFileSync(apk))
  let classCount = 0
  let dexCount = 0
  const pkgs = new Set()
  for (const e of entries) {
    if (/^classes\d*\.dex$/.test(e.name)) {
      dexCount += 1
      for (const s of dexStrings(e.data())) {
        if (s.length > 2 && s[0] === 'L' && s.endsWith(';')) {
          classCount += 1
          const cls = s.slice(1, -1)
          const parts = cls.split('/')
          if (parts.length >= 3) pkgs.add(parts.slice(0, 3).join('/'))
          for (const b of CLASS_BLOCK) {
            if (cls.startsWith(b + '/') || cls === b) problems.push(`${apk} 的 ${e.name} 里有黑名单类：${cls}`)
          }
        }
      }
    } else if (/\.(js|html|json|xml|properties|txt)$/.test(e.name) || e.name.startsWith('assets/')) {
      const text = e.data().toString('latin1')
      for (const h of HOST_BLOCK) {
        if (text.includes(h)) problems.push(`${apk} 的 ${e.name} 里有上报域名：${h}`)
      }
    }
    if (/^lib\/.+\.so$/.test(e.name)) notes.push(`${apk} 含原生库：${e.name}`)
    if (e.name.includes('google-services') || e.name.includes('firebase')) {
      problems.push(`${apk} 里有可疑文件：${e.name}`)
    }
  }
  if (dexCount === 0) problems.push(`${apk} 里没有找到 classes.dex，检查没有做成`)
  const top = [...new Set([...pkgs].map((p) => p.split('/').slice(0, 2).join('/')))].sort()
  notes.push(`${apk}：${entries.length} 个文件，${dexCount} 个 dex，${classCount} 个类型名`)
  notes.push(`  顶层包：${top.join(' ')}`)
}
if (apks.length === 0) notes.push('没有给 APK，只查了依赖树和 Gradle 文件')

console.log('第三方统计、崩溃上报、推送组件检查')
for (const n of notes) console.log('  ' + n)
for (const p of problems) console.log('  问题：' + p)
console.log(problems.length === 0 ? '结果：没有发现' : `结果：${problems.length} 个问题`)
process.exit(problems.length === 0 ? 0 : 1)
