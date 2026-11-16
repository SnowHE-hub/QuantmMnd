import { useState, type ReactNode } from 'react'
import type { Status, SyncState } from '../contract/types'
import { statusLabel } from '../contract/viewState'
import { shown } from '../copy/display'
import { md, mdhm, parseTs } from '../util/time'
import { IconAlert, IconCross } from './icons'
import { Chevron, Empty, RANK, Sheet, Tag, type BannerSpec } from './ui'

// 状态的表达（设计第二轮，规格 3.9、4.11–4.13）。覆盖契约第 3 节的六种 status，加上手机自己的离线状态。
// 陈旧、离线、失败各自用三样东西一起表达：顶栏状态图标（形状不同）、横幅（标题说是什么、说明说该怎么办）、受影响的元素本身。
// 这里给出横幅的候选（BannerSpec）；一页最多画一条，由 PageBanner 按"错误 > 陈旧 > 离线 > 其他"挑。
// 警告只用琥珀；错误用 err 色描边加叉形图标，不整块反白，也不用红色（A 股里红是涨）。

const WARN_LABELS = ['晚到', '补建', '重算版', '结果可见后', '定稿后数据有变', '待提交']

/** 状态小标签。琥珀只给真的需要留意的状态；其余是浅底 */
export function StatusPill({ text, tone }: { text: string; tone?: 'grey' | 'amber' }) {
  const t = tone ?? (WARN_LABELS.includes(text) || text.startsWith('缺失') || text === '失败' ? 'amber' : 'grey')
  return (
    <span data-testid="pill" data-tone={t} className="mr-1 inline-block">
      <Tag kind={t === 'amber' ? 'warn' : 'fill'}>{text}</Tag>
    </span>
  )
}

/** 由 status 字段直接得出的标签；ok 不显示。陈旧不做标签（横幅已经说了，同一件事只说一遍） */
export function StatusTag({ status, reason }: { status: Status; asOf?: string | null; reason?: string | null }) {
  if (status === 'stale') return null
  const text = statusLabel(status, null, reason ? shown(reason) : reason)
  return text ? <StatusPill text={text} /> : null
}

// ---------------------------------------------------------------------------- 横幅的候选

/**
 * 陈旧：这是哪一天的内容、是不是今天的、今天应该看到哪天。
 * recordNote（今日页）：后半句跟着卡上的入口走（D21）。已过截止的卡是"补记"，写"现在记录会标为补记"；
 * 没过截止的卡是禁用的"数据未更新"，写"更新后才能记录"；两种都有就两句并成一句。
 */
export function staleSpec(asOf: string | null, expected: string | null, recordNote: false | 'late' | 'wait' | 'both' = false): BannerSpec {
  // 今日页多出的那一句要和卡上的入口说同一件事：已过截止的卡是"补记"，没过截止的卡要等数据更新
  const note = recordNote === 'late' ? '现在记录会标为补记。' : recordNote === 'wait' ? '更新后才能记录。' : recordNote === 'both' ? '没过截止的更新后才能记录，已过截止的现在记录会标为补记。' : ''
  return {
    id: 'stale-bar',
    kind: 'warn',
    rank: RANK.stale,
    title: `这是 ${md(asOf)} 的内容，不是今天的`,
    text: `${expected ? `今天应该看到 ${md(expected)}。` : ''}${note}` || undefined,
  }
}

/** 离线：写明最后同步的时刻。recordNote 为真时写"现在可以先记，联网后自动提交"（今日页） */
export function offlineSpec(sync: SyncState, localZone?: string, recordNote = false): BannerSpec | null {
  if (sync.online) return null
  const at = parseTs(sync.last_sync_at)
  return {
    id: 'offline-bar',
    kind: 'warn',
    rank: RANK.offline,
    icon: 'offline',
    title: '离线',
    text: `${at ? `最后同步 ${mdhm(at, localZone)}。` : '从来没有同步成功过。'}${recordNote ? '现在可以先记，联网后自动提交。' : ''}`,
  }
}

const ERROR_TITLE: Record<'failed' | 'missing' | 'unknown', string> = {
  failed: '这部分内容没有生成',
  missing: '这部分内容暂时没有',
  unknown: '这部分内容的状态不明',
}
const ERROR_TEXT: Record<'failed' | 'missing' | 'unknown', string> = {
  failed: '不显示旧内容。需要在电脑上重新运行。',
  missing: '不显示旧内容。同步之后再看。',
  unknown: '不显示旧内容。同步之后再看。',
}

/** 失败、缺失、未知：页面上只有人话；电脑写的原因在弹层里 */
export function errorSpec(kind: 'failed' | 'missing' | 'unknown', title?: string, text?: string): BannerSpec {
  return { id: 'error-bar', kind: kind === 'failed' ? 'err' : 'warn', rank: RANK.error, title: title ?? ERROR_TITLE[kind], text: text ?? ERROR_TEXT[kind] }
}

// ---------------------------------------------------------------------------- 页面里的块

/**
 * 页面里的一段提示（不是横幅）。批次 2、3 的页面在重做之前用它：
 * amber 是要留意（琥珀浅底）；strong 是出了问题（err 描边加叉）；fix 是普通说明（一行辅助文字，不再有灰色说明条）。
 */
export function Bar({ tone, children, testId, title }: { tone: 'amber' | 'strong' | 'fix'; children: ReactNode; testId?: string; title?: string; icon?: ReactNode }) {
  if (tone === 'fix') {
    return (
      <p data-testid={testId} data-tone="fix" className="mx-gutter mb-3 mt-0 px-1 text-t5 text-sub">
        {title ? `${title}：` : null}
        {children}
      </p>
    )
  }
  const strong = tone === 'strong'
  return (
    <div data-testid={testId} data-tone={tone} className={`mx-gutter mb-3 flex gap-2.5 rounded-btn px-3.5 py-3 text-t5 text-ink ${strong ? 'border-1.5 border-err bg-surface' : 'bg-warn-soft'}`}>
      <span data-icon={strong ? 'cross' : 'alert'} className={`mt-px shrink-0 ${strong ? 'text-err' : 'text-warn'}`}>
        {strong ? <IconCross size={18} /> : <IconAlert size={18} />}
      </span>
      <div className="min-w-0 flex-1">
        {title ? <div className={`text-t4 font-medium ${strong ? 'text-err' : 'text-warn'}`}>{title}</div> : null}
        <div>{children}</div>
      </div>
    </div>
  )
}

/** 空状态（旧名字）。不列原因清单；想看原因的点状态按钮 */
export function EmptyState({ title, lead }: { title: string; lead?: string; reasons?: string[] }) {
  return <Empty title={title} text={lead} />
}

/**
 * 错误态的内容块：失败、缺失、未知。不显示任何旧内容；没有执行按钮。
 * 页面上不写电脑的原话：收进"查看电脑上的原话"的弹层（规格 4.12）。横幅由页面用 errorSpec 给。
 */
export function ErrorState({ kind, reason, detail, rows, children }: { kind: 'failed' | 'missing' | 'unknown'; reason: string; detail?: string | null; /** 排在"原话"前面的几行 */ rows?: ReactNode; barText?: string; children?: ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <div data-testid="error-state" data-kind={kind}>
      <div className="mx-gutter mb-3 overflow-hidden rounded-card bg-surface shadow-e1">
        {rows}
        <button type="button" data-testid="error-raw" onClick={() => setOpen(true)} className="flex min-h-14 w-full items-center justify-between gap-3 px-4 py-2 text-left text-t4 text-ink">
          <span>查看电脑上的原话</span>
          <Chevron />
        </button>
      </div>
      {children}
      {open ? (
        <Sheet title="电脑上的原话" onClose={() => setOpen(false)} testId="error-raw-sheet" raw>
          <p className="m-0 break-all" data-testid="error-reason">
            {reason}
          </p>
          {detail ? <p className="m-0 break-all">{detail}</p> : null}
        </Sheet>
      ) : null}
    </div>
  )
}

/** 某一段缺失时的一行。不拿旧内容顶替 */
export function SectionStateRow({ name, status, reason, unfrozen }: { name: string; status: Status; reason: string | null; /** 这一段当天没有定稿 */ unfrozen?: boolean }) {
  if (status === 'ok') return null
  const label = status === 'stale' ? '不是今天的' : status === 'missing' ? '缺失' : status === 'failed' ? '失败' : status === 'unknown' ? '未知' : '证据不足'
  return (
    <div data-testid="section-state" className="mx-gutter mb-3 flex items-start gap-2 rounded-inner bg-muted px-3 py-2.5 text-t5 text-sub">
      <span className="mt-px shrink-0 text-warn">
        <IconAlert size={16} />
      </span>
      <span>
        {name}：{unfrozen ? '当天没有定稿，' : null}
        {label}
        {reason ? `（${shown(reason)}）` : null}
      </span>
    </div>
  )
}

/** 状态小图标：形状和颜色一起区分，不靠红绿。正常是实心圆，留意是三角，出问题是叉，未知是空心圆 */
export function Dot({ tone }: { tone: 'normal' | 'amber' | 'strong' | 'grey' }) {
  const glyph = tone === 'normal' ? '●' : tone === 'amber' ? '▲' : tone === 'strong' ? '✕' : '○'
  const cls = tone === 'normal' ? 'text-accent' : tone === 'amber' ? 'text-warn-mark' : tone === 'strong' ? 'text-err' : 'text-faint'
  return (
    <span aria-hidden data-testid="dot" data-tone={tone} className={`mr-1.5 inline-block w-3 text-center text-t5 ${cls}`}>
      {glyph}
    </span>
  )
}

