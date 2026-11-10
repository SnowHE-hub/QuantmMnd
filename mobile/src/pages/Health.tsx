import type { Health as HealthData, HealthStep, LedgerDoc, SyncState } from '../contract/types'
import { vHealth, vLedger } from '../contract/validate'
import { DocView, PageHead, Row, SecTitle } from '../components/layout'
import { Bar, StatusPill, StatusTag } from '../components/status'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { md, mdhm, parseTs } from '../util/time'

// 系统健康（产品方案 5.9，站长版）。读 ops/health.json 和 ops/ledger.json。
// 各环节的原话照录，不翻译成好或坏。没有任何执行按钮。

function arrived(s: HealthStep, localZone?: string): string {
  const at = parseTs(s.arrived_at)
  if (!at) return s.last_available ? `最近一次是 ${md(s.last_available)}` : '没有到达时刻'
  return `本地 ${mdhm(at, localZone)} 到${s.arrived_after_result_visible ? '（晚于结果可见）' : ''}`
}

function StepRow({ s, localZone }: { s: HealthStep; localZone?: string }) {
  return (
    <div data-testid="health-step" data-step={s.id} className="border-b border-line px-[14px] py-[9px] text-[13px]">
      <div className="flex justify-between gap-2.5">
        <span>
          {s.title}{' '}
          {s.status === 'ok' ? <StatusPill text="正常" tone="grey" /> : <StatusTag status={s.status} asOf={s.as_of ? md(s.as_of) : null} />}
          {s.labels.map((l) => (
            <StatusPill key={l} text={l} />
          ))}
        </span>
        <span className="shrink-0 text-right text-xs text-sub">{arrived(s, localZone)}</span>
      </div>
      {s.reason ? <div className="mt-0.5 break-all text-xs text-sub">原话：{s.reason}</div> : null}
      <div className="mt-0.5 text-xs text-sub">
        截至 {md(s.as_of)} · 应到 {md(s.expected_as_of)}
      </div>
    </div>
  )
}

function quotaLine(d: HealthData): string | null {
  const q = d.steps.find((s) => s.id === 'research')?.detail.llm_quota as
    | { day_spent_usd?: number | null; daily_cap_usd?: number | null; temporary_until?: string | null; cap_stopped?: boolean }
    | null
    | undefined
  if (!q) return null
  const spent = typeof q.day_spent_usd === 'number' ? q.day_spent_usd.toFixed(2) : '—'
  const cap = typeof q.daily_cap_usd === 'number' ? q.daily_cap_usd.toFixed(2) : '—'
  return `当日已用 ${spent} / 上限 ${cap} 美元${q.temporary_until ? ` · 到期 ${q.temporary_until}` : ''}${q.cap_stopped ? ' · 已触顶' : ''}`
}

export function Health({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<HealthData>(bundle, clock, 'ops', 'health.json', vHealth)
  const ledger = load<LedgerDoc>(bundle, clock, 'ops', 'ledger.json', vLedger)
  return (
    <div data-testid="health" data-view={doc.view.kind}>
      <PageHead title="系统健康" sub="只读 · 这里没有任何执行按钮，处置要在电脑上做" />
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => {
          const exempt = d.steps.filter((s) => d.exempt_not_ok.includes(s.id))
          const quota = quotaLine(d)
          return (
            <>
              <div className="px-[14px] py-3" data-testid="health-overall">
                <div className="text-xs text-sub">整体结论</div>
                <div className="text-[20px] font-semibold">{d.overall}</div>
                <div className="text-xs text-sub">
                  数据日 {md(d.data_date)} · 应到 {md(d.expected_data_date)}
                  {d.stale_trading_days > 0 ? ` · 落后 ${d.stale_trading_days} 个交易日` : ''}
                </div>
              </div>
              {d.expected_day ? (
                <Bar tone="amber" testId="health-expected-day">
                  应到的 {md(d.expected_day.date)} 那一夜：{d.expected_day.reason ?? d.expected_day.status}
                </Bar>
              ) : null}
              {exempt.map((s) => (
                <Bar key={s.id} tone="fix">
                  {s.title}不正常，单列在这里，不计入整体结论：{s.reason ?? '没有写明原因'}
                </Bar>
              ))}
              <SecTitle>各环节（原话照录）</SecTitle>
              {d.steps.map((s) => (
                <StepRow key={s.id} s={s} localZone={localZone} />
              ))}
              <SecTitle>外部模型额度</SecTitle>
              <Row left={quota ?? '当日的研究状态里没有额度信息'} />
            </>
          )
        }}
      </DocView>

      <SecTitle>账本</SecTitle>
      {ledger.data ? (
        <>
          {ledger.view.kind === 'stale' ? <Bar tone="amber">账本这一块是 {md(ledger.view.asOf)} 的，不是今天的。</Bar> : null}
          <Row left="链的哈希复核" right={ledger.data.hash_ok ? '通过' : '没有通过'} />
          <Row left="主链条数" right={<span className="num">{ledger.data.n}</span>} />
          <Row left="链头" right={<span className="num">{ledger.data.head ? `${ledger.data.head.slice(0, 8)}…` : '—'}</span>} />
          <Row left="漂移事件" right={<span className="num">{ledger.data.n_drift}</span>} />
          <Row left="用户动作" right={<span className="num">{ledger.data.n_user_action}</span>} />
          <Row left="手机保存的链头锚" right="还没有做，无法比对" />
        </>
      ) : (
        <Row
          left={
            <>
              <StatusTag status={ledger.view.kind} /> 账本状态没有显示
            </>
          }
          right={'reason' in ledger.view ? ledger.view.reason : ''}
        />
      )}
      <p className="px-[14px] py-2 text-xs text-sub">各任务应在几点完成没有成文的定义，这里不显示这一列。机器心跳要等连通那一侧做好之后才有。</p>
    </div>
  )
}
