// 禁用词扫描。扫三处：
//   1. 源码里一切会进界面的文字：src/ 下的 ts、tsx、json、css，以及 index.html；
//   2. 安卓工程里的文字资源（strings.xml 等）；
//   3. 打包产物 dist/（如果已经构建），以及已同步进安卓工程的网页资源。
// 注释也一并扫，所以注释里也不能出现这些词。命中任何一处，退出码为 1。
//
// 用法：node scripts/check_forbidden_words.mjs [--json]

import { readFileSync, readdirSync, statSync, existsSync } from 'node:fs'
import { join, relative, extname, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const { words } = JSON.parse(readFileSync(join(root, 'scripts', 'forbidden_words.json'), 'utf8'))

const TEXT_EXT = new Set(['.ts', '.tsx', '.json', '.css', '.html', '.xml', '.js', '.mjs', '.java'])

function walk(dir, out = []) {
  if (!existsSync(dir)) return out
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    const st = statSync(p)
    if (st.isDirectory()) {
      if (name === 'node_modules' || name === 'build' || name === '.gradle') continue
      walk(p, out)
    } else if (TEXT_EXT.has(extname(name))) {
      out.push(p)
    }
  }
  return out
}

const targets = [
  ...walk(join(root, 'src')),
  join(root, 'index.html'),
  ...walk(join(root, 'android', 'app', 'src')),
  ...walk(join(root, 'dist')),
]

const hits = []
for (const file of targets) {
  if (!existsSync(file)) continue
  const text = readFileSync(file, 'utf8')
  const lines = text.split(/\r?\n/)
  lines.forEach((line, i) => {
    for (const w of words) {
      let from = 0
      for (;;) {
        const at = line.indexOf(w, from)
        if (at < 0) break
        hits.push({
          file: relative(root, file).replaceAll('\\', '/'),
          line: i + 1,
          word: w,
          context: line.slice(Math.max(0, at - 20), at + w.length + 20).trim(),
        })
        from = at + w.length
      }
    }
  })
}

if (process.argv.includes('--json')) {
  console.log(JSON.stringify({ scanned: targets.length, words, hits }, null, 2))
} else {
  console.log(`禁用词扫描：${targets.length} 个文件，${words.length} 个词`)
  for (const h of hits) console.log(`  命中 ${h.word}  ${h.file}:${h.line}  …${h.context}…`)
  console.log(hits.length === 0 ? '结果：0 处命中' : `结果：${hits.length} 处命中`)
}
process.exit(hits.length === 0 ? 0 : 1)
