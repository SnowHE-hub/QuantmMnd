import type { Health as HealthData, HealthStep, LedgerDoc, SyncState } from '../contract/types'
import { vHealth, vLedger } from '../contract/validate'
import { IconAlert, IconCheck, IconCross } from '../components/icons'
import { DocView, Group, Note, PageHead, Row, SecTitle } from '../components/layout'
import { Bar, Dot, StatusPill, StatusTag } from '../components/status'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { md, mdhm, parseTs } from '../util/time'

// 系统健康（产品方案 5.9，站长版）。读 ops/health.json 和 ops/ledger.json。
// 各环节的原话照录，不翻译成好或坏。没有任何执行按钮。
// C10：整体结论做成大号状态卡；每个环节一行，左边状态点（形状区分），右边到达时刻。
// 状态卡的样子只看各环节的 status（不计入整体结论的单列项除外），结论文字照录电脑写的。

function arrived(s: HealthStep, localZone?: string): string {
  const at = parseTs(s.arrived_at)
  if (!at) return s.last_available ? `最近一次是 ${md(s.last_available)}` : '没有到达时刻'
  return `本地 ${mdhm(at, localZone)} 到${s.arrived_after_result_visible ? '（晚于结果可见）' : ''}`
}

/** 环节的状态点：ok 实心圆，failed 叉，unknown 空心圆，其余三角 */
export function stepTone(s: HealthStep): 'normal' | 'amber' | 'strong' | 'grey' {
  if (s.status === 'ok') return 'normal'
  if (s.status === 'failed') return 'strong'
  if (s.status === 'unknown') return 'grey'
  return 'amber'
}

function StepRow({ s, localZone }: { s: HealthStep; localZone?: string }) {
  return (
    <div data-testid="health-step" data-step={s.id} className="border-b border-line px-4 py-3 text-body last:border-b-0">
      <div className="flex items-start justify-between gap-3">
        <span className="flex min-w-0 items-start">
          <span className="mt-[3px]">
            <Dot tone={stepTone(s)} />
          </span>
          <span>
            <span className="font-medium text-ink">{s.title}</span>{' '}
            {s.status === 'ok' ? <StatusPill text="正常" tone="grey" /> : <StatusTag status={s.status} asOf={s.as_of ? md(s.as_of) : null} />}
            {s.labels.map((l) => (
              <StatusPill key={l} text={l} />
            ))}
          </span>
        </span>
        <span className="num shrink-0 text-right text-caption text-sub">{arrived(s, localZone)}</span>
      </div>
      {s.reason ? <div className="ml-[18px] mt-1 break-all text-caption text-sub">原话：{s.reason}</div> : null}
      <div className="num ml-[18px] mt-0.5 text-micro text-faint">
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
          const counted = d.steps.filter((s) => !d.exempt_not_ok.includes(s.id))
          const tone = counted.some((s) => s.status === 'failed') ? 'strong' : counted.some((s) => s.status !== 'ok') || d.stale_trading_days > 0 ? 'amber' : 'normal'
          const box = tone === 'strong' ? 'bg-strong text-on-strong' : tone === 'amber' ? 'bg-amber-soft text-ink' : 'bg-raised text-ink'
          const nOk = counted.filter((s) => s.status === 'ok').length
          const quota = quotaLine(d)
          return (
            <>
              <div className={`mx-gutter mt-2 rounded-card p-4 shadow-card ${box}`} data-testid="health-overall" data-tone={tone}>
                <div className="flex items-center gap-3">
                  <span
                    aria-hidden
                    className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-full ${tone === 'strong' ? 'bg-on-strong text-strong' : tone === 'amber' ? 'bg-surface text-amber' : 'bg-surface text-accent'}`}
                  >
                    {tone === 'strong' ? <IconCross size={24} /> : tone === 'amber' ? <IconAlert size={24} /> : <IconCheck size={24} strokeWidth={2.4} />}
                  </span>
                  <div className="min-w-0">
                    <div className={`text-caption ${tone === 'strong' ? 'text-on-strong' : 'text-sub'}`}>整体结论</div>
                    <div className="text-title">{d.overall}</div>
                  </div>
                </div>
                <div className={`num mt-3 text-caption ${tone === 'strong' ? 'text-on-strong' : 'text-sub'}`}>
                  数据日 {md(d.data_date)} · 应到 {md(d.expected_data_date)}
                  {d.stale_trading_days > 0 ? ` · 落后 ${d.stale_trading_days} 个交易日` : ''}
                </div>
                <div className={`num mt-0.5 text-caption ${tone === 'strong' ? 'text-on-strong' : 'text-sub'}`}>
                  计入结论的环节 {nOk}/{counted.length} 个正常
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
              <Group>
                {d.steps.map((s) => (
                  <StepRow key={s.id} s={s} localZone={localZone} />
                ))}
              </Group>
              <SecTitle>外部模型额度</SecTitle>
              <Group>
                <Row left={quota ?? '当日的研究状态里没有额度信息'} />
              </Group>
            </>
          )
        }}
      </DocView>

      <SecTitle>账本</SecTitle>
      {ledger.data ? (
        <>
          {ledger.view.kind === 'stale' ? <Bar tone="amber">账本这一块是 {md(ledger.view.asOf)} 的，不是今天的。</Bar> : null}
          <Group>
            <Row left="链的哈希复核" right={ledger.data.hash_ok ? '通过' : '没有通过'} />
            <Row left="主链条数" right={<span className="num">{ledger.data.n}</span>} />
            <Row left="链头" right={<span className="num">{ledger.data.head ? `${ledger.data.head.slice(0, 8)}…` : '—'}</span>} />
            <Row left="漂移事件" right={<span className="num">{ledger.data.n_drift}</span>} />
            <Row left="用户动作" right={<span className="num">{ledger.data.n_user_action}</span>} />
            <Row left="手机保存的链头锚" right="还没有做，无法比对" />
          </Group>
        </>
      ) : (
        <Group>
          <Row
            left={
              <>
                <StatusTag status={ledger.view.kind} /> 账本状态没有显示
              </>
            }
            right={'reason' in ledger.view ? ledger.view.reason : ''}
          />
        </Group>
      )}
      <Note>各任务应在几点完成没有成文的定义，这里不显示这一列。机器心跳要等连通那一侧做好之后才有。</Note>
    </div>
  )
}
