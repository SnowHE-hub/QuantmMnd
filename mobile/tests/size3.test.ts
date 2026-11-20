import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { gzipSync } from 'node:zlib'
import { afterEach, describe, expect, it } from 'vitest'

// P3-58（批次 3 预登记第 12 节、第 26 节）：体积统计的口径写死在 scripts/measure_size.mjs，各方用它出数。

const root = join(__dirname, '..')
const SCRIPT = join(root, 'scripts', 'measure_size.mjs')
const gz9 = (s: string | Buffer) => gzipSync(s, { level: 9 }).length

let tmp: string | null = null
afterEach(() => {
  if (tmp) rmSync(tmp, { recursive: true, force: true })
  tmp = null
})

/** 在临时目录里搭一个包：assets 下几个文件，外加 index.html 和一个子目录 */
function makeBundle(name: string, files: Record<string, string>): string {
  tmp ??= mkdtempSync(join(tmpdir(), 'qm-size-'))
  const dir = join(tmp, name)
  mkdirSync(join(dir, 'assets', 'nested'), { recursive: true })
  writeFileSync(join(dir, 'index.html'), '<html>' + 'x'.repeat(5000) + '</html>')
  // 子目录里的不算
  writeFileSync(join(dir, 'assets', 'nested', 'skip.js'), 'var skipped = 1;'.repeat(300))
  for (const [f, body] of Object.entries(files)) writeFileSync(join(dir, 'assets', f), body)
  return dir
}

const run = (...dirs: string[]) => {
  const r = spawnSync(process.execPath, [SCRIPT, '--json', ...dirs], { encoding: 'utf8' })
  expect([r.status, r.stderr]).toEqual([0, ''])
  return JSON.parse(r.stdout) as {
    results: { dir: string; jsFiles: number; jsRaw: number; jsGzip: number; cssFiles: number; cssGzip: number }[]
    budget: { measured: string; baseline: number; budget: number; delta: number; remaining: number; within: boolean; sameBasis: boolean } | null
  }
}

describe('体积统计脚本（P3-58）', () => {
  const A = 'function a(){return 1}\n'.repeat(400)
  const B = 'export const b = "' + 'abc'.repeat(900) + '"\n'
  const C = '.x{color:red}\n'.repeat(200)

  it('JS：assets 下每个 .js 单独用 9 级压，再相加；CSS 另列；子目录和 index.html 不算', () => {
    const dir = makeBundle('dist', { 'a.js': A, 'b.js': B, 'c.css': C, 'readme.txt': 'not counted' })
    const out = run(dir)
    expect(out.results).toEqual([
      { dir: 'dist', jsFiles: 2, jsRaw: Buffer.byteLength(A) + Buffer.byteLength(B), jsGzip: gz9(A) + gz9(B), cssFiles: 1, cssGzip: gz9(C) },
    ])
    // 逐个压再相加，和拼起来再压不一样
    expect(out.results[0].jsGzip).not.toBe(gz9(A + B))
  })

  it('预算：有示例包时拿示例包和基线 0e4106c（185,084）比，预算 20,480', () => {
    const live = makeBundle('dist', { 'a.js': A })
    const ex = makeBundle('dist-example', { 'a.js': A, 'b.js': B })
    const out = run(live, ex)
    const m = gz9(A) + gz9(B)
    expect(out.budget).toMatchObject({ measured: 'dist-example', baseline: 185084, budget: 20480, delta: m - 185084, remaining: 20480 - (m - 185084), sameBasis: true })
    expect(out.budget!.within).toBe(m - 185084 <= 20480)
  })

  it('没有示例包时拿联网包比，并标明口径不同', () => {
    const live = makeBundle('dist', { 'a.js': A })
    expect(run(live).budget).toMatchObject({ measured: 'dist', sameBasis: false })
  })

  it('源码里写死了 9 级、基线和预算；npm run size 调它', () => {
    const s = readFileSync(SCRIPT, 'utf8')
    expect(s).toContain('export const GZIP_LEVEL = 9')
    expect(s).toContain("export const BASELINE = { commit: '0e4106c', jsGzip: 185084 }")
    expect(s).toContain('export const BUDGET = 20480')
    expect(s).toContain('gzipSync(buf, { level: GZIP_LEVEL })')
    const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8')) as { scripts: Record<string, string> }
    expect(pkg.scripts.size).toBe('node scripts/measure_size.mjs')
  })

  it('一个包目录都没有时退出码 2', () => {
    tmp = mkdtempSync(join(tmpdir(), 'qm-size-'))
    const r = spawnSync(process.execPath, [SCRIPT, join(tmp, 'nothing')], { encoding: 'utf8' })
    expect(r.status).toBe(2)
  })
})
