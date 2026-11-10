import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

// 这里测真的钩子，把原生插件换成替身。
const native = vi.hoisted(() => ({
  isNative: true,
  calls: [] as boolean[],
  impl: (async (o: { enabled: boolean }) => ({ enabled: o.enabled })) as (o: { enabled: boolean }) => Promise<{ enabled: boolean }>,
}))
vi.mock('@capacitor/core', () => ({
  Capacitor: { isNativePlatform: () => native.isNative },
  registerPlugin: () => ({
    setSecure: (o: { enabled: boolean }) => {
      native.calls.push(o.enabled)
      return native.impl(o)
    },
  }),
}))

import { useSecureScreen } from '../src/native/privacyScreen'

const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 5))))

beforeEach(() => {
  native.isNative = true
  native.calls.length = 0
  native.impl = async (o) => ({ enabled: o.enabled })
})

describe('禁止截图的钩子（Judge C-4）', () => {
  it('要求保护：原生确认之前是 pending，确认打开之后才是 ok', async () => {
    const { result } = renderHook(() => useSecureScreen(true))
    expect(result.current).toBe('pending')
    await settle()
    expect(result.current).toBe('ok')
    expect(native.calls).toEqual([true])
  })

  it('原生调用失败：failed，不当作已保护', async () => {
    native.impl = () => Promise.reject(new Error('x'))
    const { result } = renderHook(() => useSecureScreen(true))
    await settle()
    expect(result.current).toBe('failed')
  })

  it('原生说标志没有加上：failed', async () => {
    native.impl = async () => ({ enabled: false })
    const { result } = renderHook(() => useSecureScreen(true))
    await settle()
    expect(result.current).toBe('failed')
  })

  it('从安全页切到个人页：新的确认回来之前立刻是 pending，不沿用上一页的 ok', async () => {
    const { result, rerender } = renderHook(({ s }) => useSecureScreen(s), { initialProps: { s: false } })
    await settle()
    expect(result.current).toBe('ok')
    expect(native.calls).toEqual([false])
    rerender({ s: true })
    expect(result.current).toBe('pending')
    await settle()
    expect(result.current).toBe('ok')
    expect(native.calls).toEqual([false, true])
  })

  it('请求按顺序交给原生：快速来回切换，最后一次要求说了算', async () => {
    const { rerender } = renderHook(({ s }) => useSecureScreen(s), { initialProps: { s: true } })
    rerender({ s: false })
    rerender({ s: true })
    await settle()
    expect(native.calls).toEqual([true, false, true])
  })

  it('安全页面关不掉保护也没关系：仍然是 ok', async () => {
    native.impl = () => Promise.reject(new Error('x'))
    const { result } = renderHook(() => useSecureScreen(false))
    await settle()
    expect(result.current).toBe('ok')
  })

  it('不在安卓应用里（开发时的桌面浏览器）：不调原生，直接 ok', async () => {
    native.isNative = false
    const { result } = renderHook(() => useSecureScreen(true))
    await settle()
    expect(result.current).toBe('ok')
    expect(native.calls).toEqual([])
  })
})
