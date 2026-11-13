import { useCallback, useEffect, useRef, useState } from 'react'
import type { Unlocker, UnlockResult } from '../platform/types'

// 个人内容的解锁门。涉及个人层的页面，要先过系统的指纹（Class 3）或设备凭据确认。
// 一次确认管 5 分钟，到点就要重新确认。架构方案 7.1 写的是"切到后台 5 分钟后"；
// 这里更严：不管在前台还是后台，离上次确认满 5 分钟都要重来。从后台回来时立刻重新判断一次。
// 没确认之前、确认失败之后，个人内容都不画出来。

export const UNLOCK_VALID_MS = 5 * 60 * 1000

export type UnlockState = { state: 'ok' } | { state: 'pending' } | { state: 'failed'; reason: Exclude<UnlockResult, { ok: true }>['reason'] }

export const UNLOCK_REASON: Record<Exclude<UnlockResult, { ok: true }>['reason'], string> = {
  unsupported: '这台手机的系统版本太旧，做不了指纹或锁屏密码确认',
  not_set_up: '这台手机没有设置锁屏密码或指纹。先在系统设置里设好，再回来看',
  cancelled: '你取消了确认',
  failed: '指纹或锁屏密码确认没有通过',
}

/**
 * required 为 true 时要求解锁。返回当前状态和"再试一次"。
 * clock 只为测试注入。
 */
export function useUnlock(required: boolean, unlocker: Unlocker, clock: () => number = Date.now): { unlock: UnlockState; retry: () => void } {
  const [okAt, setOkAt] = useState<number | null>(null)
  const [failed, setFailed] = useState<Exclude<UnlockResult, { ok: true }>['reason'] | null>(null)
  const [tick, setTick] = useState(0)
  const asking = useRef(false)
  const mounted = useRef(true)

  const valid = okAt !== null && clock() - okAt < UNLOCK_VALID_MS

  // 从后台回来：马上重新判断一次有没有过期，不等页面自己刷新。
  useEffect(() => {
    const onVis = () => {
      if (document.visibilityState === 'visible') setTick((n) => n + 1)
    }
    document.addEventListener('visibilitychange', onVis)
    return () => document.removeEventListener('visibilitychange', onVis)
  }, [])

  useEffect(() => {
    if (!required || valid || failed !== null || asking.current) return
    // 一次只弹一个确认框；结果回来时页面如果已经卸载就不再处理。
    asking.current = true
    void unlocker.unlock('确认是你本人').then((r) => {
      asking.current = false
      if (!mounted.current) return
      if (r.ok) setOkAt(clock())
      else setFailed(r.reason)
    })
  }, [required, valid, failed, unlocker, clock, tick])

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const retry = useCallback(() => {
    setFailed(null)
    setTick((n) => n + 1)
  }, [])

  if (!required) return { unlock: { state: 'ok' }, retry }
  if (valid) return { unlock: { state: 'ok' }, retry }
  if (failed !== null) return { unlock: { state: 'failed', reason: failed }, retry }
  return { unlock: { state: 'pending' }, retry }
}
