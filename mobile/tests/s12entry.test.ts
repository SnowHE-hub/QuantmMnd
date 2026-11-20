import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { describe, expect, it } from 'vitest'
import { entryMode } from '../src/App'

// S12（D20；批次 3 预登记第 22 节）：不用构建就能核对的部分。构建产物的扫描在 tests/s12build.test.ts（npm run check:s12）。

const root = join(__dirname, '..')
const read = (p: string) => readFileSync(join(root, p), 'utf8')

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n)
    return statSync(p).isDirectory() ? walk(p) : [p]
  })
}
const SRC = walk(join(root, 'src')).filter((f) => /\.(ts|tsx)$/.test(f))
const rel = (f: string) => relative(join(root, 'src'), f).replace(/\\/g, '/')

// 去掉注释（行注释、块注释、JSX 里花括号包着的块注释），保留字符串
function stripComments(code: string): string {
  return code
    .replace(/\{\s*\/\*[\s\S]*?\*\/\s*\}/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:'"`\\])\/\/.*$/gm, '$1')
}

describe('入口：联网包没有示例模式', () => {
  it('entryMode：装在手机里并且配了网关就是联网模式；否则示例包进示例、联网包说明打不开', () => {
    const table = [
      [true, true, true, 'live'],
      [false, true, true, 'live'],
      [true, true, false, 'fixture'],
      [true, false, false, 'fixture'],
      [true, false, true, 'fixture'],
      [false, true, false, 'noconfig'],
      [false, false, false, 'noconfig'],
      [false, false, true, 'noconfig'],
    ] as const
    for (const [ex, native, conf, want] of table) expect([ex, native, conf, entryMode(ex, native, conf)]).toEqual([ex, native, conf, want])
  })

  it('测试环境里 __QM_EXAMPLE__ 为真（现有的示例测试照旧）', () => {
    expect(__QM_EXAMPLE__).toBe(true)
  })

  it('App 的入口：示例外壳只在 __QM_EXAMPLE__ 的分支里出现；联网包落到“打不开”那一屏', () => {
    const app = read('src/App.tsx')
    const entry = app.slice(app.indexOf('export default function App('))
    expect(entry).toContain("if (__QM_EXAMPLE__ && mode === 'fixture') return <FixtureApp hasProbe={hasProbe} />")
    expect((entry.match(/<FixtureApp\b/g) ?? []).length).toBe(1)
    expect(entry).toContain('data-testid="no-gateway"')
    expect(entry).toContain('这个安装包里没有家里电脑的地址，打不开。')
    // 别处不再引用示例外壳
    const rest = app.slice(0, app.indexOf('export default function App('))
    expect(rest.replace(/function FixtureApp\(/, '').match(/<FixtureApp\b/g)).toBeNull()
    expect(rest.match(/<FixtureShell\b/g)?.length).toBe(1)
  })
})

describe('构建配置', () => {
  it('vite.config 按构建模式定义 __QM_EXAMPLE__（production、probe 为假）和 __QM_PROBE__（只有 production 为假）；fixtures 标成没有副作用', () => {
    const v = read('vite.config.ts')
    expect(v).toContain("__QM_EXAMPLE__: JSON.stringify(mode !== 'production' && mode !== 'probe')")
    expect(v).toContain("__QM_PROBE__: JSON.stringify(mode !== 'production')")
    expect(v).toMatch(/treeshake: \{ moduleSideEffects: \(id: string\) => !FIXTURES\.test\(id\) \}/)
    // P2-9：按行取时兼容 CRLF 检出（autocrlf=true 的克隆里这一行以 \r\n 结尾）；取不到就明说，不对空值取下标
    const m = v.match(/const FIXTURES = (\/.*\/)\r?\n/)
    if (!m) throw new Error('vite.config.ts 里找不到 FIXTURES 的定义（const FIXTURES = /…/）')
    const re = eval(m[1]) as RegExp
    expect(re.test('D:\\qm\\mobile\\src\\fixtures\\build.ts')).toBe(true)
    expect(re.test('/home/x/mobile/src/fixtures/index.ts')).toBe(true)
    expect(re.test('/home/x/mobile/src/pages/Today.tsx')).toBe(false)
  })

  it('package.json 有 build:example、build:probe、check:s12；示例包、验证包都不进仓库', () => {
    const pkg = JSON.parse(read('package.json')) as { scripts: Record<string, string> }
    expect(pkg.scripts.build).toBe('tsc -b && vite build')
    expect(pkg.scripts['build:example']).toBe('tsc -b && vite build --mode example --outDir dist-example')
    expect(pkg.scripts['build:probe']).toBe('tsc -b && vite build --mode probe --outDir dist-probe')
    expect(pkg.scripts['check:s12']).toBe('node scripts/check_s12.mjs')
    const ignore = read('.gitignore').split(/\r?\n/)
    expect(ignore).toContain('dist-example/')
    expect(ignore).toContain('dist-probe/')
    const s = read('scripts/check_s12.mjs')
    // 先示例包、再验证包、再联网包，最后扫描（带 QM_S12=1）和 check:sdk
    const at = ["run('示例包', 'npm run build:example')", "run('验证包', 'npm run build:probe')", "run('联网包', 'npm run build')", "run('扫描', 'npx vitest run tests/s12build.test.ts'", "run('第三方组件', 'npm run check:sdk')"].map((x) => s.indexOf(x))
    expect(at.every((i) => i > 0)).toBe(true)
    expect([...at].sort((a, b) => a - b)).toEqual(at)
    expect(s).toContain("QM_S12: '1'")
  })
})

describe('源码：示例内容都在 __QM_EXAMPLE__ 后面', () => {
  it('除 fixtures、demo 以外，只有 App.tsx 引用 fixtures', () => {
    const users = SRC.filter((f) => !rel(f).startsWith('fixtures/') && !rel(f).startsWith('demo/')).filter((f) => /from '(\.\.?\/)+fixtures/.test(readFileSync(f, 'utf8')))
    expect(users.map(rel)).toEqual(['App.tsx'])
  })

  it('每一处带“示例”的字符串（注释除外）都在 __QM_EXAMPLE__ 的分支里，或在 App.tsx 的示例外壳里', () => {
    const bad: string[] = []
    for (const f of SRC) {
      const r = rel(f)
      if (r.startsWith('fixtures/') || r.startsWith('demo/') || r === 'vite-env.d.ts') continue
      let code = stripComments(readFileSync(f, 'utf8'))
      if (r === 'App.tsx') {
        // 示例外壳（FixtureShell 到 FixtureApp 结束）整段只在示例包里
        const a = code.indexOf('function FixtureShell(')
        const b = code.indexOf('export function noticeSpecs(')
        expect([a > 0, b > a]).toEqual([true, true])
        code = code.slice(0, a) + code.slice(b)
      }
      code.split(/\r?\n/).forEach((line, i) => {
        if (line.includes('示例') && !line.includes('__QM_EXAMPLE__')) bad.push(`${r}:${i + 1}: ${line.trim()}`)
      })
    }
    expect(bad).toEqual([])
  })
})

describe('P3-56：装机验证页只在带验证页的包里', () => {
  it('测试环境里 __QM_PROBE__ 为真', () => {
    expect(__QM_PROBE__).toBe(true)
  })

  it('App.tsx 里每一处用到验证页（Probe、probeAvailable、“验证”标签）都在 __QM_PROBE__ 的分支里', () => {
    const app = read('src/App.tsx')
    const lines = app.split(/\r?\n/)
    const bad = lines
      .map((l, i) => [l, i + 1] as const)
      .filter(([l]) => !/^\s*(\/\/|\*|\/\*)/.test(l) && !l.startsWith('import '))
      .filter(([l]) => /<Probe\b|probeAvailable\(|text: '验证'/.test(l) && !/^\s*probe: \[\{ id: 'probe', text: '验证' \}\],$/.test(l))
      .filter(([l]) => !l.includes('__QM_PROBE__'))
      .map(([l, n]) => `${n}: ${l.trim()}`)
    // 验证包的独立一页（<Probe autoRun /> 在 if (__QM_PROBE__ && hasProbe) 块里）单独核对
    const standalone = app.indexOf('if (__QM_PROBE__ && hasProbe) {')
    expect(standalone).toBeGreaterThan(0)
    const block = app.slice(standalone, app.indexOf('\n  }', standalone))
    expect(block).toContain('<Probe autoRun />')
    expect(block).toContain('data-testid="probe-app"')
    expect(bad.filter((b) => !b.includes('<Probe autoRun />') || !lineInBlock(app, b, standalone))).toEqual([])
  })

  it('capacitor.config 多认 dist-probe', () => {
    expect(read('capacitor.config.ts')).toContain("const WEB_DIRS = ['dist', 'dist-example', 'dist-probe']")
  })
})

/** 某一行（“行号: 内容”）是不是落在从 start 起的那个 if 块里 */
function lineInBlock(app: string, entry: string, start: number): boolean {
  const n = Number(entry.split(':')[0])
  const offset = app.split(/\r?\n/).slice(0, n - 1).join('\n').length
  const end = app.indexOf('\n  }', start)
  return offset >= start && offset <= end
}
