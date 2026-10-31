import React, { useEffect, useMemo, useState } from 'react';
import { Moon, BarChart3, PieChart, History, Target, Eye, Swords, Lock } from 'lucide-react';
import { holdingsApi, type Account } from '../../api/holdings';
import {
  isMissing,
  postmarketPaths,
  type Attribution,
  type EvalBlock,
  type FullReview,
  type Hitrates,
  type MarketSection,
  type PmArena,
  type RateSummary,
  type RegimeInfo,
  type Suggestions,
  type Watch,
} from '../../api/postmarket';
import { Panel, PanelState } from '../v2/Panel';
import { DASH, fmtInt, fmtNum, fmtPct, fmtYuan, isNum, toneCls } from '../v2/format';
import { useApi, type ApiState } from '../v2/useApi';

// 盘后复盘中心（F4）：市场回顾 → 持仓盈亏归因（本机）→ 昨日建议对错 → 各维 / 各 Agent 命中率 → 明日观察 → 赛马近期排名（只展示）。
// 全部数字来自 /api/v2/postmarket/ 下的接口（D2）；前端不计算任何盈亏、命中率或价位，缺数据显示 “—” 和接口给的原因。
// 带账户的请求只用账户的数字 id（账户名不进地址栏）；持仓只在本机前端与本机后端之间传。全部是描述性统计，红涨绿跌。
export const RECOMPUTED_LABEL = '按当时数据重算，不是当时页面实际展示的版本；样本小只给计数；描述性，不作策略判定';

/** 已经是百分数的值（接口单位 %）→ “±x.xx%” */
const fmtPts = (v: unknown, digits = 2): string => {
  if (!isNum(v)) return DASH;
  const s = v > 0 ? '+' : v < 0 ? '−' : '';
  return `${s}${Math.abs(v).toFixed(digits)}%`;
};
const dv = (v: unknown) => (isNum(v) ? String(v) : '');
const yuanSigned = (v: unknown) => (isNum(v) ? `${v > 0 ? '+' : ''}${fmtYuan(v, 2)}` : DASH);

const MissingNote: React.FC<{ x: unknown; testid: string; what: string }> = ({ x, testid, what }) =>
  isMissing(x) ? (
    <div className="text-xs text-amber-300" data-testid={testid}>
      {what}：{x.reason}
    </div>
  ) : null;

const src = <T,>(a: ApiState<T>, asOf: string | null | undefined, note?: string) => ({ endpoint: a.endpoint, asOf: asOf ?? null, asOfNote: note, status: a.status, error: a.error, refreshing: a.refreshing });

/** 整页结果里的一部分，包装成面板用的 ApiState（出处、状态、错误都跟整页请求走） */
const part = <K extends keyof FullReview>(full: ApiState<FullReview>, k: K): ApiState<NonNullable<FullReview[K]>> => ({
  endpoint: full.endpoint,
  status: full.status,
  data: (full.data?.[k] ?? null) as NonNullable<FullReview[K]> | null,
  error: full.error,
  refreshing: full.refreshing,
});

export const PostmarketView: React.FC<{ selectedDate: string }> = ({ selectedDate }) => {
  // 等顶部日期选择器给出截面再请求（页面刚打开时日期还是空的；先按 latest 请求一次再按选中日期重来一次，会重复做整页计算）
  const date = selectedDate;
  const accs = useApi<Account[]>(holdingsApi.paths.accounts);
  // 用户没选过时默认第一个账户（与“我的持仓”页一致）。同步算出，不用 effect：否则会先按“无账户”请求一次整页、再按默认账户重来一次
  const [picked, setPicked] = useState<{ id: number | null } | null>(null);
  const acct = picked ? picked.id : (accs.data?.[0]?.id ?? null);
  const accountsReady = accs.status !== 'loading' && accs.status !== 'idle';

  // 一次请求拿整页（账户列表读完后再发，避免先按“无账户”请求一次、再按账户重来一次）
  const full = useApi<FullReview>(accountsReady && date ? postmarketPaths.full(date, acct) : null);
  const market = part(full, 'market') as ApiState<MarketSection>;
  const attr = part(full, 'attribution') as ApiState<Attribution>;
  const sugg = part(full, 'suggestions') as ApiState<Suggestions>;
  const hit = part(full, 'hitrates') as ApiState<Hitrates>;
  const watch = part(full, 'watch') as ApiState<Watch>;
  const arena = part(full, 'arena') as ApiState<PmArena>;
  const shown = full.data?.date;

  return (
    <div className="space-y-4" data-testid="postmarket-view">
      <section className="bg-gradient-to-r from-slate-900 via-[#0c1220] to-slate-900 border border-slate-800 rounded-xl p-4">
        <div className="flex flex-wrap items-center gap-2">
          <Moon className="w-5 h-5 text-sky-400" />
          <h2 className="text-base font-bold text-white">盘后复盘中心</h2>
          <span className="text-xs text-slate-400">
            复盘日 <span className="font-mono text-cyan-300" data-testid="pmr-date">{shown ?? DASH}</span>
            {shown && selectedDate && shown !== selectedDate ? `（所选 ${selectedDate} 不是交易日或晚于数据，接口按之前最近的交易日）` : ''}
          </span>
          <label className="flex items-center gap-1 text-xs text-slate-400 ml-auto">
            账户
            <select
              className="bg-slate-900 border border-slate-700 rounded px-1 py-0.5 text-slate-100"
              data-testid="pmr-account-select"
              value={acct === null ? '' : String(acct)}
              onChange={(e) => setPicked({ id: e.target.value === '' ? null : Number(e.target.value) })}
            >
              <option value="">不指定账户（只看公开部分）</option>
              {(accs.data ?? []).map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}（{a.style_preference}）
                </option>
              ))}
            </select>
          </label>
        </div>
        <p className="mt-2 text-xs text-slate-400 leading-relaxed flex items-start gap-1.5">
          <Lock className="w-3.5 h-3.5 mt-0.5 text-emerald-400 shrink-0" />
          <span>
            全部是描述性统计：样本小，不作策略判定，不据此调整任何规则。持仓盈亏与持仓建议只在本机计算，请求里只带账户的数字 id，不发给任何外部服务、不调用任何模型。
          </span>
        </p>
        {accs.status === 'missing' && (
          <div className="mt-1 text-xs text-amber-300" data-testid="pmr-no-holdings">
            正在服务的后端没有本机持仓接口（{accs.error}），只能看公开部分。
          </div>
        )}
        {full.status === 'loading' && (
          <div className="mt-1 text-xs text-slate-400" data-testid="pmr-loading">
            读取盘后复盘（整页一次请求；昨日建议要按当时数据重算 B4 诊断与 D1 计划，约需十几秒到几十秒）…
          </div>
        )}
        {accs.status === 'error' && (
          <div className="mt-1 text-xs text-rose-300" data-testid="pmr-holdings-error">
            读取本机账户出错（{accs.error}），只能看公开部分。
          </div>
        )}
      </section>

      <MarketPanel api={market} />
      <AttributionPanel api={attr} hasAccount={acct !== null} />
      <SuggestionsPanel api={sugg} />
      <HitratesPanel api={hit} />
      <WatchPanel api={watch} />
      <ArenaPanel api={arena} />
    </div>
  );
};

// ---------------------------------------------------------------------------- 市场回顾
const RegimeLine: React.FC<{ r: RegimeInfo | null | undefined; day: string | undefined; testid: string }> = ({ r, day, testid }) => {
  if (!r || isMissing(r)) return <div className="text-[11px] text-amber-300" data-testid={testid}>市场态势：{(r as { reason?: string })?.reason ?? DASH}</div>;
  const stale = r.date && day && r.date !== day;
  return (
    <div className="text-[11px] text-slate-300" data-testid={testid} data-state={r.state ?? ''} data-date={r.date ?? ''}>
      市场态势 <span className="font-semibold text-white">{r.state_cn ?? r.state ?? DASH}</span>（{r.date ?? DASH}，已持续 {fmtInt(r.days_in_state)} 天）
      {stale && <span className="ml-1 text-amber-300">态势标注只算到 {r.date}，晚于这一天的还没有</span>}
      {r._note && <span className="ml-1 text-slate-500">· {r._note}</span>}
    </div>
  );
};

const MarketPanel: React.FC<{ api: ApiState<MarketSection> }> = ({ api }) => {
  const m = api.data;
  const idx = m && !isMissing(m.indices) ? m.indices : [];
  const b = m && !isMissing(m.breadth) ? m.breadth : null;
  const l = m && !isMissing(m.limits) ? m.limits : null;
  return (
    <Panel testid="pmr-market" icon={<BarChart3 className="w-4 h-4 text-sky-300" />} title="市场回顾" subtitle="指数涨跌（收盘，不含成本）、广度、涨跌停家数与市场态势；红涨绿跌。" sources={[src(api, m?.date)]}>
      <PanelState status={api.status} error={api.error} what="市场回顾" />
      {m && (
        <div className="space-y-2 text-xs">
          <MissingNote x={m.indices} testid="pmr-indices-missing" what="指数" />
          {idx.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-[11px]" data-testid="pmr-indices">
                <thead className="text-slate-500">
                  <tr className="text-left">
                    <th className="px-2 py-1">指数</th>
                    <th className="px-2 text-right">收盘</th>
                    <th className="px-2 text-right">当日</th>
                    <th className="px-2 text-right">近 20 日</th>
                  </tr>
                </thead>
                <tbody>
                  {idx.map((x) => (
                    <tr key={x.code} className="border-t border-slate-800" data-testid="pmr-index-row" data-code={x.code}>
                      <td className="px-2 py-1 text-slate-200">{x.name}</td>
                      <td className="px-2 text-right font-mono" data-testid={`pmr-idx-close-${x.code}`} data-value={dv(x.close)}>{fmtNum(x.close, 2)}</td>
                      <td className={`px-2 text-right font-mono ${toneCls(x.ret_1d)}`} data-testid={`pmr-idx-1d-${x.code}`} data-value={dv(x.ret_1d)}>{fmtPts(x.ret_1d)}</td>
                      <td className={`px-2 text-right font-mono ${toneCls(x.ret_20d)}`} data-testid={`pmr-idx-20d-${x.code}`} data-value={dv(x.ret_20d)}>{fmtPts(x.ret_20d)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <MissingNote x={m.breadth} testid="pmr-breadth-missing" what="广度" />
          {b && (
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-400" data-testid="pmr-breadth">
              {(
                [
                  ['up_share_pct', '上涨占比', 'pct'],
                  ['above_ma20_share_pct', '站上 MA20', 'pct'],
                  ['above_ma60_share_pct', '站上 MA60', 'pct'],
                  ['new_high_20d', '20 日新高', 'int'],
                  ['new_low_20d', '20 日新低', 'int'],
                  ['margin_chg_5d_pct', '两融 5 日变化', 'chg'],
                  ['n', '样本只数', 'int'],
                ] as const
              ).map(([k, label, kind]) => (
                <span key={k}>
                  {label}{' '}
                  <span
                    className={`font-mono ${kind === 'chg' ? toneCls(b[k]) : 'text-slate-100'}`}
                    data-testid={`pmr-breadth-${k}`}
                    data-value={dv(b[k])}
                  >
                    {kind === 'int' ? fmtInt(b[k]) : kind === 'chg' ? fmtPts(b[k]) : isNum(b[k]) ? `${(b[k] as number).toFixed(1)}%` : DASH}
                  </span>
                </span>
              ))}
            </div>
          )}
          <MissingNote x={m.limits} testid="pmr-limits-missing" what="涨跌停" />
          {l && (
            <div className="flex flex-wrap gap-x-4 text-[11px] text-slate-400" data-testid="pmr-limits">
              <span>
                收盘涨停 <span className="font-mono text-rose-400" data-testid="pmr-limit-up" data-value={dv(l.limit_up_close)}>{fmtInt(l.limit_up_close)}</span> 家
              </span>
              <span>
                收盘跌停 <span className="font-mono text-emerald-400" data-testid="pmr-limit-down" data-value={dv(l.limit_down_close)}>{fmtInt(l.limit_down_close)}</span> 家
              </span>
              <span>
                停牌 <span className="font-mono text-slate-200" data-testid="pmr-suspended" data-value={dv(l.suspended)}>{fmtInt(l.suspended)}</span> 家
              </span>
            </div>
          )}
          <RegimeLine r={m.regime as RegimeInfo | null} day={m.date} testid="pmr-regime" />
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 持仓盈亏归因
const GROUP_CN: Record<string, string> = { by_pillar: '按四维综合分（前一交易日、研究池五分位）', by_style: '按风格（60 日年化波动三分位）', by_board: '按板块' };

const AttributionPanel: React.FC<{ api: ApiState<Attribution>; hasAccount: boolean }> = ({ api, hasAccount }) => {
  const a = api.data;
  const ck = a?.checks ?? {};
  return (
    <Panel
      testid="pmr-attribution"
      icon={<PieChart className="w-4 h-4 text-rose-300" />}
      title="持仓当日盈亏归因（本机）"
      subtitle={a?.definition ?? '当日盈亏 = (已实现 + 未实现 + 累计现金红利) 的当日变化'}
      sources={[src(api, a?.date)]}
    >
      {!hasAccount && (
        <div className="text-xs text-slate-400" data-testid="pmr-attr-no-account">
          没有指定本机账户，不显示持仓盈亏。
        </div>
      )}
      <PanelState status={api.status} error={api.error} what="持仓盈亏归因" />
      {a && isMissing(a) && <MissingNote x={a} testid="pmr-attr-missing" what="持仓盈亏归因" />}
      {a && !isMissing(a) && (
        <div className="space-y-3 text-xs">
          <div className="text-sm">
            {a.prev ?? DASH} → {a.date} 当日盈亏{' '}
            <span className={`font-mono font-bold ${toneCls(a.total_day_pnl)}`} data-testid="pmr-attr-total" data-value={dv(a.total_day_pnl)}>
              {yuanSigned(a.total_day_pnl)}
            </span>
          </div>
          <div
            className={`text-[11px] ${ck.passed === true ? 'text-emerald-300' : ck.passed === false ? 'text-rose-300' : 'text-slate-400'}`}
            data-testid="pmr-attr-checks"
            data-passed={ck.passed === undefined || ck.passed === null ? '' : String(ck.passed)}
          >
            恒等式核对（接口）：每种分组的各组之和 − 总盈亏 = 0 →{' '}
            {ck.passed === true ? '通过' : ck.passed === false ? '未通过' : '接口没有给出核对结果'}
            <span className="ml-2 font-mono text-slate-400" data-testid="pmr-attr-check-ticker" data-value={dv(ck.by_ticker_sum_minus_total)}>
              按个股：{fmtNum(ck.by_ticker_sum_minus_total, 2)}
            </span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-[11px]" data-testid="pmr-attr-rows">
              <thead className="text-slate-500">
                <tr className="text-left">
                  <th className="px-2 py-1">股票</th>
                  <th className="px-2 text-right">股数</th>
                  <th className="px-2 text-right">市值</th>
                  <th className="px-2 text-right">当日盈亏</th>
                  <th className="px-2 text-right">未实现变化</th>
                  <th className="px-2 text-right">已实现</th>
                  <th className="px-2 text-right">现金红利</th>
                  <th className="px-2">分组</th>
                </tr>
              </thead>
              <tbody>
                {a.rows.map((r) => (
                  <tr key={r.ticker} className="border-t border-slate-800" data-testid="pmr-attr-row" data-ticker={r.ticker}>
                    <td className="px-2 py-1">
                      <span className="font-mono text-cyan-300">{r.ticker}</span> <span className="text-slate-400">{r.name ?? ''}</span>
                    </td>
                    <td className="px-2 text-right font-mono">{fmtInt(r.shares)}</td>
                    <td className="px-2 text-right font-mono">{fmtYuan(r.market_value, 2)}</td>
                    <td className={`px-2 text-right font-mono ${toneCls(r.day_pnl)}`} data-testid={`pmr-attr-pnl-${r.ticker}`} data-value={dv(r.day_pnl)}>{yuanSigned(r.day_pnl)}</td>
                    <td className={`px-2 text-right font-mono ${toneCls(r.d_unrealized)}`}>{yuanSigned(r.d_unrealized)}</td>
                    <td className={`px-2 text-right font-mono ${toneCls(r.d_realized)}`}>{yuanSigned(r.d_realized)}</td>
                    <td className="px-2 text-right font-mono">{fmtYuan(r.d_dividends, 2)}</td>
                    <td className="px-2 text-slate-500">{[r.by_pillar, r.by_style, r.by_board].filter(Boolean).join(' · ') || DASH}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-3">
            {Object.entries(a.groups ?? {}).map(([g, rows]) => (
              <div key={g} className="rounded border border-slate-800 p-2" data-testid={`pmr-group-${g}`}>
                <div className="text-[11px] text-slate-300 font-semibold">{GROUP_CN[g] ?? g}</div>
                <table className="w-full text-[11px] mt-1">
                  <tbody>
                    {rows.map((x) => (
                      <tr key={x.group} data-testid="pmr-group-row" data-group={x.group}>
                        <td className="py-0.5 text-slate-400">{x.group}</td>
                        <td className={`text-right font-mono ${toneCls(x.day_pnl)}`} data-value={dv(x.day_pnl)}>
                          {yuanSigned(x.day_pnl)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div className="mt-1 text-[10px] text-slate-500" data-testid={`pmr-group-check-${g}`} data-value={dv(ck[`${g}_sum_minus_total`])}>
                  各组之和 − 总盈亏 = <span className="font-mono">{fmtNum(ck[`${g}_sum_minus_total`], 2)}</span>（接口核对）
                </div>
              </div>
            ))}
          </div>
          {(a.pillar_score_date || a.style_definition) && (
            <div className="text-[10px] text-slate-500">
              四维综合分用 {a.pillar_score_date ?? DASH} 的评分；风格：{a.style_definition ?? DASH}
            </div>
          )}
          {a.note && <div className="text-[11px] text-amber-300">{a.note}</div>}
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 昨日建议对错
const Summary: React.FC<{ s: RateSummary | undefined; testid: string }> = ({ s, testid }) => (
  <span className="font-mono" data-testid={testid} data-n={dv(s?.n)} data-hits={dv(s?.hits)} data-rate={dv(s?.rate)}>
    算对 {fmtInt(s?.hits)} / {fmtInt(s?.n)}
    {isNum(s?.rate) ? `（${fmtPct(s.rate, 1, false)}）` : ''}
    {s?.note && <span className="ml-1 font-sans text-amber-300">{s.note}</span>}
  </span>
);

const BLOCK_CN: Record<string, string> = { holdings: 'B4 持仓诊断（本机）', premarket: 'D1 盘前计划的精选候选', formal: '正式日报委托' };

const EvalBlockView: React.FC<{ k: string; b: EvalBlock | undefined; h: number }> = ({ k, b, h }) => {
  if (!b) return null;
  const tid = `pmr-sugg-${h}-${k}`;
  const rcNote = b.recomputed === true ? String(b.recomputed_note ?? '') : null;
  if (isMissing(b))
    return (
      <div className="rounded border border-slate-800 p-2" data-testid={tid} data-status="missing">
        <div className="text-[11px] font-semibold text-slate-300">{BLOCK_CN[k] ?? k}</div>
        <div className="text-[11px] text-amber-300" data-testid={`${tid}-reason`}>
          {b.reason}
        </div>
        {rcNote !== null && <div className="text-[10px] text-slate-500">{rcNote}</div>}
      </div>
    );
  return (
    <div className="rounded border border-slate-800 p-2 space-y-1" data-testid={tid} data-status="ok">
      <div className="flex flex-wrap items-baseline gap-2 text-[11px]">
        <span className="font-semibold text-slate-300">{b.source ?? BLOCK_CN[k] ?? k}</span>
        <Summary s={b.summary} testid={`${tid}-summary`} />
        <span className="text-slate-500">
          入场 {b.entry_date ?? DASH} · 出场 {b.exit_date ?? DASH}
        </span>
      </div>
      {b.rule && <div className="text-[10px] text-slate-500">{b.rule}</div>}
      {b.recomputed && (
        <div className="text-[10px] text-amber-300/90" data-testid={`${tid}-recomputed`}>
          {b.recomputed_note}
        </div>
      )}
      <table className="w-full text-[11px]">
        <tbody>
          {(b.rows ?? []).map((r, i) => (
            <tr key={`${r.ticker}-${i}`} className="border-t border-slate-800" data-testid={`${tid}-row`} data-ticker={r.ticker}>
              <td className="py-0.5 font-mono text-cyan-300">{r.ticker}</td>
              <td className="text-slate-300">{r.action}</td>
              <td className={`text-right font-mono ${toneCls(r.excess_pool)}`} data-value={dv(r.excess_pool)}>
                {fmtPct(r.excess_pool, 2)}
              </td>
              <td className="text-right" data-correct={r.correct === null ? '' : String(r.correct)}>
                {r.correct === true ? '算对' : r.correct === false ? '算错' : r.status && r.status !== 'ok' ? r.status : DASH}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

const SuggestionsPanel: React.FC<{ api: ApiState<Suggestions> }> = ({ api }) => {
  const s = api.data;
  return (
    <Panel
      testid="pmr-suggestions"
      icon={<History className="w-4 h-4 text-amber-300" />}
      title="昨日建议的事后对错"
      subtitle={s?.convention}
      sources={[src(api, s?.date)]}
    >
      <div className="rounded border border-amber-800/60 bg-amber-950/20 p-2 text-[11px] text-amber-200 mb-2" data-testid="pmr-sugg-label">
        {RECOMPUTED_LABEL}
        {s?.disclaimer && <span className="ml-1 text-amber-200/80">（接口：{s.disclaimer}）</span>}
      </div>
      <PanelState status={api.status} error={api.error} what="昨日建议（按当时数据重算，每次约需几十秒）" />
      {s && (
        <div className="space-y-3 text-xs">
          {s.rules && (
            <div className="text-[10px] text-slate-500">
              算对的口径：{Object.entries(s.rules).map(([k, v]) => `${k}：${v}`).join('；')}
            </div>
          )}
          {s.by_horizon.map((hb) => (
            <div key={hb.horizon_td} className="space-y-2" data-testid={`pmr-sugg-h-${hb.horizon_td}`}>
              <div className="text-[11px] text-slate-300 font-semibold">
                {hb.horizon_td} 日后（决策日 {hb.decided ?? DASH}）
                {isMissing(hb) && <span className="ml-2 text-amber-300">{hb.reason}</span>}
              </div>
              <div className="grid grid-cols-1 xl:grid-cols-3 gap-2">
                {(['holdings', 'premarket', 'formal'] as const).map((k) => (
                  <EvalBlockView key={k} k={k} b={hb[k]} h={hb.horizon_td} />
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 命中率
const RateCells: React.FC<{ s: RateSummary; testid: string }> = ({ s, testid }) => (
  <>
    <td className="px-2 text-right font-mono" data-testid={`${testid}-n`} data-value={dv(s.n)}>{fmtInt(s.n)}</td>
    <td className="px-2 text-right font-mono" data-testid={`${testid}-hits`} data-value={dv(s.hits)}>{fmtInt(s.hits)}</td>
    <td className="px-2 text-right font-mono" data-testid={`${testid}-rate`} data-value={dv(s.rate)}>
      {isNum(s.rate) ? fmtPct(s.rate, 1, false) : DASH}
    </td>
    <td className="px-2 text-amber-300">{s.note ?? ''}</td>
  </>
);

const HitratesPanel: React.FC<{ api: ApiState<Hitrates> }> = ({ api }) => {
  const h = api.data;
  const pil = h && !isMissing(h.pillars) ? h.pillars : null;
  const ag = h && !isMissing(h.agents) ? h.agents : null;
  const f7 = h && Array.isArray(h.f7_by_role) ? h.f7_by_role : null;
  return (
    <Panel
      testid="pmr-hitrates"
      icon={<Target className="w-4 h-4 text-emerald-300" />}
      title={`各维 / 各 Agent 命中率（${h?.horizon_td ?? DASH} 日，决策日 ${h?.decided ?? DASH}）`}
      subtitle={h?.disclaimer}
      sources={[src(api, h?.date)]}
    >
      <PanelState status={api.status} error={api.error} what="命中率" />
      {h && (
        <div className="space-y-3 text-xs">
          <div className="text-[11px] text-slate-400">样本不足时只给计数（命中率显示 —，并写明样本数门槛）。</div>
          <MissingNote x={h.pillars} testid="pmr-hit-pillars-missing" what="四维命中率" />
          {pil && (
            <div className="overflow-x-auto">
              <div className="text-[11px] text-slate-300 font-semibold">四维（评分日 {pil.score_date ?? DASH}）：{pil.definition}</div>
              <table className="w-full text-[11px]" data-testid="pmr-hit-pillars">
                <thead className="text-slate-500">
                  <tr className="text-left">
                    <th className="px-2 py-1">维度</th>
                    <th className="px-2 text-right">样本</th>
                    <th className="px-2 text-right">命中</th>
                    <th className="px-2 text-right">命中率</th>
                    <th className="px-2">说明</th>
                    <th className="px-2 text-right">研究池基准</th>
                  </tr>
                </thead>
                <tbody>
                  {(pil.rows ?? []).map((r, i) => (
                    <tr key={r.pillar} className="border-t border-slate-800" data-testid="pmr-hit-pillar-row" data-pillar={r.pillar}>
                      <td className="px-2 py-1 text-slate-200">{r.pillar}</td>
                      <RateCells s={r} testid={`pmr-hit-p${i}`} />
                      <td className="px-2 text-right font-mono" data-testid={`pmr-hit-p${i}-base`} data-value={dv(r.base_rate)}>
                        {isNum(r.base_rate) ? fmtPct(r.base_rate, 1, false) : DASH}（{fmtInt(r.base_n)}）
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <MissingNote x={h.agents} testid="pmr-hit-agents-missing" what="Agent 规则命中率" />
          {ag && (
            <div className="overflow-x-auto">
              <div className="text-[11px] text-slate-300 font-semibold">红队 / 大脑规则：{ag.definition}</div>
              <table className="w-full text-[11px]" data-testid="pmr-hit-agents">
                <tbody>
                  {Object.entries(ag.rules ?? {}).map(([k, r]) => (
                    <tr key={k} className="border-t border-slate-800" data-testid="pmr-hit-agent-row" data-rule={k}>
                      <td className="px-2 py-1 font-mono text-slate-200">{k}</td>
                      <RateCells s={r} testid={`pmr-hit-a-${k}`} />
                      <td className={`px-2 text-right font-mono ${toneCls(r.mean_excess)}`}>平均超额 {fmtPct(r.mean_excess, 2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <MissingNote x={h.f7_by_role} testid="pmr-hit-f7-missing" what="F7 核验率" />
          {f7 && (
            <div className="overflow-x-auto">
              <div className="text-[11px] text-slate-300 font-semibold">F7 各研究角色的声明核验通过率</div>
              <table className="w-full text-[11px]" data-testid="pmr-hit-f7">
                <tbody>
                  {f7.map((r) => (
                    <tr key={r.role} className="border-t border-slate-800" data-testid="pmr-hit-f7-row" data-role={r.role}>
                      <td className="px-2 py-1 font-mono text-slate-200">{r.role}</td>
                      <RateCells s={r} testid={`pmr-hit-f-${r.role}`} />
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 明日观察
const KIND_CN: Record<string, string> = { action: '诊断动作', below_stop: '已低于止损', near_stop: '接近止损' };

const WatchPanel: React.FC<{ api: ApiState<Watch> }> = ({ api }) => {
  const w = api.data;
  const items = w && w.holdings && !isMissing(w.holdings) ? w.holdings.items : [];
  return (
    <Panel
      testid="pmr-watch"
      icon={<Eye className="w-4 h-4 text-sky-300" />}
      title={`明日观察（下一交易日 ${w?.next_session ?? DASH}，看到 ${w?.window_end ?? DASH}）`}
      sources={[src(api, w?.date)]}
    >
      <PanelState status={api.status} error={api.error} what="明日观察" />
      {w && (
        <div className="space-y-2 text-xs">
          <RegimeLine r={w.regime as RegimeInfo | null} day={w.date} testid="pmr-watch-regime" />
          <MissingNote x={w.holdings} testid="pmr-watch-missing" what="持仓相关" />
          {w.holdings && !isMissing(w.holdings) && items.length === 0 && (
            <div className="text-slate-500" data-testid="pmr-watch-empty">
              {fmtInt(w.holdings.n_holdings)} 只持仓里没有需要特别留意的事项（诊断动作、接近止损、已公告的解禁 / 除权除息 / 定期报告）。
            </div>
          )}
          {items.length > 0 && (
            <ul className="space-y-0.5" data-testid="pmr-watch-items">
              {items.map((x, i) => (
                <li key={`${x.ticker}-${i}`} data-testid="pmr-watch-item" data-kind={x.kind} data-ticker={x.ticker}>
                  <span className="font-mono text-cyan-300">{x.ticker}</span> <span className="text-slate-500">[{KIND_CN[x.kind] ?? x.kind}]</span>{' '}
                  <span className="text-slate-200">{x.text}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 赛马近期排名（只展示）
const ArenaPanel: React.FC<{ api: ApiState<PmArena> }> = ({ api }) => {
  const lb = api.data?.leaderboard;
  const ok = lb && !isMissing(lb) ? lb : null;
  const tiers = useMemo(() => Object.entries(ok?.tiers ?? {}).sort((a, b) => Number(a[0]) - Number(b[0])), [ok]);
  const [t, setT] = useState('');
  useEffect(() => {
    if (tiers.length && !tiers.some(([k]) => k === t)) setT(tiers[0][0]);
  }, [tiers, t]);
  const cur = ok?.tiers?.[t];
  return (
    <Panel
      testid="pmr-arena"
      icon={<Swords className="w-4 h-4 text-sky-300" />}
      title={`赛马近 ${ok?.days ?? DASH} 个交易日排名（只展示）`}
      subtitle={api.data?.note}
      actions={
        <div className="flex flex-wrap gap-1 text-[11px]">
          {tiers.map(([k, v]) => (
            <button
              key={k}
              data-testid={`pmr-arena-tab-${k}`}
              onClick={() => setT(k)}
              className={`px-2 py-0.5 rounded border ${k === t ? 'bg-sky-800 border-sky-600 text-white' : 'border-slate-700 text-slate-300'}`}
            >
              {v.label ?? k}
            </button>
          ))}
        </div>
      }
      sources={[src(api, ok?.report ?? null, '赛马报告目录')]}
    >
      <PanelState status={api.status} error={api.error} what="赛马排名" />
      <div className="text-[11px] text-amber-300">描述性：样本很短、未校正多重比较，只作展示，不据此切换任何正式规则（完整结果见“策略实验室 · 多策略赛马”）。</div>
      {lb && isMissing(lb) && <MissingNote x={lb} testid="pmr-arena-missing" what="赛马排名" />}
      {ok && !tiers.length && (
        <div className="text-xs text-amber-300" data-testid="pmr-arena-empty">
          还没有排名：{ok.empty_reason ?? DASH}
        </div>
      )}
      {cur && (
        <table className="w-full text-[11px] mt-2" data-testid="pmr-arena-table" data-tier={t}>
          <tbody>
            {cur.rows.map((r, i) => (
              <tr key={`${r.style}-${r.exit}-${i}`} className="border-t border-slate-800" data-testid="pmr-arena-row" data-style={r.style} data-exit={r.exit}>
                <td className="px-2 py-0.5 text-right font-mono text-slate-400">{fmtInt(r.rank)}</td>
                <td className="px-2 font-mono text-slate-200">{r.style}</td>
                <td className="px-2 font-mono text-slate-300">{r.exit}</td>
                <td className={`px-2 text-right font-mono ${toneCls(r.ret_mean)}`} data-testid={`pmr-arena-ret-${i}`} data-value={dv(r.ret_mean)}>
                  {fmtPct(r.ret_mean)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Panel>
  );
};
