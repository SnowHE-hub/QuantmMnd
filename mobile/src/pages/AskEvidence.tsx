import { useEffect, useRef, useState } from 'react'
import { findViolation } from '../contract/privacy'
import { Card, Group, Note, Row, SecTitle } from '../components/layout'
import { Bar } from '../components/status'
import { ExampleTag } from '../components/stock'
import { Tag, TopBar, type SysStatus } from '../components/ui'
import { useBackLayer } from '../app/backstack'
import {
  MAX_QUESTION,
  PRIVACY_HISTORY_REDACTED,
  STATE_TEXT,
  addHistory,
  banners,
  clearHistory,
  isPrivacyStopped,
  outcomeOf,
  pct,
  readHistory,
  type AskView,
} from '../data/assistant'

// C17/C18 问证据（规格 C17、方案 5.10；后端 POST /m/v1/assistant/ask 的 as-1）。不做聊天页：从个股详情底部进来，带上代码和日期。
// 回答页按顺序：状态、回答正文、每条数字声明的徽章、删掉的句子、工具和证据编号、费用（只有比例）、实际发出的请求。

export type Asker = (question: string, code: string, date: string) => AskView | Promise<AskView>

/** 缺省：这个安装包不能联网提问（示例包由 App.tsx 的外壳传入示例回答，示例内容只在那里引用） */
export const NOT_CONNECTED: Asker = () => ({ kind: 'refused', code: 'unreachable', reason: '这个安装包不能联网提问' })

function copyViaExecCommand(text: string): boolean {
  if (typeof document === 'undefined' || !document.body || typeof document.execCommand !== 'function') return false
  const ta = document.createElement('textarea')
  ta.value = text
  ta.setAttribute('readonly', '')
  ta.style.position = 'fixed'
  ta.style.left = '-9999px'
  document.body.appendChild(ta)
  try {
    ta.select()
    return Boolean(document.execCommand('copy'))
  } catch {
    return false
  } finally {
    ta.remove()
  }
}

export function AskResult({ v }: { v: AskView }) {
  const [copyStatus, setCopyStatus] = useState<'idle' | 'copied' | 'failed'>('idle')
  const genRef = useRef(0)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const clearTimer = () => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }
  useEffect(() => {
    genRef.current += 1
    setCopyStatus('idle')
    clearTimer()
    return () => {
      genRef.current += 1
      clearTimer()
    }
  }, [v])
  const bs = banners(v)
  const markCopy = (gen: number, status: 'copied' | 'failed') => {
    if (genRef.current !== gen) return
    setCopyStatus(status)
    clearTimer()
    timerRef.current = setTimeout(() => {
      if (genRef.current === gen) setCopyStatus('idle')
      timerRef.current = null
    }, 2500)
  }
  const copyAnswer = () => {
    if (v.kind !== 'answer' || !v.d.answer) return
    const text = v.d.answer
    const gen = genRef.current
    try {
      const clip = typeof navigator !== 'undefined' ? navigator.clipboard : undefined
      if (clip && typeof clip.writeText === 'function') {
        void Promise.resolve(clip.writeText(text)).then(
          () => markCopy(gen, 'copied'),
          () => markCopy(gen, copyViaExecCommand(text) ? 'copied' : 'failed'),
        )
        return
      }
    } catch {
      // 安全上下文受限或同步抛错时退回 execCommand 兜底
    }
    markCopy(gen, copyViaExecCommand(text) ? 'copied' : 'failed')
  }
  return (
    <div data-testid="ask-result" data-kind={v.kind} data-state={v.kind === 'answer' ? v.d.state : v.code}>
      {bs.map((b) => (
        <Bar key={b} tone="amber" title={STATE_TEXT[b].title} testId={`ask-state-${b}`}>
          {STATE_TEXT[b].text}
        </Bar>
      ))}
      {v.kind === 'refused' ? (
        <Note testId="ask-refused">{v.reason}</Note>
      ) : (
        <>
          {v.d.withheld.length > 0 ? (
            <Note testId="ask-withheld">被扣留的证据：{v.d.withheld.join('、')}</Note>
          ) : null}
          <SecTitle>回答</SecTitle>
          <Card testId="ask-answer" className="border-l-2 border-l-accent">
            <p className="m-0 text-t4 text-ink">{v.d.answer || '没有回答正文。'}</p>
            {v.d.answer ? (
              <div className="mt-2.5 flex justify-end border-t border-line pt-1.5">
                <button
                  type="button"
                  data-testid="ask-copy"
                  onClick={copyAnswer}
                  className="press min-h-11 min-w-11 px-2 text-t5 text-accent"
                >
                  {copyStatus === 'copied' ? '已复制' : copyStatus === 'failed' ? '复制失败' : '复制回答'}
                </button>
              </div>
            ) : null}
          </Card>
          <SecTitle>数字声明</SecTitle>
          {v.d.claims.length === 0 ? (
            <Note testId="ask-no-claims">没有数字声明。</Note>
          ) : (
            <Group testId="ask-claims">
              {v.d.claims.map((c, i) => (
                <Row
                  key={i}
                  testId="ask-claim"
                  left={<span>{c.text}</span>}
                  right={
                    <Tag testId="ask-badge" kind={c.badge === '已核实' ? 'outline' : 'warn'}>
                      {c.badge}
                    </Tag>
                  }
                  sub={c.evidence_ids.length > 0 ? `证据：${c.evidence_ids.join('、')}` : '没有证据'}
                />
              ))}
            </Group>
          )}
          <SecTitle>删掉的句子</SecTitle>
          <Card testId="ask-removed">
            <p className="m-0 text-t4 text-ink">
              删掉 <span className="num">{v.d.removed_count}</span> 句
            </p>
            {v.d.removed.map((s, i) => (
              <p key={i} className="mb-0 mt-1 text-t5 text-sub" data-testid="ask-removed-line">
                {s}
              </p>
            ))}
          </Card>
          <SecTitle>工具和证据</SecTitle>
          <Card testId="ask-tools">
            <p className="m-0 text-t5 text-ink">用到的工具：{v.d.tools_used.length > 0 ? v.d.tools_used.join('、') : '无'}</p>
            <p className="mb-0 mt-1 text-t5 text-sub">证据编号：{v.d.evidence_ids.length > 0 ? v.d.evidence_ids.join('、') : '无'}</p>
          </Card>
          <SecTitle>费用</SecTitle>
          <Card testId="ask-budget">
            <p className="m-0 text-t4 text-ink">
              本次用了今日预算的 <span className="num">{pct(v.d.budget.this_ask_share)}</span>，今日还剩 <span className="num">{pct(v.d.budget.remaining_share)}</span>
            </p>
            {v.d.budget.remaining_share !== null && Number.isFinite(v.d.budget.remaining_share) ? (
              <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-[3px] bg-muted" aria-hidden="true">
                <div
                  data-testid="ask-budget-bar"
                  className="h-full rounded-[3px] bg-s-neutral"
                  style={{ width: `${Math.max(0, Math.min(100, Math.round(v.d.budget.remaining_share * 100)))}%` }}
                />
              </div>
            ) : null}
          </Card>
          {v.d.sent !== null ? (
            <>
              <SecTitle>实际发出的请求</SecTitle>
              <Card testId="ask-sent">
                <details>
                  <summary className="flex min-h-11 cursor-pointer items-center text-t5 text-sub">展开核对：系统提示、你的问题、提供给模型的工具</summary>
                  <pre className="mb-0 mt-2 whitespace-pre-wrap text-t5 text-ink" data-testid="ask-sent-system">{v.d.sent.system}</pre>
                  <pre className="mb-0 mt-2 whitespace-pre-wrap text-t5 text-ink" data-testid="ask-sent-user">{v.d.sent.user}</pre>
                  <p className="mb-0 mt-2 text-t5 text-sub">工具：{v.d.sent.tools.join('、')}</p>
                </details>
              </Card>
            </>
          ) : null}
          {v.d.disclaimer ? <Note>{v.d.disclaimer}</Note> : null}
        </>
      )}
    </div>
  )
}

/** 快捷公开证据提问模板（不引导买卖建议） */
const QUICK_PROMPTS = [
  { label: '支持与反方证据', q: '有哪些支持的公开证据和反方证据？' },
  { label: '最近财报与公告', q: '最近一期财报和公告有哪些关键变化？' },
] as const

export function AskEvidence({
  code,
  name,
  date,
  onBack,
  status = 'ok',
  onStatus = () => undefined,
  ask = NOT_CONNECTED,
}: {
  code: string
  name: string | null
  date: string
  onBack: () => void
  status?: SysStatus
  onStatus?: () => void
  ask?: Asker
}) {
  useBackLayer(onBack)
  const [q, setQ] = useState('')
  const [v, setV] = useState<AskView | null>(null)
  const [busy, setBusy] = useState(false)
  const aliveRef = useRef(true)
  const reqSeqRef = useRef(0)
  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      reqSeqRef.current += 1
    }
  }, [])
  useEffect(() => {
    reqSeqRef.current += 1
    setBusy(false)
    setV(null)
  }, [code, date])
  const ok = !busy && q.trim().length > 0 && q.trim().length <= MAX_QUESTION
  const applyResult = (r: AskView, trimmed: string) => {
    setV(r)
    addHistory({
      at: new Date().toISOString(),
      code,
      date,
      question: isPrivacyStopped(r) || findViolation({ question: trimmed }) !== null ? PRIVACY_HISTORY_REDACTED : trimmed,
      outcome: outcomeOf(r),
    })
  }
  const submit = () => {
    if (!ok) return
    const trimmed = q.trim()
    const ret = ask(q, code, date)
    const isAsync = (x: AskView | Promise<AskView>): x is Promise<AskView> =>
      typeof x === 'object' && x !== null && 'then' in x && typeof (x as PromiseLike<AskView>).then === 'function'
    if (isAsync(ret)) {
      const seq = ++reqSeqRef.current
      setBusy(true)
      void Promise.resolve(ret).then(
        (r) => {
          if (!aliveRef.current || reqSeqRef.current !== seq) return
          setBusy(false)
          applyResult(r, trimmed)
        },
        (err: unknown) => {
          if (!aliveRef.current || reqSeqRef.current !== seq) return
          setBusy(false)
          // 401 revoked：设备已吊销清空，严禁再把提问写回本机历史（Judge R5 P2-A1）
          const rev =
            typeof err === 'object' &&
            err !== null &&
            (err as { httpStatus?: unknown }).httpStatus === 401 &&
            (err as { code?: unknown }).code === 'revoked' &&
            (err as { fromGateway?: unknown }).fromGateway === true
          if (rev) return
          applyResult({ kind: 'refused', code: 'unreachable', reason: '联系不上家里的电脑，没有拿到回答' }, trimmed)
        },
      )
    } else {
      reqSeqRef.current += 1
      setBusy(false)
      applyResult(ret, trimmed)
    }
  }
  return (
    <div data-testid="ask-page" className="slide-in">
      <div className="sticky top-0 z-10">
        <TopBar
          titles={[]}
          current=""
          status={status}
          onStatus={onStatus}
          back={{
            onBack,
            title: (
              <span data-testid="ask-title">
                问证据
                <ExampleTag />
              </span>
            ),
            sub: (
              <span data-testid="ask-sub" className="num truncate text-t5 text-sub">
                {name ? `${name} ` : ''}
                {code} · {date}
              </span>
            ),
          }}
        />
      </div>
      <Card testId="ask-form">
        <div className="mb-2 flex flex-wrap gap-2" data-testid="ask-quick">
          {QUICK_PROMPTS.map((p) => (
            <button
              key={p.label}
              type="button"
              data-testid="ask-quick-btn"
              onClick={() => setQ(p.q)}
              className="min-h-11 min-w-11 rounded-seg bg-muted px-3 text-t5 text-ink"
            >
              {p.label}
            </button>
          ))}
        </div>
        <textarea
          data-testid="ask-input"
          aria-label="问题"
          value={q}
          maxLength={MAX_QUESTION}
          rows={3}
          onChange={(e) => setQ(e.target.value)}
          placeholder="比如：最近一期利润怎么样？有哪些反方证据？"
          className="w-full resize-none rounded-btn border border-line bg-bg p-2.5 text-t4 text-ink outline-none focus:border-accent focus:bg-surface"
        />
        <div className="mt-1.5 flex items-start justify-between gap-2 text-t5 text-sub">
          <p className="m-0">只发问题、代码和日期，不带任何持仓。不回答该不该买卖，只列证据和反方证据。</p>
          <span className="num shrink-0" data-testid="ask-count">
            {q.trim().length}/{MAX_QUESTION}
          </span>
        </div>
        <div className="mt-2.5 flex items-center gap-2">
          <button
            type="button"
            data-testid="ask-submit"
            disabled={!ok}
            onClick={submit}
            className="press min-h-11 min-w-11 rounded-btn border border-accent bg-accent-soft px-4 font-medium text-accent disabled:border-line disabled:bg-muted disabled:text-faint"
          >
            {busy ? '提问中…' : '问'}
          </button>
          {q ? (
            <button
              type="button"
              data-testid="ask-clear"
              onClick={() => setQ('')}
              className="press min-h-11 min-w-11 rounded-btn border border-line bg-surface px-3 text-t5 text-sub"
            >
              清空输入
            </button>
          ) : null}
        </div>
      </Card>
      {v !== null ? <AskResult v={v} /> : null}
    </div>
  )
}

/** “我”标签里的问证据历史：只存在这台手机上 */
export function AskHistory() {
  const [rows, setRows] = useState(() => readHistory())
  return (
    <div data-testid="ask-history">
      <div className="flex items-center justify-between pr-gutter">
        <SecTitle>
          问证据的历史（只存在这台手机上{rows.length > 0 ? ` · ${rows.length} 条` : ''}）
        </SecTitle>
        {rows.length > 0 ? (
          <button
            type="button"
            data-testid="ask-history-clear"
            onClick={() => {
              clearHistory()
              setRows([])
            }}
            className="min-h-11 min-w-11 px-2 text-t5 text-sub"
          >
            清空
          </button>
        ) : null}
      </div>
      {rows.length === 0 ? (
        <Note testId="ask-history-empty">这台手机上没有问证据的记录。</Note>
      ) : (
        <Group>
          {rows.map((r, i) => (
            <Row key={i} testId="ask-history-row" left={<span className="truncate">{r.question}</span>} right={r.outcome} sub={`${r.code} · ${r.date}`} />
          ))}
        </Group>
      )}
    </div>
  )
}
