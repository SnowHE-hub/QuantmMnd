import type { PillarDim, StockDoc, StockOnList, SyncState } from '../contract/types'
import { vStockDoc } from '../contract/validate'
import { FixedStatement } from '../components/FixedStatement'
import { DocView, PageHead, Row, SecTitle } from '../components/layout'
import { Bar, StatusPill } from '../components/status'
import { load, type Bundle, type Clock } from '../data/snapshot'
import { stockFileOf } from '../data/stocks'

// 个股详情（产品方案 5.2；后端 B5 的 research/stock_<代码>.json）。
// 顺序：页头和固定声明 → 一、为什么在名单上（冻结时的版本）→ 二、四维拆解（当日评分，不是冻结版）→ 三、什么能证明这是错的（三层）。
// 四维合成分旁边固定标"等权占位，未经验证"。没有数据的层写明原因，不留空白。没有走势、没有价位、没有任何金额。

const PILLAR_ORDER = ['fundamental', 'price', 'flow', 'events']

/** 盘前候选卡片细节里页面认得的几项；别的键不显示 */
const DETAIL_LABELS: [string, string, (v: unknown) => string | null][] = [
  ['rank', '排名', (v) => (typeof v === 'number' ? `第 ${v}` : null)],
  ['ens_pct', 'ENS 百分位', (v) => (typeof v === 'number' ? `${Math.round(v * 100)}%` : null)],
  ['industry', '行业', (v) => (typeof v === 'string' ? v : null)],
  ['weight', '建议权重', (v) => (typeof v === 'number' ? `${(v * 100).toFixed(1)}%` : null)],
  ['confidence', '信心', (v) => (typeof v === 'string' ? v : null)],
]

function num(x: number | null, digits = 1): string {
  return x === null ? '—' : x.toFixed(digits)
}

function OnList({ x }: { x: StockOnList }) {
  const d = x.detail
  const composite = typeof d.composite === 'number' ? d.composite : null
  const rows = DETAIL_LABELS.map(([k, label, f]) => [label, f(d[k])] as const).filter(([, v]) => v !== null)
  return (
    <div data-testid="on-list" className="mx-3 my-1.5 rounded-xl border border-line bg-paper px-3 py-2.5 text-[12.5px]">
      <div className="flex justify-between">
        <span className="font-semibold">{x.title}</span>
        <span className="text-xs text-sub">
          {x.action ?? '—'} · {x.freeze_state}
        </span>
      </div>
      <p className="mt-1">{x.rationale ?? '冻结卡片上没有写理由'}</p>
      <p className="num mt-1 text-xs text-sub">
        {rows.map(([l, v]) => `${l} ${v}`).join(' · ')}
        {rows.length > 0 ? ' · ' : ''}证据 {x.evidence_count} 条
      </p>
      {composite !== null ? (
        <p className="num mt-1 text-xs" data-testid="list-composite">
          合成分 {num(composite)} <StatusPill text="等权占位，未经验证" tone="grey" />
        </p>
      ) : null}
    </div>
  )
}

function Dim({ d }: { d: PillarDim }) {
  return (
    <div data-testid="pillar" className="mx-3 my-1.5 rounded-xl border border-line bg-paper px-3 py-2 text-[12.5px]">
      <div className="flex justify-between">
        <span className="font-semibold">{d.name}</span>
        <span className="num text-sub">
          {d.score === null ? '不给分' : `${num(d.score)} 分`} · 覆盖 {d.n_available ?? '—'}
          {d.coverage !== null ? `（${Math.round(d.coverage * 100)}%）` : ''}
        </span>
      </div>
      {d.score !== null ? (
        <div className="mt-1 h-1.5 rounded bg-grey-soft">
          <div className="h-1.5 rounded bg-accent" style={{ width: `${Math.max(0, Math.min(100, d.score))}%` }} />
        </div>
      ) : null}
      {d.score === null ? <p className="mt-1 text-xs text-amber">{d.reason ?? '这一维没有分，电脑没有写原因'}</p> : null}
      {d.drivers.length > 0 ? (
        <table className="num mt-1 w-full text-xs">
          <tbody>
            {d.drivers.map((x) => (
              <tr key={x.feature}>
                <td className="py-0.5 text-sub">{x.feature}</td>
                <td className="py-0.5 text-right">子项分 {x.subscore.toFixed(2)}</td>
                <td className="py-0.5 text-right">方向 {x.direction > 0 ? '正' : x.direction < 0 ? '负' : '中性'}</td>
                <td className="py-0.5 text-right">贡献 {x.contribution.toFixed(1)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : d.score !== null ? (
        <p className="mt-1 text-xs text-sub">没有驱动子项</p>
      ) : null}
    </div>
  )
}

function Layer({ title, testId, children }: { title: string; testId: string; children: React.ReactNode }) {
  return (
    <div data-testid={testId} className="mx-3 my-1.5 rounded-xl border border-line bg-paper px-3 py-2 text-[12.5px]">
      <div className="font-semibold">{title}</div>
      <div className="mt-1 space-y-1">{children}</div>
    </div>
  )
}

function Body({ d }: { d: StockDoc }) {
  const p = d.pillars
  const s = d.wrong_if.stock
  const dims = p ? [...PILLAR_ORDER.filter((k) => k in p.dims), ...Object.keys(p.dims).filter((k) => !PILLAR_ORDER.includes(k))].map((k) => p.dims[k]) : []
  return (
    <>
      <div className="px-[14px] pt-1 text-xs text-sub" data-testid="stock-head">
        {d.ticker} · {d.name ?? '名称缺'} · {p?.industry_sw_l1 ?? '行业：没有四维数据'} · {p ? '在研究池' : '研究池：见下方原因'} · 决策日 {d.decision_date}
      </div>

      <SecTitle>一、为什么在名单上</SecTitle>
      {d.on_lists_note ? <p className="px-[14px] text-xs text-sub">{d.on_lists_note}</p> : null}
      {d.on_lists.length === 0 ? <Bar tone="amber">这只票今天不在任何一段名单上，电脑没有写原因。</Bar> : d.on_lists.map((x) => <OnList key={x.item_id} x={x} />)}
      {d.evidence_note ? <p className="px-[14px] text-xs text-sub">{d.evidence_note}</p> : null}

      <SecTitle>二、四维拆解</SecTitle>
      {d.pillars_source ? <p className="px-[14px] text-xs text-sub">来源：{d.pillars_source}</p> : null}
      {p === null ? (
        <Bar tone="amber" testId="pillars-missing">
          没有四维拆解：{d.pillars_reason ?? '电脑没有写原因'}
        </Bar>
      ) : (
        <div data-testid="pillars">
          <Row
            left="四维合成分"
            right={
              <span className="num" data-testid="composite">
                {num(p.composite_eqw)} <StatusPill text="等权占位，未经验证" tone="grey" />
              </span>
            }
          />
          <p className="px-[14px] text-xs text-sub">{p.composite_note}</p>
          {dims.map((x) => (
            <Dim key={x.name} d={x} />
          ))}
          {p.direction_note ? <p className="px-[14px] text-xs text-sub">{p.direction_note}</p> : null}
          {p.raw_value_note ? <p className="px-[14px] text-xs text-sub">{p.raw_value_note}</p> : null}
        </div>
      )}

      <SecTitle>三、什么能证明这是错的</SecTitle>
      <Layer title="系统层" testId="layer-system">
        {d.wrong_if.system.length === 0 ? <p className="text-amber">系统层没有给出内容，电脑没有写原因。</p> : d.wrong_if.system.map((t) => <p key={t}>{t}</p>)}
      </Layer>
      <Layer title="个股层" testId="layer-stock">
        {s.veto === null ? (
          <p className="text-amber">否决规则：{s.veto_note ?? '给不出，电脑没有写原因'}</p>
        ) : (
          <>
            <p>否决规则命中：{s.veto.hits.length === 0 ? '无' : s.veto.hits.map((h) => h.name).join('、')}</p>
            <p data-testid="veto-unknown">无法核查：{s.veto.unknown.length === 0 ? '无' : s.veto.unknown.map((h) => h.name).join('、')}</p>
            {s.veto.note ? <p className="text-xs text-sub">{s.veto.note}</p> : null}
          </>
        )}
        <p>覆盖率不足的维度：{s.thin_pillars.length === 0 ? (p === null ? '没有四维拆解，给不出' : '无') : s.thin_pillars.join('、')}</p>
        <p>风险标记：{s.risk_flags.length === 0 ? '无' : s.risk_flags.map((f) => f.text).join('、')}</p>
        <p>大脑标记：{s.brain.length === 0 ? '无' : s.brain.map((b) => [b.action, b.rationale].filter(Boolean).join('：')).join('；')}</p>
      </Layer>
      <Layer title="价位层" testId="layer-price">
        {d.wrong_if.price === null || d.wrong_if.price === undefined ? <p className="text-amber">{d.wrong_if.price_note ?? '没有价位层，电脑没有写原因'}</p> : <p>价位层有内容，但这一版手机不显示价位。</p>}
      </Layer>
      {d.wrong_if.mine_note ? <p className="px-[14px] text-xs text-sub">我的层：{d.wrong_if.mine_note}</p> : null}

      <SecTitle>走势</SecTitle>
      <p className="px-[14px] text-xs text-sub">{d.prices_note ?? '没有走势'}</p>
    </>
  )
}

/** 个股详情页。ticker 来自名单；文件名照后端的规则拼 */
export function StockDetail({ bundle, clock, sync, localZone, ticker, onBack }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string; ticker: string; onBack: () => void }) {
  const doc = load<StockDoc>(bundle, clock, 'research', stockFileOf(ticker), vStockDoc)
  return (
    <div data-testid="stock-detail" data-view={doc.view.kind}>
      <button type="button" onClick={onBack} data-testid="stock-back" className="px-[14px] pt-3 text-xs text-accent">
        ‹ 返回
      </button>
      <PageHead title={`个股详情 ${ticker}`} sub="只读 · 不是买卖建议" />
      <FixedStatement />
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {(d) => <Body d={d} />}
      </DocView>
    </div>
  )
}
