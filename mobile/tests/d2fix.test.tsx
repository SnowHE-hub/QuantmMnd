import { cleanup } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SecureState } from '../src/native/privacyScreen'

// 设计第二轮 · 批次 1 修订（Judge 报告 2026-11-17 的 P2-1、P2-2 和 P3 各条；主控裁定 D19–D21）。
// 预登记见 docs/design_r2_batch1_fix_prereg.md。除 P3-13（只缺测试）外，每条都先在 ce58305 的实现上跑出过失败。

const secure = vi.hoisted(() => ({ calls: [] as boolean[], state: 'ok' as SecureState }))
vi.mock('../src/native/privacyScreen', () => ({
  useSecureScreen: (sensitive: boolean): SecureState => {
    secure.calls.push(sensitive)
    return sensitive ? secure.state : 'ok'
  },
}))

import { HIDE_KEY } from '../src/components/money'

const root = join(__dirname, '..')

beforeEach(() => {
  cleanup()
  secure.calls.length = 0
  secure.state = 'ok'
  window.localStorage.removeItem(HIDE_KEY)
})

describe('P2-2：S2 守卫测试不受换行影响', () => {
  it('源码是 CRLF 时，截出来的 isSensitive 函数体仍与基线逐字相同', async () => {
    const { cutFn, IS_SENSITIVE_BASE } = await import('./s2guard')
    const src = readFileSync(join(root, 'src', 'App.tsx'), 'utf8')
    const lf = src.replace(/\r\n/g, '\n')
    const crlf = lf.replace(/\n/g, '\r\n')
    expect(crlf).toContain('\r\n')
    expect(cutFn(lf, 'export function isSensitive(')).toBe(IS_SENSITIVE_BASE)
    expect(cutFn(crlf, 'export function isSensitive(')).toBe(IS_SENSITIVE_BASE)
  })
})
