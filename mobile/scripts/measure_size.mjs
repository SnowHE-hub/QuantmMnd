// P3-58（批次 3 预登记第 12 节、第 26 节）：体积统计，口径写死在这里，各方用同一个脚本出数。
//
// 口径：
//   - 统计 <包目录>/assets/ 下所有 .js 文件（不递归，按文件名排序）；CSS 另列一个数，不进预算；index.html 不算。
//   - 用 Node 自带的 zlib.gzipSync，level 9，其余参数缺省；每个文件单独压，压后的字节数相加（不是拼起来再压）。
//   - 预算：基线 0e4106c 的 JS gzip 是 185,084 字节，预算 20,480 字节。比较对象是示例包（和基线一样带示例）；
//     没有示例包时拿联网包比，并标明“口径不同”。
//
// 用法（在 mobile/ 下）：
//   npm run size                      量 dist/、dist-example/、dist-probe/ 里存在的那几个
//   node scripts/measure_size.mjs [--json] [目录…]
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { basename, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { gzipSync } from 'node:zlib'

export const GZIP_LEVEL = 9
export const BASELINE = { commit: '0e4106c', jsGzip: 185084 }
export const BUDGET = 20480

const root = join(dirname(fileURLToPath(import.meta.url)), '..')

/** 一个文件压后的字节数（9 级） */
const gz = (buf) => gzipSync(buf, { level: GZIP_LEVEL }).length

/** 量一个包目录 */
export function measure(dir) {
  const assets = join(dir, 'assets')
  const files = readdirSync(assets)
    .filter((f) => statSync(join(assets, f)).isFile())
    .sort()
  const js = files.filter((f) => f.endsWith('.js'))
  const css = files.filter((f) => f.endsWith('.css'))
  let jsRaw = 0
  let jsGzip = 0
  for (const f of js) {
    const b = readFileSync(join(assets, f))
    jsRaw += b.length
    jsGzip += gz(b)
  }
  let cssGzip = 0
  for (const f of css) cssGzip += gz(readFileSync(join(assets, f)))
  return { dir: basename(resolve(dir)), jsFiles: js.length, jsRaw, jsGzip, cssFiles: css.length, cssGzip }
}

/** 预算：和基线比 */
export function budget(m, sameBasis) {
  const delta = m.jsGzip - BASELINE.jsGzip
  return { against: BASELINE.commit, baseline: BASELINE.jsGzip, budget: BUDGET, measured: m.dir, delta, remaining: BUDGET - delta, within: delta <= BUDGET, sameBasis }
}

function main() {
  const args = process.argv.slice(2)
  const asJson = args.includes('--json')
  const dirs = args.filter((a) => a !== '--json')
  const targets = (dirs.length > 0 ? dirs : ['dist', 'dist-example', 'dist-probe'].map((d) => join(root, d))).filter((d) => existsSync(join(d, 'assets')))
  if (targets.length === 0) {
    console.error('没有找到任何包目录（<目录>/assets）。先构建：npm run build / build:example / build:probe')
    process.exit(2)
  }
  const results = targets.map(measure)
  const ex = results.find((r) => r.dir === 'dist-example')
  const live = results.find((r) => r.dir === 'dist')
  const b = ex ? budget(ex, true) : live ? budget(live, false) : null
  const out = { method: { files: 'assets/*.js（不递归）；CSS 另列', gzip: `zlib.gzipSync level ${GZIP_LEVEL}，逐个文件压后相加` }, results, budget: b }
  if (asJson) {
    console.log(JSON.stringify(out))
    return
  }
  for (const r of results) console.log(`${r.dir}: JS ${r.jsFiles} 个，原始 ${r.jsRaw} 字节，gzip ${r.jsGzip} 字节；CSS ${r.cssFiles} 个，gzip ${r.cssGzip} 字节`)
  if (b) {
    console.log(`预算：${b.measured} 比基线 ${b.against}（${b.baseline}）${b.delta >= 0 ? '多' : '少'} ${Math.abs(b.delta)} 字节，预算 ${b.budget}，还剩 ${b.remaining}${b.within ? '' : '（超了）'}${b.sameBasis ? '' : '。口径不同：基线带示例，这里量的是联网包'}`)
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main()
