import { useCallback, useEffect, useRef, useState } from 'react'
import { ExampleTag } from './stock'
import type { Confidence, Did, FalsifyCode } from '../contract/types'
import type { UiCard } from '../data/today'

// 记录弹层（产品方案 6.2 节）。
// 点了按钮之后有一个撤回窗口，窗口内还没有发出；到点或点"现在提交"才发出。
// 可选的两样（证伪条件、信心）都可以跳过。v1 有意不做自由文字：只有四个预制短语，
// 对应预登记增补 W4 的四个 falsify_code，没有输入框，也就没有文字闸。

export const UNDO_WINDOW_MS = 5000

export const FALSIFY_OPTIONS: { code: FalsifyCode; text: string }[] = [
  { code: 'below_ma20', text: '跌破 MA20' },
  { code: 'underperform_pool_20d', text: '20 日内跑输等权池' },
  { code: 'downgrade_event', text: '出现降仓级事件' },
  { code: 'earnings_miss', text: '下季报不达预告' },
]

const FRACTIONS: { value: number; text: string }[] = [
  { value: 0.25, text: '四分之一' },
  { value: 0.5, text: '一半' },
  { value: 0.75, text: '四分之三' },
]

const CONFIDENCES: Confidence[] = ['低', '中', '高']

export interface Draft {
  did: Did
  fraction?: number
  falsify_code?: FalsifyCode
  confidence?: Confidence
}

function Chip({ on, onClick, children }: { on: boolean; onClick: () => void; children: string }) {
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={onClick}
      className={
        'min-h-11 rounded-full border px-3.5 py-1.5 text-caption font-medium ' +
        (on ? 'border-accent bg-accent-soft text-accent' : 'border-line bg-surface text-ink')
      }
    >
      {children}
    </button>
  )
}

export function RecordSheet({
  card,
  did,
  offline,
  onCancel,
  onCommit,
  windowMs = UNDO_WINDOW_MS,
}: {
  card: UiCard
  did: Did
  offline: boolean
  onCancel: () => void
  onCommit: (draft: Draft) => void
  windowMs?: number
}) {
  const needsFraction = did === '部分照做'
  const [fraction, setFraction] = useState<number | undefined>(undefined)
  const [falsify, setFalsify] = useState<FalsifyCode | undefined>(undefined)
  const [confidence, setConfidence] = useState<Confidence | undefined>(undefined)
  // 每次改动选项，撤回窗口重新开始计，免得选到一半被发出去。
  const [epoch, setEpoch] = useState(0)
  const [elapsed, setElapsed] = useState(0)
  const done = useRef(false)

  const armed = !needsFraction || fraction !== undefined

  const commit = useCallback(() => {
    if (done.current) return
    if (needsFraction && fraction === undefined) return
    done.current = true
    onCommit({ did, fraction, falsify_code: falsify, confidence })
  }, [did, fraction, falsify, confidence, needsFraction, onCommit])

  const cancel = useCallback(() => {
    if (done.current) return
    done.current = true
    onCancel()
  }, [onCancel])

  // 计时器只在选项变化（epoch）时重新开始；父组件重渲染不影响它。
  const commitRef = useRef(commit)
  commitRef.current = commit

  useEffect(() => {
    if (!armed) return
    setElapsed(0)
    const started = Date.now()
    const tick = window.setInterval(() => {
      const e = Date.now() - started
      setElapsed(Math.min(e, windowMs))
      if (e >= windowMs) {
        window.clearInterval(tick)
        commitRef.current()
      }
    }, 100)
    return () => window.clearInterval(tick)
  }, [armed, epoch, windowMs])

  const touch = () => setEpoch((n) => n + 1)
  const left = Math.max(0, Math.ceil((windowMs - elapsed) / 1000))
  const title = card.title

  return (
    <div className="fixed inset-0 z-20 flex flex-col justify-end bg-scrim" data-testid="record-sheet">
      <div
        role="dialog"
        aria-label="记录一条决定"
        className="rounded-t-[20px] bg-surface px-gutter pb-[calc(16px+env(safe-area-inset-bottom))] pt-2 shadow-float"
      >
        <div aria-hidden className="mx-auto mb-2.5 h-1 w-9 rounded-full bg-line" />
        <div className="text-caption text-sub">
          {title} · 你实际做了什么？
          {/\d{6}\.(SH|SZ|BJ)/.test(title) ? <ExampleTag /> : null}
        </div>
        {card.merged ? (
          <div className="mt-0.5 text-caption text-sub">这是合并卡：点一次，对其中 {card.n_items} 条各记一条同样的决定。</div>
        ) : null}
        <div className="mt-1.5 text-section text-ink">
          {did}
          {armed ? (
            <span className="text-caption font-normal text-sub" data-testid="undo-left">
              {' '}
              · {left} 秒内可撤回，这段时间还没有发出
            </span>
          ) : (
            <span className="text-caption font-normal text-sub"> · 先选比例</span>
          )}
        </div>
        <div className="my-2 h-1.5 overflow-hidden rounded-full bg-muted">
          <i
            className="block h-full rounded-full bg-accent"
            style={{ width: `${armed ? Math.round((elapsed / windowMs) * 100) : 0}%` }}
          />
        </div>

        {needsFraction ? (
          <>
            <div className="mt-2 text-caption text-sub">照做了多少</div>
            <div className="mb-2 mt-1 flex flex-wrap gap-[5px]">
              {FRACTIONS.map((f) => (
                <Chip
                  key={f.value}
                  on={fraction === f.value}
                  onClick={() => {
                    setFraction(f.value)
                    touch()
                  }}
                >
                  {f.text}
                </Chip>
              ))}
            </div>
          </>
        ) : null}

        <div className="mt-2 text-caption text-sub">什么情况说明我错了（可跳过）</div>
        <div className="mb-2 mt-1 flex flex-wrap gap-[5px]">
          {FALSIFY_OPTIONS.map((o) => (
            <Chip
              key={o.code}
              on={falsify === o.code}
              onClick={() => {
                setFalsify(falsify === o.code ? undefined : o.code)
                touch()
              }}
            >
              {o.text}
            </Chip>
          ))}
        </div>

        <div className="text-caption text-sub">信心（可跳过）</div>
        <div className="mb-2 mt-1 flex flex-wrap gap-[5px]">
          {CONFIDENCES.map((c) => (
            <Chip
              key={c}
              on={confidence === c}
              onClick={() => {
                setConfidence(confidence === c ? undefined : c)
                touch()
              }}
            >
              {c}
            </Chip>
          ))}
        </div>

        {offline ? (
          <p className="my-1 text-caption text-amber">
            现在联系不上家里的电脑。提交后先放在待发队列里，尚未写入账本；写入时刻以电脑收到为准，可能成为 late。待发的记录会用同一个编号自动重发，直到电脑确认收到。
          </p>
        ) : null}

        <div className="mt-2 flex gap-1.5">
          <button type="button" onClick={cancel} className="flex-1 rounded-btn border border-line bg-muted py-3 text-body font-medium text-ink">
            撤回
          </button>
          <button
            type="button"
            onClick={commit}
            disabled={!armed}
            className="flex-1 rounded-btn bg-accent py-3 text-body font-semibold text-on-accent disabled:opacity-45"
          >
            现在提交
          </button>
        </div>
      </div>
    </div>
  )
}
