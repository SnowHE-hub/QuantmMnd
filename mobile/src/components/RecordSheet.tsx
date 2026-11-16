import { useCallback, useEffect, useRef, useState } from 'react'
import { ExampleTag } from './stock'
import { FALSIFY_TEXT } from '../copy/display'
import { Button } from './ui'
import type { Confidence, Did, FalsifyCode } from '../contract/types'
import type { UiCard } from '../data/today'

// 记录弹层（产品方案 6.2 节）。
// 点了按钮之后有一个撤回窗口，窗口内还没有发出；到点或点"现在提交"才发出。
// 可选的两样（证伪条件、信心）都可以跳过。v1 有意不做自由文字：只有四个预制短语，
// 对应预登记增补 W4 的四个 falsify_code，没有输入框，也就没有文字闸。

export const UNDO_WINDOW_MS = 5000

export const FALSIFY_OPTIONS: { code: FalsifyCode; text: string }[] = [
  // 设计第二轮（规格 4.14.1）：选项的 code 不变，只改显示文字（文字在 copy/display.ts）
  { code: 'below_ma20', text: FALSIFY_TEXT.below_ma20 },
  { code: 'underperform_pool_20d', text: FALSIFY_TEXT.underperform_pool_20d },
  { code: 'downgrade_event', text: FALSIFY_TEXT.downgrade_event },
  { code: 'earnings_miss', text: FALSIFY_TEXT.earnings_miss },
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

/** 补充项的选项：都没有默认值（进来时 aria-pressed 全是 false），可以再点一下取消 */
function Chip({ on, onClick, children }: { on: boolean; onClick: () => void; children: string }) {
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={onClick}
      className={'press min-h-11 min-w-11 rounded-btn border px-3.5 text-t4 ' + (on ? 'border-accent bg-accent-soft font-medium text-ink' : 'border-axis bg-surface text-ink')}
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
  title: titleIn,
}: {
  /** 标题那一句；不给就用卡片自己的 */
  title?: string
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
  const title = titleIn ?? card.title

  const label = 'mt-3 text-t5 text-sub'
  return (
    <div className="scrim-in fixed inset-0 z-20 flex flex-col justify-end bg-scrim" data-testid="record-sheet">
      <div role="dialog" aria-modal="true" aria-label="记录一条决定" className="sheet-in mx-auto max-h-[80%] w-full max-w-[480px] overflow-y-auto rounded-t-sheet bg-surface px-5 pb-[calc(24px+env(safe-area-inset-bottom))] pt-2 shadow-e2">
        <div aria-hidden className="mx-auto mb-3 h-1 w-9 rounded-full bg-axis" />
        <div className="text-t5 text-sub" data-testid="sheet-title">
          {title} · 你实际做了什么？
          {/\d{6}\.(SH|SZ|BJ)/.test(title) ? <ExampleTag /> : null}
        </div>
        {card.merged ? <div className="mt-0.5 text-t5 text-sub">这是合并卡：点一次，对其中 {card.n_items} 项记同一个决定。</div> : null}
        <h2 className="m-0 mt-1.5 text-t2 text-ink">{did}</h2>
        <div className="text-t5 text-sub" data-testid="undo-left">
          {armed ? `${left} 秒内可以撤回` : '先选比例'}
        </div>
        <div className="my-2 h-1.5 overflow-hidden rounded-full bg-muted">
          <i className="block h-full rounded-full bg-accent" style={{ width: `${armed ? Math.round((elapsed / windowMs) * 100) : 0}%` }} />
        </div>

        {needsFraction ? (
          <>
            <div className={label}>照做了多少</div>
            <div className="mt-1.5 flex flex-wrap gap-2" role="group" aria-label="照做了多少">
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

        <div className={label}>什么情况说明我错了（可跳过）</div>
        <div className="mt-1.5 flex flex-wrap gap-2" role="group" aria-label="什么情况说明我错了">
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

        <div className={label}>信心（可跳过）</div>
        <div className="mt-1.5 flex flex-wrap gap-2" role="group" aria-label="信心">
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
          // 这句话不许收进弹层以外的地方藏起来（规格 7.3）：离线时记的还没提交
          <p className="mb-0 mt-3 text-t5 text-warn" data-testid="sheet-offline">
            现在离线。提交后先保存在手机上，联网后自动提交；电脑收到的时刻如果在结果可见之后，这条不计入主指标。
          </p>
        ) : null}

        <div className="mt-4 flex gap-2">
          <Button variant="secondary" onClick={cancel} className="flex-1">
            撤回
          </Button>
          {/* 弹层打开时，这是页面上唯一的实心按钮 */}
          <Button variant="primary" onClick={commit} disabled={!armed} className="flex-1" data-testid="sheet-commit">
            提交
          </Button>
        </div>
      </div>
    </div>
  )
}
