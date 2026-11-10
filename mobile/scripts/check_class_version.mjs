// 核对编译出的类文件主版本是 61（Java 17）。
//
// Capacitor 8 的模板要 Java 21，本工程在 android/build.gradle 里把所有模块压到 17（见 README）。
// 换机器构建时，如果那一段覆盖没有生效，这里会报出来。
// 要先构建过一次（gradlew :app:assembleClientDebug）。
//
// 用法：node scripts/check_class_version.mjs

import { readFileSync, readdirSync, statSync, existsSync } from 'node:fs'
import { join, dirname, relative } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const EXPECT = 61

function classes(dir, out = []) {
  if (!existsSync(dir)) return out
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) classes(p, out)
    else if (name.endsWith('.class')) out.push(p)
  }
  return out
}

const dirs = [
  join(root, 'android', 'app', 'build', 'intermediates', 'javac'),
  join(root, 'node_modules', '@capacitor', 'android', 'capacitor', 'build', 'intermediates', 'javac'),
]
const files = dirs.flatMap((d) => classes(d))
if (files.length === 0) {
  console.log('没有找到编译出的类文件。先构建一次再跑这个检查。')
  process.exit(2)
}
const bad = []
for (const f of files) {
  const b = readFileSync(f)
  if (b.readUInt32BE(0) !== 0xcafebabe) {
    bad.push(`${relative(root, f)}：不是类文件`)
    continue
  }
  const major = b.readUInt16BE(6)
  if (major !== EXPECT) bad.push(`${relative(root, f)}：主版本 ${major}`)
}
console.log(`类文件主版本检查：${files.length} 个类文件，应为 ${EXPECT}（Java 17）`)
for (const x of bad.slice(0, 20)) console.log('  问题：' + x)
console.log(bad.length === 0 ? '结果：全部是 61' : `结果：${bad.length} 个不是 61`)
process.exit(bad.length === 0 ? 0 : 1)
