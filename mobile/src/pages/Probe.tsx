import { useEffect, useRef, useState } from 'react'
import { Capacitor, CapacitorHttp, registerPlugin } from '@capacitor/core'
import { Bar } from '../components/status'

// 装机验证页。只在测试应用（带 QmProbe 原生插件）里出现，正式应用里没有入口。
// 只连构建时写死的测试主机；不读、不发任何业务数据。

interface ProbeInfo {
  host: string
  port: number
  badPort: number
  sdkInt: number
  release: string
  manufacturer: string
  model: string
  webview: { package?: string | null; version?: string | null; error?: string }
  biometric: Record<string, unknown>
  ignoringBatteryOptimizations: boolean
}

interface NativeGetResult {
  url: string
  ok: boolean
  status?: number
  body?: string
  subject?: string
  issuer?: string
  cipher?: string
  error?: string
  message?: string
}

interface QmProbePlugin {
  info(): Promise<ProbeInfo>
  nativeGet(o: { which: 'good' | 'bad' }): Promise<NativeGetResult>
  report(o: { text: string }): Promise<void>
  overnightStart(o: { intervalMin: number }): Promise<void>
  overnightStop(): Promise<void>
  overnightLog(): Promise<{ lines: string[] }>
  overnightClear(): Promise<void>
}

// P3-56：标成没有副作用，联网包里没人用到这个页面时，连插件的登记一起去掉
const QmProbe = /*#__PURE__*/ registerPlugin<QmProbePlugin>('QmProbe')

export function probeAvailable(): boolean {
  return Capacitor.isNativePlatform() && Capacitor.isPluginAvailable('QmProbe')
}

async function capGet(url: string): Promise<{ ok: boolean; status?: number; body?: string; error?: string }> {
  try {
    const r = await CapacitorHttp.get({ url, connectTimeout: 8000, readTimeout: 8000, responseType: 'text' })
    return { ok: true, status: r.status, body: typeof r.data === 'string' ? r.data.slice(0, 200) : JSON.stringify(r.data).slice(0, 200) }
  } catch (e) {
    return { ok: false, error: e instanceof Error ? e.message : String(e) }
  }
}

function verdict(pass: boolean | null): string {
  return pass === null ? '未判定' : pass ? '通过' : '不通过'
}

export function Probe({ autoRun = false }: { autoRun?: boolean }) {
  const [out, setOut] = useState<Record<string, unknown> | null>(null)
  const [busy, setBusy] = useState(false)
  const [lines, setLines] = useState<string[] | null>(null)

  const run = async () => {
    setBusy(true)
    try {
      const info = await QmProbe.info()
      const good = `https://${info.host}:${info.port}/qm-probe`
      const bad = `https://${info.host}:${info.badPort}/qm-probe`
      const nativeGood = await QmProbe.nativeGet({ which: 'good' })
      const nativeBad = await QmProbe.nativeGet({ which: 'bad' })
      const capGood = await capGet(good)
      const capBad = await capGet(bad)
      const m = /Chrome\/(\d+)/.exec(navigator.userAgent)
      const result = {
        probe_version: 1,
        device: { manufacturer: info.manufacturer, model: info.model, sdk: info.sdkInt, release: info.release },
        webview: { ...info.webview, ua_chrome_major: m ? Number(m[1]) : null },
        biometric: info.biometric,
        battery_unrestricted: info.ignoringBatteryOptimizations,
        private_ca: {
          host: info.host,
          native_trusted_ca: nativeGood,
          native_other_ca: nativeBad,
          capacitor_http_trusted_ca: capGood,
          capacitor_http_other_ca: capBad,
          // 通过的条件：信任的 CA 能连上，别的 CA 被拒。两条都要成立，后一条证明校验没有被关掉。
          pass_native: nativeGood.ok && nativeGood.status === 200 && !nativeBad.ok,
          pass_capacitor_http: capGood.ok && capGood.status === 200 && !capBad.ok,
        },
      }
      setOut(result)
      await QmProbe.report({ text: 'RESULT ' + JSON.stringify(result) })
    } catch (e) {
      const err = { error: e instanceof Error ? e.message : String(e) }
      setOut(err)
      await QmProbe.report({ text: 'RESULT ' + JSON.stringify(err) }).catch(() => undefined)
    } finally {
      setBusy(false)
    }
  }

  // 测试应用一打开就自动跑一遍，电脑上的脚本不用点屏幕就能从系统日志里读到结果。
  const ran = useRef(false)
  useEffect(() => {
    if (autoRun && !ran.current) {
      ran.current = true
      void run()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoRun])

  const ca = out && 'private_ca' in out ? (out.private_ca as { pass_native: boolean; pass_capacitor_http: boolean }) : null
  const bio = out && 'biometric' in out ? (out.biometric as { strong?: string }) : null
  const wv = out && 'webview' in out ? (out.webview as { package?: string; version?: string }) : null

  return (
    <div data-testid="probe">
      <div className="border-b border-line px-gutter pb-2.5 pt-[14px]">
        <h3 className="m-0 text-t2">装机验证</h3>
        <div className="mt-0.5 text-t5 text-sub">只连测试主机，不涉及任何业务数据</div>
      </div>
      <div className="flex gap-1.5 px-gutter py-2">
        <button type="button" disabled={busy} onClick={() => void run()} className="flex-1 rounded-btn border border-accent bg-accent py-2 text-t5 text-on-accent disabled:bg-muted disabled:text-faint">
          {busy ? '正在验证' : '运行三项验证'}
        </button>
      </div>
      {out ? (
        <>
          <Bar tone="fix">
            系统 WebView：{wv?.package ?? '读不到'} {wv?.version ?? ''}
          </Bar>
          <Bar tone="fix">指纹等级 BIOMETRIC_STRONG：{bio?.strong ?? '读不到'}</Bar>
          <Bar tone={ca && ca.pass_native && ca.pass_capacitor_http ? 'fix' : 'amber'}>
            私有 CA（原生通道）：{verdict(ca ? ca.pass_native : null)} · 私有 CA（CapacitorHttp）：
            {verdict(ca ? ca.pass_capacitor_http : null)}
          </Bar>
          <pre className="m-3 overflow-x-auto whitespace-pre-wrap break-all rounded-btn bg-muted p-2 text-t5" data-testid="probe-json">
            {JSON.stringify(out, null, 1)}
          </pre>
        </>
      ) : null}

      <div className="px-gutter pb-1 pt-3 text-t5 tracking-wider text-sub">第四项：后台任务能否过夜</div>
      <p className="px-gutter text-t5 text-sub">
        开始后把应用关掉放一夜。系统每隔一段时间叫醒它记一行时刻。第二天回来看这些行有没有断。
      </p>
      <div className="flex flex-wrap gap-1.5 px-gutter py-2">
        <button type="button" className="rounded-btn border border-line px-2 py-1 text-t5" onClick={() => void QmProbe.overnightStart({ intervalMin: 15 })}>
          开始（15 分钟一次）
        </button>
        <button type="button" className="rounded-btn border border-line px-2 py-1 text-t5" onClick={() => void QmProbe.overnightStart({ intervalMin: 1 })}>
          开始（1 分钟一次，试跑）
        </button>
        <button type="button" className="rounded-btn border border-line px-2 py-1 text-t5" onClick={() => void QmProbe.overnightStop()}>
          停止
        </button>
        <button type="button" className="rounded-btn border border-line px-2 py-1 text-t5" onClick={() => void QmProbe.overnightLog().then((r) => setLines(r.lines))}>
          看记录
        </button>
        <button type="button" className="rounded-btn border border-line px-2 py-1 text-t5" onClick={() => void QmProbe.overnightClear().then(() => setLines([]))}>
          清空记录
        </button>
      </div>
      {lines ? (
        <pre className="m-3 overflow-x-auto whitespace-pre-wrap rounded-btn bg-muted p-2 text-t5" data-testid="overnight-lines">
          {lines.length === 0 ? '还没有记录' : lines.join('\n')}
        </pre>
      ) : null}
    </div>
  )
}
