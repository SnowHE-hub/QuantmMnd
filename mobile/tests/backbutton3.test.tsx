import { act, render, screen } from '@testing-library/react'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { installBackButton, resetBackButton, type BackApp } from '../src/app/backbutton'
import { backDepth, resetBackStack, useBackLayer } from '../src/app/backstack'

// 设计第二轮 · 批次 3：安卓系统返回键接 @capacitor/app（Judge P2-6 → 主控 D28；预登记第 18 节）。

const root = join(__dirname, '..')

function Layer({ name }: { name: string }) {
  const [on, setOn] = useState(true)
  return on ? <Inner name={name} onBack={() => setOn(false)} /> : null
}
function Inner({ name, onBack }: { name: string; onBack: () => void }) {
  useBackLayer(onBack)
  return <span data-testid={`layer-${name}`} />
}

const fakeApp = () => {
  let cb: (() => void) | null = null
  const app: BackApp & { fire: () => void; minimized: number; listeners: number } = {
    minimized: 0,
    listeners: 0,
    addListener: (_e, f) => {
      app.listeners += 1
      cb = f
      return Promise.resolve({ remove: () => undefined })
    },
    minimizeApp: () => {
      app.minimized += 1
      return Promise.resolve()
    },
    fire: () => cb?.(),
  }
  return app
}

beforeEach(() => {
  resetBackStack()
  resetBackButton()
})

describe('D28：backButton 驱动 backstack', () => {
  it('浏览器和测试里不注册', () => {
    const app = fakeApp()
    installBackButton(app, () => false)
    expect(app.listeners).toBe(0)
  })
  it('有层时按返回关最上面一层，不退到后台；没有层时退到后台', () => {
    const app = fakeApp()
    installBackButton(app, () => true)
    installBackButton(app, () => true) // 重复调用只注册一次
    expect(app.listeners).toBe(1)
    render(
      <>
        <Layer name="a" />
        <Layer name="b" />
      </>,
    )
    expect(backDepth()).toBe(2)
    act(() => app.fire())
    expect(screen.queryByTestId('layer-b')).toBeNull()
    expect(screen.getByTestId('layer-a')).toBeTruthy()
    expect(app.minimized).toBe(0)
    act(() => app.fire())
    expect(screen.queryByTestId('layer-a')).toBeNull()
    expect(app.minimized).toBe(0)
    act(() => app.fire())
    expect(app.minimized).toBe(1)
  })
  it('退到后台失败（Promise 被拒）不往外抛', () => {
    const app = fakeApp()
    const caught = vi.fn()
    app.minimizeApp = () => ({ catch: caught })
    installBackButton(app, () => true)
    expect(() => app.fire()).not.toThrow()
    expect(caught).toHaveBeenCalledTimes(1)
  })
})

describe('D28：依赖核对', () => {
  it('package.json 写死 8.1.2；lock 的 integrity、地址、许可和 npm 官方一致；没有安装脚本', () => {
    const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8')) as { dependencies: Record<string, string> }
    expect(pkg.dependencies['@capacitor/app']).toBe('8.1.2')
    const lock = JSON.parse(readFileSync(join(root, 'package-lock.json'), 'utf8')) as { packages: Record<string, { version?: string; integrity?: string; license?: string; resolved?: string; hasInstallScript?: boolean; dependencies?: unknown }> }
    const p = lock.packages['node_modules/@capacitor/app']
    expect(p.version).toBe('8.1.2')
    expect(p.resolved).toBe('https://registry.npmjs.org/@capacitor/app/-/app-8.1.2.tgz')
    expect(p.integrity).toBe('sha512-uKBlsrXH0IdvUn69e/KKYbZ32A06pcrUdG8LWuZ/6y33YMXZXLEEdNSwl+jKS/SrsTWqnePs8EqSWaiQM3mUGA==')
    expect(p.license).toBe('MIT')
    expect(p.hasInstallScript).toBeUndefined()
    expect(p.dependencies).toBeUndefined()
  })
  it('应用代码只在 src/app/backbutton.ts 里引用这个包', () => {
    const walk = (d: string, out: string[] = []): string[] => {
      for (const n of readdirSync(d)) {
        const p = join(d, n)
        if (statSync(p).isDirectory()) walk(p, out)
        else if (/\.tsx?$/.test(n)) out.push(p)
      }
      return out
    }
    const users = walk(join(root, 'src'))
      .filter((f) => readFileSync(f, 'utf8').includes("from '@capacitor/app'"))
      .map((f) => relative(join(root, 'src'), f).split('\\').join('/'))
    expect(users).toEqual(['app/backbutton.ts'])
  })
})
