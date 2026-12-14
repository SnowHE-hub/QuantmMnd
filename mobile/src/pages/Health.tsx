import type { Health as HealthData, HealthStep, LedgerDoc, SyncState } from '../contract/types'
import { vHealth, vLedger } from '../contract/validate'
import { IconAlert, IconCheck, IconCross } from '../components/icons'
import { Card, DocView, Group, RawWords, Row, RowSheet } from '../components/layout'
import { Bar, Dot } from '../components/status'
import { Sheet, Tag } from '../components/ui'
import { shown, shownLabels } from '../copy/display'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { useState } from 'react'
import { hm, md, mdhm, parseTs } from '../util/time'

// 我 · 系统健康（规格 4.9 的结论卡和文字；读 ops/health.json 和 ops/ledger.json）。这一页回答：系统正常吗；不正常的话是哪一环。
// 例外优先：结论卡写"N / M 正常"；只把不正常的环节列出来，正常的收在"查看各环节"里。没有任何执行按钮。
// 电脑写的原因不上页面，收进弹层"电脑上的原话"。

/** 环节的状态点：ok 实心圆，failed 叉，unknown 空心圆，其余三角 */
export function stepTone(s: HealthStep): 'normal' | 'amber' | 'strong' | 'grey' {
  if (s.status === 'ok') return 'normal'
  if (s.status === 'failed') return 'strong'
  if (s.status === 'unknown') return 'grey'
  return 'amber'
}

const STATUS_TEXT: Record<string, string> = { stale: '不是今天的', missing: '缺失', failed: '失败', unknown: '未知', insufficient: '证据不足' }

function StepRow({ s, localZone }: { s: HealthStep; localZone?: string }) {
  const at = parseTs(s.arrived_at)
  const ok = s.status === 'ok'
  const [open, setOpen] = useState(false)
  const line = (
    <>
      <span className="flex min-w-0 items-center">
        <Dot tone={stepTone(s)} />
        <span className="text-ink">{shown(s.title)}</span>
        {shownLabels(s.labels).map((l) => (
          <Tag key={l} className="ml-1.5">
            {l}
          </Tag>
        ))}
      </span>
      <span className="num shrink-0 text-right text-sub">
        {ok ? '' : `${STATUS_TEXT[s.status] ?? s.status} `}
        {at ? (ok ? hm(at, localZone) : mdhm(at, localZone)) : s.last_available ? `最近一次 ${md(s.last_available)}` : ''}
        {at && s.arrived_after_result_visible ? '（晚于结果可见）' : ''}
      </span>
    </>
  )
  if (!ok) {
    // 批次 3（3.2，规格 4.9）：异常的环节整行可点，弹层里是电脑上的完整原话
    return (
      <>
        <button
          type="button"
          data-testid="health-step"
          data-step={s.id}
          data-status={s.status}
          onClick={() => setOpen(true)}
          className="flex min-h-11 w-full items-center justify-between gap-3 rounded-inner border-t border-line px-1 py-2 text-left text-t4 transition-colors hover:bg-muted active:bg-muted"
        >
          {line}
        </button>
        {open ? (
          <Sheet title={shown(s.title)} onClose={() => setOpen(false)} testId="health-step-sheet" raw>
            <p className="m-0">状态：{STATUS_TEXT[s.status] ?? s.status}</p>
            {at ? <p className="num m-0">到达：{mdhm(at, localZone)}</p> : s.last_available ? <p className="num m-0">最近一次：{md(s.last_available)}</p> : null}
            {s.reason ? <p className="m-0">{s.reason}</p> : <p className="m-0">电脑没有写原因。</p>}
          </Sheet>
        ) : null}
      </>
    )
  }
  return (
    <div data-testid="health-step" data-step={s.id} data-status={s.status} className="flex min-h-11 items-center justify-between gap-3 border-t border-line py-2 text-t4">
      {line}
    </div>
  )
}

function quotaText(d: HealthData): string | null {
  const q = d.steps.find((s) => s.id === 'research')?.detail.llm_quota as { day_spent_usd?: number | null; daily_cap_usd?: number | null; temporary_until?: string | null; cap_stopped?: boolean } | null | undefined
  if (!q) return null
  const spent = typeof q.day_spent_usd === 'number' ? q.day_spent_usd.toFixed(2) : '—'
  const cap = typeof q.daily_cap_usd === 'number' ? q.daily_cap_usd.toFixed(2) : '—'
  return `已用 ${spent} / ${cap} 美元${q.temporary_until ? ` · 到期 ${q.temporary_until}` : ''}${q.cap_stopped ? ' · 已触顶' : ''}`
}

export function Health({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<HealthData>(bundle, clock, 'ops', 'health.json', vHealth)
  const ledger = load<LedgerDoc>(bundle, clock, 'ops', 'ledger.json', vLedger)
  const last = parseTs(sync.last_sync_at)
  return (
    <div data-testid="health" data-view={doc.view.kind}>
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => {
          const exempt = d.steps.filter((s) => d.exempt_not_ok.includes(s.id))
          const counted = d.steps.filter((s) => !d.exempt_not_ok.includes(s.id))
          const tone = counted.some((s) => s.status === 'failed') ? 'strong' : counted.some((s) => s.status !== 'ok') || d.stale_trading_days > 0 ? 'amber' : 'normal'
          const nOk = counted.filter((s) => s.status === 'ok').length
          const quota = quotaText(d)
          const bad = d.steps.filter((s) => s.status !== 'ok')
          const good = d.steps.filter((s) => s.status === 'ok')
          const raw = [`电脑写的结论：${d.overall}`, d.expected_day ? `应到的 ${d.expected_day.date} 那一夜：${d.expected_day.reason ?? d.expected_day.status}` : null, ...d.steps.filter((s) => s.reason).map((s) => `${s.title}：${s.reason}`)].filter((x): x is string => Boolean(x))
          return (
            <>
              <Card testId="health-overall" data-tone={tone}>
                <div className="flex items-center gap-2">
                  <span aria-hidden className={`shrink-0 ${tone === 'strong' ? 'text-err' : tone === 'amber' ? 'text-warn' : 'text-accent'}`}>
                    {tone === 'strong' ? <IconCross size={24} /> : tone === 'amber' ? <IconAlert size={24} /> : <IconCheck size={24} strokeWidth={2.2} />}
                  </span>
                  <span className="num text-t1 text-ink" data-testid="health-count">
                    {nOk} / {counted.length} 正常
                  </span>
                </div>
                <div className="num mt-1 text-t4 text-sub">
                  数据日 {md(d.data_date)} · 应到 {md(d.expected_data_date)}
                  {d.stale_trading_days > 0 ? ` · 落后 ${d.stale_trading_days} 个交易日` : ''}
                </div>
                {counted.length > 0 ? (
                  <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-[3px] bg-muted" aria-hidden="true">
                    <div
                      data-testid="health-bar"
                      className={`h-full rounded-[3px] ${tone === 'normal' ? 'bg-accent' : 'bg-s-neutral'}`}
                      style={{ width: `${Math.max(0, Math.min(100, Math.round((nOk / counted.length) * 100)))}%` }}
                    />
                  </div>
                ) : null}
                {bad.length > 0 ? (
                  <div className="mt-2" data-testid="health-bad">
                    {bad.map((s) => (
                      <StepRow key={s.id} s={s} localZone={localZone} />
                    ))}
                  </div>
                ) : null}
                <details data-testid="health-steps" className="mt-1">
                  <summary className="flex min-h-11 cursor-pointer items-center text-t4 text-accent">{bad.length > 0 ? `查看其余 ${good.length} 个正常环节` : '查看各环节'}</summary>
                  {good.map((s) => (
                    <StepRow key={s.id} s={s} localZone={localZone} />
                  ))}
                </details>
              </Card>
              {d.expected_day ? (
                <Bar tone="amber" testId="health-expected-day">
                  应到的 {md(d.expected_day.date)} 那一夜没有正常完成。
                </Bar>
              ) : null}
              {exempt.length > 0 ? (
                <Bar tone="fix" testId="health-exempt">
                  {exempt.map((s) => shown(s.title)).join('、')}不正常，单列在这里，不计入上面的数。
                </Bar>
              ) : null}
              <Group>
                {ledger.data ? (
                  <RowSheet left="账本校验" right={ledger.data.hash_ok ? '通过' : '没有通过'} title="账本校验" testId="ledger-row">
                    {ledger.view.kind === 'stale' ? <p className="m-0">这一块是 {md(ledger.view.asOf)} 的，不是今天的。</p> : null}
                    <dl className="num m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
                      <dt>记录条数</dt>
                      <dd className="m-0 text-right text-ink">{ledger.data.n}</dd>
                      <dt>最新校验码</dt>
                      <dd className="m-0 text-right text-ink">{ledger.data.head ? `${ledger.data.head.slice(0, 8)}…` : '—'}</dd>
                      <dt>来源变动次数</dt>
                      <dd className="m-0 text-right text-ink">{ledger.data.n_drift}</dd>
                      <dt>你的记录条数</dt>
                      <dd className="m-0 text-right text-ink">{ledger.data.n_user_action}</dd>
                    </dl>
                  </RowSheet>
                ) : (
                  <Row left="账本校验" right="没有显示" testId="ledger-missing" />
                )}
                {/* P3-50：额度文字长，放第二行；右边不放长文字，免得窄屏上把标签挤成一字一行 */}
                {quota ? <Row left="外部模型额度" sub={<span className="num">{quota}</span>} testId="quota-row" /> : null}
                <Row left="手机上次同步" right={last ? hm(last, localZone) : '没有同步成功过'} />
              </Group>
              <div className="mx-gutter px-1">
                <RawWords lines={[...raw, ...(!ledger.data && 'reason' in ledger.view ? [`账本：${ledger.view.reason}`] : [])]} label="电脑上的原话" testId="health-raw" />
              </div>
            </>
          )
        }}
      </DocView>
    </div>
  )
}
