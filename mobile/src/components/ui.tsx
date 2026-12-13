import { createContext, useContext, useEffect, useId, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { IconAlert, IconCheck, IconChevronLeft, IconChevronRight, IconClock, IconCross, IconInbox, IconInfo, IconOffline } from './icons'
import { haptic } from '../app/haptics'
import { useBackLayer } from '../app/backstack'

// 通用组件（设计第二轮，规格第 3 节）。尺寸、颜色、圆角都来自设计令牌。
// 规矩：一页最多一种实心按钮、最多一条横幅；一切可点元素的可点区域不小于 44×44；
// 警告只用琥珀（warn），错误用 err 色描边加叉形图标，不整块填充；不用透明度把东西调淡。

// ---------------------------------------------------------------------------- 标签（3.8）

/** 描边：示例、未经验证、诊断动作；浅底：今日卡右上角的动作；警告：真的需要留意的状态 */
export function Tag({ kind = 'outline', children, testId, className = '' }: { kind?: 'outline' | 'fill' | 'warn'; children: ReactNode; testId?: string; className?: string }) {
  const box = kind === 'warn' ? 'bg-warn-soft text-warn' : kind === 'fill' ? 'bg-muted text-ink' : 'border border-faint text-sub'
  return (
    <span data-testid={testId} data-tag={kind} className={`inline-flex h-5 shrink-0 items-center whitespace-nowrap rounded-tag px-1.5 align-[1px] text-micro ${box} ${className}`}>
      {children}
    </span>
  )
}

// ---------------------------------------------------------------------------- 按钮（3.4）

const BTN: Record<'primary' | 'secondary' | 'text', string> = {
  // 主按钮（实心）：全应用只有今日页待决定卡上的"记录"和记录弹层最后的"提交"
  primary: 'press inline-flex min-h-11 min-w-[84px] items-center justify-center rounded-btn bg-accent px-5 text-t4 font-medium text-on-accent active:bg-accent-press disabled:bg-muted disabled:text-faint',
  // 次按钮（描边）
  secondary: 'press inline-flex min-h-11 min-w-11 items-center justify-center rounded-btn border border-axis bg-surface px-5 text-t4 font-medium text-ink disabled:border-transparent disabled:bg-muted disabled:text-faint',
  // 文字按钮
  text: 'press inline-flex min-h-11 min-w-11 items-center justify-center px-2 text-t4 text-accent disabled:text-faint',
}

/** 三种带文字的按钮。data-btn 给测试数"一页有几个实心按钮" */
export function Button({ variant, className = '', children, ...rest }: { variant: 'primary' | 'secondary' | 'text' } & ButtonHTMLAttributes<HTMLButtonElement> & Record<`data-${string}`, string | undefined>) {
  return (
    <button type="button" {...rest} data-btn={variant} className={`${BTN[variant]} ${className}`}>
      {children}
    </button>
  )
}

/** 图标按钮：44×44，图标 22，辅助色 */
export function IconButton({ label, children, className = '', ...rest }: { label: string } & ButtonHTMLAttributes<HTMLButtonElement> & Record<`data-${string}`, string | undefined>) {
  return (
    <button type="button" aria-label={label} {...rest} data-btn="icon" className={`inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-full text-sub ${className}`}>
      {children}
    </button>
  )
}

// ---------------------------------------------------------------------------- 底部弹层（3.6）

/**
 * 底部弹层：ⓘ 的说明、系统状态、成本口径、电脑上的原话都放这里。
 * 关闭：点遮罩、下拉把手、Esc；说明类弹层底部有一个次按钮"知道了"。打开时焦点进弹层，关闭后回到触发它的按钮。
 * 弹层不改变页面是不是个人页（禁截图的判断在外壳里，和弹层无关）。
 */
export function Sheet({ title, onClose, children, testId = 'sheet', ok = '知道了', raw = false }: { title: string; onClose: () => void; children: ReactNode; testId?: string; /** 底部次按钮的字；null 是不要 */ ok?: string | null; /** 里面是电脑上的原话：禁词扫描不扫 */ raw?: boolean }) {
  const id = useId()
  const box = useRef<HTMLDivElement | null>(null)
  const close = useRef(onClose)
  close.current = onClose
  // 系统返回键先关弹层（P3-5、规格 6.5、M7）
  useBackLayer(() => close.current())
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null
    box.current?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close.current()
    }
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('keydown', onKey)
      if (before && typeof before.focus === 'function' && document.contains(before)) before.focus()
    }
  }, [])
  // 下拉把手：按住往下拖过 48px 就关
  const startY = useRef<number | null>(null)
  return (
    <div className="scrim-in fixed inset-0 z-30 flex flex-col justify-end bg-scrim" data-testid={`${testId}-scrim`} onClick={(e) => (e.target === e.currentTarget ? onClose() : undefined)}>
      <div
        ref={box}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={id}
        data-testid={testId}
        data-raw={raw ? '1' : undefined}
        className="sheet-in mx-auto max-h-[80%] w-full max-w-[480px] overflow-y-auto rounded-t-sheet bg-surface px-5 pb-[calc(24px+env(safe-area-inset-bottom))] pt-2 shadow-e2 outline-none"
      >
        <div
          aria-hidden
          data-testid="sheet-grab"
          className="mx-auto -mt-2 flex h-7 w-24 touch-none items-center justify-center"
          onPointerDown={(e) => (startY.current = e.clientY)}
          onPointerUp={(e) => {
            if (startY.current !== null && e.clientY - startY.current > 48) onClose()
            startY.current = null
          }}
        >
          <span className="h-1 w-9 rounded-full bg-axis" />
        </div>
        <h2 id={id} className="m-0 mb-2 text-t2 text-ink">
          {title}
        </h2>
        <div className="space-y-2.5 text-t4 text-sub">{children}</div>
        {ok !== null ? (
          <Button variant="secondary" className="mt-4 w-full" data-testid="sheet-ok" onClick={onClose}>
            {ok}
          </Button>
        ) : null}
      </div>
    </div>
  )
}

/** ⓘ 按钮：点开对应的底部弹层。一张卡最多一个 */
export function InfoButton({ label, title, children, testId = 'info' }: { /** 读屏标签，写"××说明" */ label: string; title: string; children: ReactNode; testId?: string }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button type="button" aria-label={label} data-testid={testId} data-btn="icon" onClick={() => setOpen(true)} className="-my-3 -mr-3 inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center text-faint">
        <IconInfo size={18} />
      </button>
      {open ? (
        <Sheet title={title} onClose={() => setOpen(false)} testId={`${testId}-sheet`}>
          {children}
        </Sheet>
      ) : null}
    </>
  )
}

/** 文字入口加弹层：点开看一段说明（"成本怎么算""查看电脑上的原话"这类列表行用 RowSheet，见 layout.tsx） */
export function useSheet(): [boolean, () => void, () => void] {
  const [open, setOpen] = useState(false)
  return [open, () => setOpen(true), () => setOpen(false)]
}

// ---------------------------------------------------------------------------- 横幅（3.9）

/** 横幅的轻重：错误 > 陈旧 > 离线 > 其他。一页只画最重的一条，同级取先给的那条 */
// D30：“手机时间不准”排在“数据不是今天的”前面（钟不准时，数据显得旧往往正是钟的原因）
export const RANK = { error: 0, clock: 1, stale: 2, offline: 3, other: 4 } as const

export interface BannerSpec {
  /** 也是测试编号 */
  id: string
  kind: 'warn' | 'err'
  rank: number
  title: string
  /** 说明，最多一句 */
  text?: ReactNode
  icon?: 'alert' | 'cross' | 'offline' | 'clock'
  /** 电脑给的原因。不上页面：横幅上有"查看原因"，点开是"电脑上的原话"弹层 */
  raw?: string
}

const BANNER_ICON = { alert: IconAlert, cross: IconCross, offline: IconOffline, clock: IconClock }

/**
 * 日期整块不折行（复核 R1）："11-30""2026-11-30""11-26 07:12"各包一层 whitespace-nowrap，
 * 窄的弹层、横幅里不会在"11-"和"30"之间断开。只加外层 span，文字一字不改；不是字符串的原样返回。
 */
const DATE_RE = /((?:\d{4}-)?\d{2}-\d{2}(?: \d{2}:\d{2})?)/
export function keepDates(node: ReactNode): ReactNode {
  if (typeof node !== 'string' || !DATE_RE.test(node)) return node
  return node.split(DATE_RE).map((part, i) =>
    i % 2 === 1 ? (
      <span key={i} className="whitespace-nowrap">
        {part}
      </span>
    ) : (
      part
    ),
  )
}

/** 一条横幅。警告：琥珀浅底；错误：卡片底加 1.5px 的 err 描边，不反白 */
export function Banner({ spec }: { spec: BannerSpec }) {
  const [rawOpen, setRawOpen] = useState(false)
  const icon = spec.icon ?? (spec.kind === 'err' ? 'cross' : 'alert')
  const Glyph = BANNER_ICON[icon]
  const tone = spec.kind === 'err' ? 'text-err' : 'text-warn'
  return (
    <div role="status" data-testid={spec.id} data-banner={spec.kind} className={`mx-gutter mb-3 flex gap-2.5 rounded-btn px-3.5 py-3 text-ink ${spec.kind === 'err' ? 'border-1.5 border-err bg-surface' : 'bg-warn-soft'}`}>
      <span data-icon={icon} className={`mt-px shrink-0 ${tone}`}>
        <Glyph size={20} />
      </span>
      <div className="min-w-0 flex-1">
        <div data-testid="banner-title" className={`text-t4 font-medium ${tone}`}>
          {keepDates(spec.title)}
        </div>
        {spec.text ? <div className="mt-0.5 text-t5 text-sub">{keepDates(spec.text)}</div> : null}
        {spec.raw ? (
          <Button variant="text" data-testid="banner-raw" onClick={() => setRawOpen(true)} className="-mb-2 -ml-2">
            查看原因
          </Button>
        ) : null}
      </div>
      {rawOpen && spec.raw ? (
        <Sheet title="电脑上的原话" onClose={() => setRawOpen(false)} testId="banner-raw-sheet" raw>
          <p className="m-0 break-all">{spec.raw}</p>
        </Sheet>
      ) : null}
    </div>
  )
}

/** 外壳一级的横幅候选（写盘失败、没记上的记录、设备被吊销、同步的提示）。页面把自己的候选并进来，只画最重的一条 */
export const ShellBanners = createContext<BannerSpec[]>([])

export function pickBanner(list: (BannerSpec | null | undefined | false)[]): BannerSpec | null {
  let best: BannerSpec | null = null
  for (const b of list) if (b && (best === null || b.rank < best.rank)) best = b
  return best
}

/** 页面把自己的横幅候选交给外壳：落选的那几条要在"系统状态"弹层里列出来（规格 3.9），不能没有去处 */
export const BannerReport = createContext<(own: BannerSpec[]) => void>(() => undefined)

/** 页面顶上的那一条横幅。每一页恰好放一个；own 是这一页自己的候选（陈旧、离线、失败……） */
export function PageBanner({ own = [] }: { own?: (BannerSpec | null | undefined | false)[] }) {
  const shell = useContext(ShellBanners)
  const report = useContext(BannerReport)
  const mine = own.filter((x): x is BannerSpec => Boolean(x))
  // 候选变了才重新上报（按编号、标题、说明比），离开这一页时清掉
  const key = mine.map((m) => `${m.id}|${m.title}|${typeof m.text === 'string' ? m.text : ''}`).join('\n')
  const latest = useRef(mine)
  latest.current = mine
  useEffect(() => {
    report(latest.current)
    return () => report([])
  }, [key, report])
  const b = pickBanner([...shell, ...mine])
  return b ? <Banner spec={b} /> : null
}

// ---------------------------------------------------------------------------- 顶栏（3.1）

export type SysStatus = 'ok' | 'stale' | 'offline' | 'failed' | 'attention'

export const STATUS_LABEL: Record<SysStatus, string> = {
  ok: '系统状态：正常',
  stale: '系统状态：数据不是今天的',
  offline: '系统状态：离线',
  failed: '系统状态：昨夜数据更新失败',
  attention: '系统状态：有内容需要留意',
}

/** 状态按钮里的图形：正常是一个 8px 的强调色圆点；异常换成形状各不相同的图标（不只靠颜色） */
function StatusGlyph({ status }: { status: SysStatus }) {
  if (status === 'ok') return <span data-icon="dot" className="h-2.5 w-2.5 rounded-full bg-accent ring-4 ring-accent-soft" />
  if (status === 'failed') return <span data-icon="cross" className="text-err"><IconCross size={20} /></span>
  if (status === 'offline') return <span data-icon="offline" className="text-warn"><IconOffline size={20} /></span>
  if (status === 'stale') return <span data-icon="alert" className="text-warn"><IconAlert size={20} /></span>
  return <span data-icon="info" className="text-warn"><IconInfo size={20} /></span>
}

export interface TopTitle {
  id: string
  text: string
  testId?: string
}

/**
 * 顶栏：高 56，底色和页面底相同，没有阴影。左边是页面标题；同一个标签页下有兄弟子页时并排写，
 * 当前页 ink、其余 faint，每个都是按钮（页头只有这一层，不再有标题下面的分段控件）。右边是状态按钮。
 * 二级页（个股详情）：左边返回，标题是名称加第二行代码。
 */
export function TopBar({ titles, current, onSelect, status, onStatus, back }: { titles: TopTitle[]; current: string; onSelect?: (id: string) => void; status: SysStatus; onStatus: () => void; back?: { onBack: () => void; title: ReactNode; sub?: ReactNode } }) {
  return (
    <header data-testid="topbar" className="flex h-14 shrink-0 items-center border-b border-line bg-bg pl-gutter pr-1 pt-[env(safe-area-inset-top)]" style={{ boxSizing: 'content-box' }}>
      {back ? (
        <>
          <IconButton label="返回" data-testid="stock-back" onClick={back.onBack} className="-ml-3 text-ink">
            <IconChevronLeft size={22} />
          </IconButton>
          <div data-testid="topbar-title" className="flex min-w-0 flex-1 flex-col">
            <span className="truncate text-t3 font-medium text-ink">{back.title}</span>
            {/* 第二行由调用方自己带样式（t5 辅助色）：不多包一层，代码和名称旁的"示例"标签同在这个标题块里 */}
            {back.sub ?? null}
          </div>
        </>
      ) : (
        <div className="flex min-w-0 flex-1 items-baseline gap-5">
          {titles.map((t) =>
            t.id === current ? (
              <h1 key={t.id} data-testid={t.testId} aria-current="page" className="relative m-0 inline-flex min-h-11 min-w-11 items-center whitespace-nowrap text-t2 text-ink">
                {t.text}
                {titles.length > 1 ? <span aria-hidden className="absolute bottom-1 left-0 right-0 mx-auto h-0.5 w-6 rounded-full bg-accent" /> : null}
              </h1>
            ) : (
              <button
                key={t.id}
                type="button"
                data-testid={t.testId}
                onClick={() => {
                  haptic('light') // 规格 6.3：顶栏子页切换（当前这一页是标题、不是按钮，点不到这里）
                  onSelect?.(t.id)
                }} className="inline-flex min-h-11 min-w-11 items-center whitespace-nowrap text-t2 font-normal text-faint transition-colors hover:text-sub">
                {t.text}
              </button>
            ),
          )}
        </div>
      )}
      <button type="button" data-testid="status-btn" data-status={status} aria-label={STATUS_LABEL[status]} onClick={onStatus} className="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded-full transition-colors hover:bg-muted">
        <StatusGlyph status={status} />
      </button>
    </header>
  )
}

// ---------------------------------------------------------------------------- 空状态（3.10）

/** 空状态：一个图标、一句标题、最多一句说明。不列原因清单 */
export function Empty({ title, text, testId = 'empty-state', children }: { title: string; text?: string; testId?: string; children?: ReactNode }) {
  return (
    <div data-testid={testId} className="mx-gutter mb-3 rounded-card bg-surface px-4 py-7 text-center shadow-e1">
      <span aria-hidden className="mx-auto mb-2.5 flex h-11 w-11 items-center justify-center rounded-full bg-muted text-faint">
        <IconInbox size={22} />
      </span>
      <div className="text-t3 text-ink">{title}</div>
      {text ? <div className="mt-1 text-t4 text-sub">{text}</div> : null}
      {children}
    </div>
  )
}

// ---------------------------------------------------------------------------- 分数条（3.14）

/**
 * 分数条：全应用只留这一种条形。轨道高 6、圆角 3、muted；填充 accent（四维分数）或 s-neutral（子项贡献）。
 * 没有分数：一条 faint 虚线。长度 = value / max，写在 data-value、data-max 上可核对。
 */
export function ScoreBar({ value, max, label, tone = 'accent', testId = 'scorebar' }: { value: number | null; max: number; label: string; tone?: 'accent' | 'neutral'; testId?: string }) {
  if (value === null) {
    return <span role="img" aria-label={label} data-testid={`${testId}-empty`} className="block h-0 w-full border-t border-dashed border-faint" />
  }
  const pct = !(max > 0) || !Number.isFinite(value) ? 0 : Math.max(0, Math.min(100, (Math.abs(value) / max) * 100))
  return (
    <span role="img" aria-label={label} data-testid={testId} data-value={value} data-max={max} className="block h-1.5 w-full overflow-hidden rounded-[3px] bg-muted">
      <span data-bar className={`block h-full rounded-[3px] ${tone === 'neutral' ? 'bg-s-neutral' : 'bg-accent'}`} style={{ width: `${pct}%` }} />
    </span>
  )
}

/** 列表行右端的 ›（18px，faint） */
export function Chevron() {
  return (
    <span aria-hidden className="shrink-0 text-faint">
      <IconChevronRight size={18} />
    </span>
  )
}

/** 对勾（已记录条、正常） */
export function CheckMark({ className = 'text-accent' }: { className?: string }) {
  return (
    <span aria-hidden className={`shrink-0 ${className}`}>
      <IconCheck size={18} strokeWidth={2.2} />
    </span>
  )
}
