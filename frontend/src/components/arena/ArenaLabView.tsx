import React, { useEffect, useMemo, useState } from 'react';
import { Swords, Scale, LineChart as LineIcon, Table2, Layers, ListOrdered, AlertTriangle } from 'lucide-react';
import {
  arenaPaths,
  MAX_SERIES,
  type ArenaConfigs,
  type Confirmatory,
  type ConfTier,
  type Leaderboard,
  type ReportResp,
  type RunDetail,
  type Runs,
} from '../../api/arena';
import { EChart } from '../common/EChart';
import { Panel, PanelState } from '../v2/Panel';
import { DASH, fmtInt, fmtNum, fmtPct, isNum, toneCls } from '../v2/format';
import { useApi, type ApiState } from '../v2/useApi';
import { alignNav, fmtPp, parseRunKey } from './align';

// 策略实验室 · 多策略赛马（F3）。全部数字来自 /api/v2/arena/ 下的接口（Gamma 的 G3 产物），前端不写死任何结果。
// 页面结构按 V2-G2 的定位：最上面是唯一下结论的确认性比较（K 块 C1–C4，措辞照登记原文），
// 下面的同屏净值、指标表、市场阶段分段、近 20 日排行榜都是描述性结果：未校正多重比较，只能作为待验证的假设；
// 排行榜只展示，页面上没有任何“切换 / 采用”的操作。
export const DESC_NOTE = '描述性结果：未校正多重比较，只能作为待验证的假设（不据此改任何正式规则）。';

const fmtCi = (ci: (number | null)[] | null | undefined) => (Array.isArray(ci) && ci.length === 2 ? `[${fmtPp(ci[0], 1)}, ${fmtPp(ci[1], 1)}]` : DASH);
const fmtP = (v: unknown) => (isNum(v) ? v.toFixed(3) : DASH);
const dv = (v: unknown) => (isNum(v) ? String(v) : '');

export const ArenaLabView: React.FC = () => {
  const conf = useApi<Confirmatory>(arenaPaths.confirmatory);
  const cfgAll = useApi<ArenaConfigs>(arenaPaths.configs(null));
  const tiers = useMemo(
    () => Object.entries(cfgAll.data?.tiers ?? {}).map(([k, v]) => ({ aum: Number(k), label: v.label, primaryN: v.primary_n })).sort((a, b) => a.aum - b.aum),
    [cfgAll.data]
  );
  const [aum, setAum] = useState<number | null>(null);
  useEffect(() => {
    if (tiers.length && (aum === null || !tiers.some((t) => t.aum === aum))) setAum(tiers[0].aum);
  }, [tiers, aum]);
  const labels = useMemo(() => {
    const m: Record<string, string> = {};
    (cfgAll.data?.styles ?? []).forEach((s) => (m[s.key] = s.label));
    (cfgAll.data?.exits ?? []).forEach((e) => (m[e.key] = e.label));
    return m;
  }, [cfgAll.data]);
  const name = (k: string | null | undefined) => (k ? (labels[k] ? `${k} ${labels[k]}` : k) : DASH);

  return (
    <div className="space-y-4" data-testid="arena-view">
      <section className="bg-gradient-to-r from-slate-900 via-[#0c1220] to-slate-900 border border-slate-800 rounded-xl p-4">
        <div className="flex flex-wrap items-center gap-2">
          <Swords className="w-5 h-5 text-sky-400" />
          <h2 className="text-base font-bold text-white">策略实验室 · 多策略赛马</h2>
          <span className="text-xs text-slate-400">
            矩阵批次 <span className="font-mono text-cyan-300" data-testid="ar-batch">{conf.data?.batch ?? DASH}</span> · 报告{' '}
            <span className="font-mono text-slate-300" data-testid="ar-report">{conf.data?.report ?? DASH}</span>
          </span>
        </div>
        <p className="mt-2 text-xs text-slate-400 leading-relaxed">
          同一个按股数记账的模拟器、同一套执行规则与税费下，风格 × 退出规则 × 持股数 × 调仓周期 × 资金档的历史回放（研究方案：docs/work/tasks/V2-G2.md 预登记卡）。
          历史回放的研究结果，不是交易指令；最上面的确认性比较是唯一下结论的部分，其余都是描述性结果。
        </p>
      </section>

      <ConfirmatoryPanel conf={conf} />

      <section className="rounded-xl border border-amber-800/60 bg-amber-950/20 p-3 text-xs text-amber-200 flex flex-wrap items-center gap-3" data-testid="ar-desc-head">
        <AlertTriangle className="w-4 h-4 shrink-0" />
        <span>以下为描述性部分（{DESC_NOTE}）</span>
        <span className="flex items-center gap-1">
          资金档
          {tiers.map((t) => (
            <button
              key={t.aum}
              data-testid={`ar-tier-${t.aum}`}
              onClick={() => setAum(t.aum)}
              className={`px-2 py-0.5 rounded border ${t.aum === aum ? 'bg-sky-800 border-sky-600 text-white' : 'border-slate-700 text-slate-300'}`}
            >
              {t.label}
            </button>
          ))}
          {!tiers.length && <span className="text-slate-400">{cfgAll.status === 'ok' ? '接口没有给出资金档' : DASH}</span>}
        </span>
      </section>
      {cfgAll.status !== 'ok' && !cfgAll.data && <PanelState status={cfgAll.status} error={cfgAll.error} what="赛马矩阵配置（/api/v2/arena/configs）" />}

      {aum !== null && (
        <>
          <NavComparePanel aum={aum} name={name} cfgs={cfgAll} />
          <MetricsPanel aum={aum} name={name} />
          <SegmentsPanel aum={aum} name={name} />
        </>
      )}
      <LeaderboardPanel name={name} />
    </div>
  );
};

const DescNote: React.FC<{ warning?: string | null; testid: string }> = ({ warning, testid }) => (
  <div className="text-[11px] text-amber-300 space-y-0.5" data-testid={testid}>
    <div className="font-semibold">{DESC_NOTE}</div>
    {warning && <div className="text-amber-200/80">接口说明：{warning}</div>}
  </div>
);

// ---------------------------------------------------------------------------- 确认性比较（K 块 C1–C4）
const ConfirmatoryPanel: React.FC<{ conf: ApiState<Confirmatory> }> = ({ conf }) => {
  const c = conf.data;
  const rows = c?.results ?? [];
  const mdes = rows.map((r) => r.mde?.['alpha_0.05']).filter(isNum);
  const mdeTxt = mdes.length ? `${(Math.min(...mdes) * 100).toFixed(1)}–${(Math.max(...mdes) * 100).toFixed(1)}pp` : DASH;
  const statuses = [...new Set(rows.map((r) => r.status ?? DASH))];
  const rw = c?.joint?.romano_wolf;
  const byBlock = c?.joint?.holm_by_block ?? {};
  const blockRejects = Object.entries(byBlock).map(([b, m]) => [b, Object.entries(m ?? {}).filter(([, v]) => v?.reject).map(([k]) => k)] as const);
  return (
    <Panel
      testid="ar-confirmatory"
      icon={<Scale className="w-4 h-4 text-sky-300" />}
      title="确认性比较（K 块：ENS 上加 ATR 跟踪止损 X1 对不加退出 X0）"
      subtitle={c?.note}
      sources={[{ endpoint: conf.endpoint, asOf: c?.meta?.built ?? null, asOfNote: '报告生成时间', status: conf.status, error: conf.error, refreshing: conf.refreshing }]}
    >
      <PanelState status={conf.status} error={conf.error} what="确认性比较" />
      {c && rows.length === 0 && (
        <div className="text-xs text-amber-300" data-testid="ar-conf-empty">
          还没有确认性结果：{c.empty_reason ?? DASH}
        </div>
      )}
      {c && rows.length > 0 && (
        <div className="space-y-3 text-xs">
          <div className="text-sm text-white font-semibold" data-testid="ar-conf-summary" data-n={rows.length}>
            {rows.length} 档{statuses.length === 1 ? `都是“${statuses[0]}”` : `：${rows.map((r) => `${r.id} ${r.status ?? DASH}`).join('；')}`}
          </div>
          <div className="rounded border border-sky-900 bg-sky-950/30 p-2 text-[11px] text-sky-100 space-y-1" data-testid="ar-conf-positioning">
            <div data-testid="ar-conf-caveat">
              历史增量检验，不是独立样本确认；检验功效低（MDE 约年化 <span className="font-mono" data-testid="ar-conf-mde">{mdeTxt}</span>，单侧 α = 0.05），未检测到不等于没有效应。
            </div>
            {c.positioning && <div className="text-sky-200/80">{c.positioning}</div>}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-[11px]" data-testid="ar-conf-table">
              <thead className="text-slate-500">
                <tr className="text-left">
                  <th className="px-2 py-1">编号</th>
                  <th className="px-2">配置</th>
                  <th className="px-2 text-right">θ（年化简单日收益差）</th>
                  <th className="px-2 text-right">单侧 p（MC 误差）</th>
                  <th className="px-2 text-right">Holm 阈值</th>
                  <th className="px-2">Holm</th>
                  <th className="px-2">结论</th>
                  <th className="px-2">双侧 95% / 98.75%（展示用）</th>
                  <th className="px-2">共同样本</th>
                  <th className="px-2 text-right">MDE（α 0.05）</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <ConfRow key={r.id} r={r} />
                ))}
              </tbody>
            </table>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-[11px]" data-testid="ar-conf-estimands">
              <thead className="text-slate-500">
                <tr className="text-left">
                  <th className="px-2 py-1">编号</th>
                  <th className="px-2 text-right">年化复利差</th>
                  <th className="px-2 text-right">终值财富差（每 1 元）</th>
                  <th className="px-2 text-right">最大回撤差</th>
                  <th className="px-2 text-right">平均现金差</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id} className="border-t border-slate-800" data-testid="ar-est-row" data-id={r.id}>
                    <td className="px-2 py-1 font-mono">{r.id}</td>
                    <td className={`px-2 text-right font-mono ${toneCls(r.estimands?.cagr_diff)}`} data-testid={`ar-est-cagr-${r.id}`} data-value={dv(r.estimands?.cagr_diff)}>{fmtPp(r.estimands?.cagr_diff)}</td>
                    <td className={`px-2 text-right font-mono ${toneCls(r.estimands?.terminal_wealth_diff)}`} data-testid={`ar-est-tw-${r.id}`} data-value={dv(r.estimands?.terminal_wealth_diff)}>{fmtNum(r.estimands?.terminal_wealth_diff, 3)}</td>
                    <td className="px-2 text-right font-mono" data-testid={`ar-est-mdd-${r.id}`} data-value={dv(r.estimands?.max_drawdown_diff)}>{fmtPp(r.estimands?.max_drawdown_diff)}</td>
                    <td className="px-2 text-right font-mono" data-testid={`ar-est-cash-${r.id}`} data-value={dv(r.estimands?.avg_cash_diff)}>{fmtPp(r.estimands?.avg_cash_diff)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="text-[10px] text-slate-500 mt-1">θ 的区间不是年化复利差或终值的区间；最大回撤差为负表示 X1 的回撤更深（两臂都是负数回撤相减）。</div>
          </div>
          <div className="text-[11px] text-slate-400 space-y-0.5" data-testid="ar-conf-sensitivity">
            <div>
              Romano–Wolf / max-T step-down 拒绝的档：<span className="font-mono text-slate-200" data-testid="ar-conf-rw">{rw ? (rw.rejected?.length ? rw.rejected.join('、') : '无') : DASH}</span>
            </div>
            <div>
              不同块长下 Holm 拒绝的档：
              {blockRejects.length
                ? blockRejects.map(([b, xs]) => (
                    <span key={b} className="ml-2 font-mono" data-testid={`ar-conf-block-${b}`} data-rejected={xs.join(',')}>
                      {b}：{xs.length ? xs.join('、') : '无'}
                    </span>
                  ))
                : DASH}
            </div>
          </div>
          {c.rules && (
            <details className="text-[11px] text-slate-400">
              <summary className="cursor-pointer text-slate-300">判定规则（登记后改动 5，原文）</summary>
              <pre className="mt-1 whitespace-pre-wrap font-sans leading-relaxed" data-testid="ar-conf-rules">{c.rules}</pre>
            </details>
          )}
        </div>
      )}
    </Panel>
  );
};

const ConfRow: React.FC<{ r: ConfTier }> = ({ r }) => {
  const m = r.main;
  const d = r.diagnostics;
  return (
    <>
      <tr className="border-t border-slate-800 align-top" data-testid="ar-conf-row" data-id={r.id}>
        <td className="px-2 py-1 font-mono text-slate-200">{r.id}</td>
        <td className="px-2 text-slate-300">
          {r.tier} / N = {r.spec?.n ?? DASH} / {r.spec?.boards ?? DASH}
          {r.valid === false && <span className="ml-1 text-amber-300">（失效）</span>}
        </td>
        <td className={`px-2 text-right font-mono ${toneCls(m?.theta)}`} data-testid={`ar-conf-theta-${r.id}`} data-value={dv(m?.theta)}>
          {fmtPp(m?.theta)}
        </td>
        <td className="px-2 text-right font-mono" data-testid={`ar-conf-p-${r.id}`} data-value={dv(m?.p_one_sided)}>
          {fmtP(m?.p_one_sided)}（{isNum(m?.p_mc_se) ? m.p_mc_se.toFixed(4) : DASH}）
        </td>
        <td className="px-2 text-right font-mono" data-testid={`ar-conf-holm-th-${r.id}`} data-value={dv(r.holm?.threshold)}>
          {isNum(r.holm?.threshold) ? r.holm.threshold.toFixed(4) : DASH}
        </td>
        <td className="px-2" data-testid={`ar-conf-holm-${r.id}`} data-reject={r.holm ? String(Boolean(r.holm.reject)) : ''}>
          {r.holm ? (r.holm.reject ? '拒绝 H0' : '不拒绝') : DASH}
        </td>
        <td className="px-2 font-semibold text-white" data-testid={`ar-conf-status-${r.id}`}>
          {r.status ?? DASH}
        </td>
        <td className="px-2 font-mono text-slate-300">
          <span data-testid={`ar-conf-ci95-${r.id}`}>{fmtCi(m?.ci95)}</span> / <span data-testid={`ar-conf-ci9875-${r.id}`}>{fmtCi(m?.['ci98.75'])}</span>
        </td>
        <td className="px-2 font-mono text-slate-400" data-testid={`ar-conf-sample-${r.id}`}>
          {d?.common_start ?? DASH} ~ {d?.common_end ?? DASH}（{fmtInt(d?.n_days ?? m?.n_days)} 天）
        </td>
        <td className="px-2 text-right font-mono" data-testid={`ar-conf-mde-${r.id}`} data-value={dv(r.mde?.['alpha_0.05'])}>
          {fmtPp(r.mde?.['alpha_0.05'], 1).replace('+', '')}
        </td>
      </tr>
      <tr data-testid="ar-conf-conclusion" data-id={r.id}>
        <td />
        <td colSpan={9} className="px-2 pb-1 text-[11px] text-slate-300" data-testid={`ar-conf-conclusion-${r.id}`}>
          {r.conclusion ?? DASH}
        </td>
      </tr>
    </>
  );
};

// ---------------------------------------------------------------------------- 同屏净值
const SeriesLoader: React.FC<{ k: string; onState: (k: string, s: ApiState<RunDetail>) => void }> = ({ k, onState }) => {
  const s = useApi<RunDetail>(arenaPaths.run(k));
  useEffect(() => onState(k, s), [k, s, onState]);
  return null;
};

const PALETTE = ['#38bdf8', '#a78bfa', '#f59e0b', '#22d3ee', '#f472b6', '#94a3b8'];
const FIELDS = ['window', 'style', 'exit', 'n', 'step', 'phase'] as const;
type Field = (typeof FIELDS)[number];
const FIELD_CN: Record<Field, string> = { window: '窗口', style: '风格', exit: '退出', n: '持股数', step: '调仓步长', phase: '相位' };

const EMPTY_PICK: Record<Field, string> = { window: '', style: '', exit: '', n: '', step: '', phase: '' };

const NavComparePanel: React.FC<{ aum: number; name: (k?: string | null) => string; cfgs: ApiState<ArenaConfigs> }> = ({ aum, name, cfgs }) => {
  // 选项来自页面已经读过的登记组合（/configs，约 210 KB），不为下拉框去拉 1 MB 的全部运行指标（F3 Judge B1）；
  // 矩阵有没有结果只用一个轻量的 /runs 探一下（ENS × X0 这几十个运行），具体组合加入对比后才请求 /run/{key}
  const runs = useApi<Runs>(arenaPaths.runs(aum, 'ENS', 'X0'));
  const list = useMemo(() => (cfgs.data?.configs ?? []).filter((c) => c.aum === aum), [cfgs.data, aum]);
  const keys = useMemo(() => new Set(list.map((c) => c.key)), [list]);
  const opts = useMemo(() => {
    const o: Record<Field, string[]> = { window: [], style: [], exit: [], n: [], step: [], phase: [] };
    for (const c of list) for (const f of FIELDS) if (!o[f].includes(String(c[f]))) o[f].push(String(c[f]));
    return o;
  }, [list]);
  // 用户选过的下拉值放在 pick 里；没选过的字段用第一个登记组合的值作默认（数据到达不会覆盖用户已改的值）
  const [pick, setPick] = useState<Record<Field, string>>(EMPTY_PICK);
  const [sel, setSel] = useState<string[]>([]);
  const [states, setStates] = useState<Record<string, ApiState<RunDetail>>>({});
  useEffect(() => {
    // 只在资金档变化时清空（换档后组合 key 全变了）
    setSel([]);
    setStates({});
    setPick(EMPTY_PICK);
  }, [aum]);
  const c0 = list[0];
  const eff = Object.fromEntries(FIELDS.map((f) => [f, pick[f] || (c0 ? String(c0[f]) : '')])) as Record<Field, string>;
  const boards = c0?.boards ?? '';
  const candidate = `${eff.window}_${eff.style}_${eff.exit}_n${eff.n}_s${eff.step}_p${eff.phase}_${aum}_${boards}`;
  const exists = keys.has(candidate);
  const full = sel.length >= MAX_SERIES;
  const onState = React.useCallback((k: string, s: ApiState<RunDetail>) => setStates((m) => (m[k] === s ? m : { ...m, [k]: s })), []);
  const loaded = sel.filter((k) => states[k]?.status === 'ok' && states[k]?.data);
  const al = useMemo(() => alignNav(loaded.map((k) => ({ key: k, nav: states[k].data!.nav }))), [loaded.join('|'), states]); // eslint-disable-line react-hooks/exhaustive-deps
  const option = useMemo(
    () => ({
      grid: { left: 48, right: 16, top: 28, bottom: 28 },
      legend: { top: 0, textStyle: { color: '#cbd5e1', fontSize: 10 }, type: 'scroll' },
      tooltip: { trigger: 'axis', valueFormatter: (v: number) => (Number.isFinite(v) ? v.toFixed(4) : DASH) },
      xAxis: { type: 'category', data: al.dates, axisLabel: { color: '#94a3b8', fontSize: 10 } },
      yAxis: { type: 'value', scale: true, axisLabel: { color: '#94a3b8', fontSize: 10 }, splitLine: { lineStyle: { color: '#1e293b' } } },
      series: loaded.map((k, i) => ({ name: k, type: 'line', showSymbol: false, lineStyle: { width: 1.5 }, color: PALETTE[i % PALETTE.length], data: al.series[k] ?? [] })),
    }),
    [al, loaded.join('|')] // eslint-disable-line react-hooks/exhaustive-deps
  );
  return (
    <Panel
      testid="ar-nav"
      icon={<LineIcon className="w-4 h-4 text-sky-300" />}
      title={`同屏净值（最多 ${MAX_SERIES} 个组合）`}
      subtitle="横轴为交易日，只画所有选中组合都有总资产的共同区间；每条曲线以共同起点那天的总资产为 1。区间收益红涨绿跌。"
      sources={[
        { endpoint: cfgs.endpoint, asOf: null, asOfNote: '登记的组合（选项来源）', status: cfgs.status, error: cfgs.error, refreshing: cfgs.refreshing },
        { endpoint: runs.endpoint, asOf: runs.data?.batch ?? null, asOfNote: '矩阵批次（只用来判断有没有结果）', status: runs.status, error: runs.error, refreshing: runs.refreshing },
        ...sel.map((k) => ({ endpoint: states[k]?.endpoint ?? `/api${arenaPaths.run(k)}`, asOf: states[k]?.data?.summary?.metrics?.end ?? null, status: states[k]?.status, error: states[k]?.error })),
      ]}
    >
      {sel.map((k) => (
        <SeriesLoader key={k} k={k} onState={onState} />
      ))}
      <DescNote testid="ar-nav-note" warning={runs.data?.note} />
      <PanelState status={runs.status} error={runs.error} what="运行列表" />
      {runs.data && runs.data.n === 0 && (
        <div className="text-xs text-amber-300 mt-2" data-testid="ar-nav-empty">
          没有可比较的运行：{runs.data.empty_reason ?? DASH}
        </div>
      )}
      <PanelState status={cfgs.status} error={cfgs.error} what="登记的组合（/configs）" />
      {runs.data && runs.data.n > 0 && list.length > 0 && (
        <div className="space-y-2 text-xs mt-2">
          <div className="flex flex-wrap items-center gap-2" data-testid="ar-nav-picker">
            {FIELDS.map((f) => (
              <label key={f} className="flex items-center gap-1 text-slate-400">
                {FIELD_CN[f]}
                <select
                  className="bg-slate-900 border border-slate-700 rounded px-1 py-0.5 text-slate-100"
                  data-testid={`ar-pick-${f}`}
                  value={eff[f]}
                  onChange={(e) => setPick((p) => ({ ...p, [f]: e.target.value }))}
                >
                  {opts[f].map((v) => (
                    <option key={v} value={v}>
                      {f === 'style' || f === 'exit' ? name(v) : v}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            <button
              data-testid="ar-nav-add"
              data-candidate={candidate}
              disabled={!exists || full || sel.includes(candidate)}
              onClick={() => setSel((s) => (s.includes(candidate) || s.length >= MAX_SERIES ? s : [...s, candidate]))}
              className="px-2 py-0.5 rounded border border-sky-700 text-sky-200 disabled:opacity-40"
            >
              加入对比
            </button>
            <span className="text-slate-500" data-testid="ar-nav-pick-msg">
              {!exists ? '这个组合不在矩阵里（不是登记的组合）' : sel.includes(candidate) ? '已在对比里' : full ? `已选 ${MAX_SERIES} 个，先移除一个` : ''}
            </span>
          </div>
          {sel.length === 0 ? (
            <div className="text-slate-500" data-testid="ar-nav-none">
              还没有选组合：在上面选好窗口、风格、退出、持股数、调仓步长和相位后点“加入对比”。
            </div>
          ) : (
            <>
              {al.reason && loaded.length > 0 && (
                <div className="text-amber-300" data-testid="ar-nav-reason">
                  {al.reason}
                </div>
              )}
              {al.dates.length > 0 && (
                <>
                  <div className="text-slate-400" data-testid="ar-nav-common" data-start={al.commonStart ?? ''} data-end={al.commonEnd ?? ''} data-n={al.dates.length}>
                    共同区间 {al.commonStart} ~ {al.commonEnd}（{al.dates.length} 个交易日）
                  </div>
                  <EChart option={option} notMerge style={{ height: 300 }} />
                </>
              )}
              <div className="overflow-x-auto">
                <table className="w-full text-[11px]" data-testid="ar-nav-table">
                  <thead className="text-slate-500">
                    <tr className="text-left">
                      <th className="px-2 py-1">组合</th>
                      <th className="px-2">风格 / 退出</th>
                      <th className="px-2 text-right">共同区间收益</th>
                      <th className="px-2 text-right">全窗口收益</th>
                      <th className="px-2 text-right">年化</th>
                      <th className="px-2 text-right">最大回撤</th>
                      <th className="px-2 text-right">夏普</th>
                      <th className="px-2">窗口</th>
                      <th className="px-2" />
                    </tr>
                  </thead>
                  <tbody>
                    {sel.map((k) => {
                      const st = states[k];
                      const mt = st?.data?.summary?.metrics;
                      const pk = parseRunKey(k);
                      const pr = al.periodReturn[k];
                      return (
                        <tr key={k} className="border-t border-slate-800" data-testid="ar-nav-row" data-key={k}>
                          <td className="px-2 py-1 font-mono text-slate-300">{k}</td>
                          <td className="px-2 text-slate-300">
                            {name(pk?.style)} / {name(pk?.exit)}
                          </td>
                          <td className={`px-2 text-right font-mono ${toneCls(pr)}`} data-testid={`ar-nav-pr-${k}`} data-value={dv(pr)}>
                            {fmtPct(pr)}
                          </td>
                          <td className={`px-2 text-right font-mono ${toneCls(mt?.total_return)}`} data-testid={`ar-nav-tr-${k}`} data-value={dv(mt?.total_return)}>
                            {fmtPct(mt?.total_return)}
                          </td>
                          <td className={`px-2 text-right font-mono ${toneCls(mt?.ann_return)}`} data-testid={`ar-nav-ann-${k}`} data-value={dv(mt?.ann_return)}>
                            {fmtPct(mt?.ann_return)}
                          </td>
                          <td className="px-2 text-right font-mono" data-testid={`ar-nav-mdd-${k}`} data-value={dv(mt?.max_drawdown)}>
                            {fmtPct(mt?.max_drawdown)}
                          </td>
                          <td className="px-2 text-right font-mono" data-testid={`ar-nav-sharpe-${k}`} data-value={dv(mt?.sharpe)}>
                            {fmtNum(mt?.sharpe, 2)}
                          </td>
                          <td className="px-2 font-mono text-slate-400">
                            {st?.status === 'ok' ? `${mt?.start ?? DASH} ~ ${mt?.end ?? DASH}` : st?.status === 'loading' || !st ? '读取中…' : `读取失败：${st.error ?? DASH}`}
                          </td>
                          <td className="px-2">
                            <button className="text-slate-400 hover:text-rose-300" data-testid={`ar-nav-remove-${k}`} onClick={() => setSel((s) => s.filter((x) => x !== k))}>
                              移除
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 指标表
type ColKind = 'pct' | 'pp' | 'num' | 'x' | 'int' | 'text';
const TABLES: { key: string; label: string; cols: [string, string, ColKind][] }[] = [
  {
    key: 'style_effect',
    label: '风格 × 退出（A 块）',
    cols: [
      ['ann_return_median', '年化（中位）', 'pct'],
      ['ann_return_min', '年化（最低）', 'pct'],
      ['ann_return_max', '年化（最高）', 'pct'],
      ['max_drawdown_median', '最大回撤（中位）', 'pct'],
      ['sharpe_median', '夏普（中位）', 'num'],
      ['excess_ann_vs_pool_median', '相对池子年化超额（中位）', 'pct'],
      ['turnover_ann_median', '年化换手（中位）', 'x'],
      ['cost_share_of_aum_median', '成本 / 本金（中位）', 'pct'],
      ['avg_cash_share_median', '平均现金（中位）', 'pct'],
    ],
  },
  {
    key: 'exit_effect',
    label: '退出规则 − X0',
    cols: [
      ['n_phases', '相位数', 'int'],
      ['d_ann_return_median', '年化差（中位）', 'pp'],
      ['d_max_drawdown_median', '最大回撤差（中位）', 'pp'],
      ['d_sharpe_median', '夏普差（中位）', 'num'],
      ['d_cost_share_of_aum_median', '成本 / 本金差（中位）', 'pp'],
      ['d_avg_cash_share_median', '平均现金差（中位）', 'pp'],
    ],
  },
  {
    key: 'n_effect',
    label: '持股数（B 块）',
    cols: [
      ['n', '持股数', 'int'],
      ['ann_return_median', '年化（中位）', 'pct'],
      ['max_drawdown_median', '最大回撤（中位）', 'pct'],
      ['sharpe_median', '夏普（中位）', 'num'],
      ['turnover_ann_median', '年化换手（中位）', 'x'],
      ['cost_share_of_aum_median', '成本 / 本金（中位）', 'pct'],
    ],
  },
  {
    key: 'step_effect',
    label: '调仓周期（每 2 期 − 每 4 期）',
    cols: [
      ['step4_ann_return_median', '每 4 期年化（中位）', 'pct'],
      ['step2_ann_return_median', '每 2 期年化（中位）', 'pct'],
      ['d_ann_return_median', '年化差（中位）', 'pp'],
      ['d_turnover_ann_median', '换手差（中位）', 'x'],
      ['d_cost_share_of_aum_median', '成本 / 本金差（中位）', 'pp'],
    ],
  },
];

const fmtCell = (v: unknown, kind: ColKind): string => {
  if (kind === 'pct') return fmtPct(v, 2);
  if (kind === 'pp') return fmtPp(v);
  if (kind === 'num') return fmtNum(v, 2);
  if (kind === 'x') return isNum(v) ? `${v.toFixed(2)}×` : DASH;
  if (kind === 'int') return fmtInt(v);
  return v === null || v === undefined || v === '' ? DASH : String(v);
};
const toneOfKind = (v: unknown, kind: ColKind) => (kind === 'pct' || kind === 'pp' ? toneCls(v) : 'text-slate-200');

const MetricsPanel: React.FC<{ aum: number; name: (k?: string | null) => string }> = ({ aum, name }) => {
  const [tab, setTab] = useState(TABLES[0].key);
  const spec = TABLES.find((t) => t.key === tab) ?? TABLES[0];
  const rep = useApi<ReportResp>(arenaPaths.report(spec.key, aum));
  const rows = rep.data?.rows ?? [];
  return (
    <Panel
      testid="ar-metrics"
      icon={<Table2 className="w-4 h-4 text-sky-300" />}
      title="指标表（跨相位的中位数与范围）"
      subtitle="同一模拟器、同一套执行规则与税费；行的顺序照接口原样，不按收益排序。"
      actions={
        <div className="flex flex-wrap gap-1 text-[11px]">
          {TABLES.map((t) => (
            <button
              key={t.key}
              data-testid={`ar-mt-tab-${t.key}`}
              onClick={() => setTab(t.key)}
              className={`px-2 py-0.5 rounded border ${t.key === tab ? 'bg-sky-800 border-sky-600 text-white' : 'border-slate-700 text-slate-300'}`}
            >
              {t.label}
            </button>
          ))}
        </div>
      }
      sources={[{ endpoint: rep.endpoint, asOf: rep.data?.report ?? null, asOfNote: '报告目录', status: rep.status, error: rep.error, refreshing: rep.refreshing }]}
    >
      <DescNote testid="ar-metrics-note" warning={rep.data?.warning} />
      <PanelState status={rep.status} error={rep.error} what="描述性报告" />
      {rep.data && rows.length === 0 && (
        <div className="text-xs text-amber-300 mt-2" data-testid="ar-metrics-empty">
          没有这张表的数据：{rep.data.empty_reason ?? '接口返回 0 行'}
        </div>
      )}
      {rows.length > 0 && (
        <div className="overflow-x-auto mt-2">
          <table className="w-full text-[11px]" data-testid="ar-metrics-table" data-table={spec.key} data-n={rows.length}>
            <thead className="text-slate-500">
              <tr className="text-left">
                <th className="px-2 py-1">风格</th>
                <th className="px-2">退出</th>
                {spec.cols.map(([, l]) => (
                  <th key={l} className="px-2 text-right">
                    {l}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i} className="border-t border-slate-800" data-testid="ar-mt-row" data-style={String(r.style ?? '')} data-exit={String(r.exit ?? '')}>
                  <td className="px-2 py-1 text-slate-200">{name(r.style as string)}</td>
                  <td className="px-2 text-slate-300">{name(r.exit as string)}</td>
                  {spec.cols.map(([c, , kind]) => (
                    <td key={c} className={`px-2 text-right font-mono ${toneOfKind(r[c], kind)}`} data-testid={`ar-mt-${i}-${c}`} data-value={dv(r[c])}>
                      {fmtCell(r[c], kind)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 市场阶段分段
const SEG_CN: Record<string, string> = { trend_csi1000: '中证 1000 趋势（主）', drawdown_csi1000: '中证 1000 回撤', trend_hs300: '沪深 300 趋势' };

const SegmentsPanel: React.FC<{ aum: number; name: (k?: string | null) => string }> = ({ aum, name }) => {
  const rep = useApi<ReportResp>(arenaPaths.report('segments', aum));
  const rows = rep.data?.rows ?? [];
  const segs = useMemo(() => [...new Set(rows.map((r) => String(r.segmentation)))], [rows]);
  const [seg, setSeg] = useState('');
  useEffect(() => {
    if (segs.length && !segs.includes(seg)) setSeg(segs[0]);
  }, [segs, seg]);
  const sub = rows.filter((r) => String(r.segmentation) === seg);
  const labels = [...new Set(sub.map((r) => String(r.label)))];
  // 行键 = 风格 × 退出 × 持股数 × 调仓步长 × 窗口：报告里同一风格 × 退出有多个 N / 步长 / 窗口时都单独成行，不静默只取第一条（F3 Judge S3）
  const rk = (r: Record<string, unknown>) => [r.style, r.exit, r.n ?? '', r.step ?? '', r.window ?? ''].join('|');
  const combos = [...new Set(sub.map(rk))];
  const cell = (combo: string, label: string) => sub.find((r) => rk(r) === combo && String(r.label) === label);
  return (
    <Panel
      testid="ar-segments"
      icon={<Layers className="w-4 h-4 text-sky-300" />}
      title="市场阶段分段（跨相位中位数）"
      subtitle="阶段划分是 V2-G2 §1.3 事先固定、按时点的规则（中证 1000 趋势 / 回撤、沪深 300 趋势），不是盘前作战的 regime-v3 态势。每格：年化（中位）/ 日均超额 × 252（中位），括号里是天数（中位）。"
      actions={
        <div className="flex flex-wrap gap-1 text-[11px]">
          {segs.map((s) => (
            <button
              key={s}
              data-testid={`ar-seg-tab-${s}`}
              onClick={() => setSeg(s)}
              className={`px-2 py-0.5 rounded border ${s === seg ? 'bg-sky-800 border-sky-600 text-white' : 'border-slate-700 text-slate-300'}`}
            >
              {SEG_CN[s] ?? s}
            </button>
          ))}
        </div>
      }
      sources={[{ endpoint: rep.endpoint, asOf: rep.data?.report ?? null, asOfNote: '报告目录', status: rep.status, error: rep.error, refreshing: rep.refreshing }]}
    >
      <DescNote testid="ar-segments-note" warning={rep.data?.warning} />
      <PanelState status={rep.status} error={rep.error} what="市场阶段分段" />
      {rep.data && rows.length === 0 && (
        <div className="text-xs text-amber-300 mt-2" data-testid="ar-segments-empty">
          没有分段数据：{rep.data.empty_reason ?? '接口返回 0 行'}
        </div>
      )}
      {sub.length > 0 && (
        <div className="overflow-x-auto mt-2">
          <table className="w-full text-[11px]" data-testid="ar-seg-table" data-seg={seg}>
            <thead className="text-slate-500">
              <tr className="text-left">
                <th className="px-2 py-1">风格 / 退出</th>
                {labels.map((l) => (
                  <th key={l} className="px-2 text-right">
                    {l}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {combos.map((cb) => {
                const [st, ex, n, step, win] = cb.split('|');
                const sk = `${st}-${ex}-n${n}-s${step}-${win}`;
                return (
                  <tr key={cb} className="border-t border-slate-800" data-testid="ar-seg-row" data-style={st} data-exit={ex} data-n={n} data-step={step} data-window={win}>
                    <td className="px-2 py-1 text-slate-200">
                      {name(st)} / {name(ex)}
                      <span className="ml-1 text-slate-500">（N = {n || DASH}、每 {step || DASH} 期、窗口 {win || DASH}）</span>
                    </td>
                    {labels.map((l) => {
                      const r = cell(cb, l);
                      return (
                        <td key={l} className="px-2 text-right font-mono" data-testid={`ar-seg-${sk}-${l}`} data-ann={dv(r?.ann_return_median)} data-ex={dv(r?.mean_daily_excess_ann_median)} data-days={dv(r?.days_median)}>
                          <span className={toneCls(r?.ann_return_median)}>{fmtPct(r?.ann_return_median, 1)}</span> /{' '}
                          <span className={toneCls(r?.mean_daily_excess_ann_median)}>{fmtPct(r?.mean_daily_excess_ann_median, 1)}</span>
                          <span className="text-slate-500">（{fmtNum(r?.days_median, 0)}）</span>
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 近 20 日排行榜（只展示）
const LeaderboardPanel: React.FC<{ name: (k?: string | null) => string }> = ({ name }) => {
  const lb = useApi<Leaderboard>(arenaPaths.leaderboard);
  const tiers = Object.entries(lb.data?.tiers ?? {}).sort((a, b) => Number(a[0]) - Number(b[0]));
  const [t, setT] = useState('');
  useEffect(() => {
    if (tiers.length && !tiers.some(([k]) => k === t)) setT(tiers[0][0]);
  }, [tiers, t]);
  const cur = lb.data?.tiers?.[t];
  return (
    <Panel
      testid="ar-leaderboard"
      icon={<ListOrdered className="w-4 h-4 text-sky-300" />}
      title={`近 ${lb.data?.days ?? DASH} 个交易日排行榜（只展示）`}
      subtitle={lb.data?.note}
      actions={
        <div className="flex flex-wrap gap-1 text-[11px]">
          {tiers.map(([k, v]) => (
            <button
              key={k}
              data-testid={`ar-lb-tab-${k}`}
              onClick={() => setT(k)}
              className={`px-2 py-0.5 rounded border ${k === t ? 'bg-sky-800 border-sky-600 text-white' : 'border-slate-700 text-slate-300'}`}
            >
              {v.label ?? k}
            </button>
          ))}
        </div>
      }
      sources={[{ endpoint: lb.endpoint, asOf: lb.data?.as_of ?? cur?.rows?.[0]?.to ?? null, asOfNote: lb.data?.as_of ? '接口 as_of' : '接口没有 as_of，这里写排行榜区间终点', status: lb.status, error: lb.error, refreshing: lb.refreshing }]}
    >
      <DescNote testid="ar-lb-note" />
      <div className="text-[11px] text-slate-400 mt-1">排名只是这段很短的历史里的先后，页面不提供按排名切换或采用任何组合的操作。</div>
      <PanelState status={lb.status} error={lb.error} what="排行榜" />
      {lb.data && tiers.length === 0 && (
        <div className="text-xs text-amber-300 mt-2" data-testid="ar-lb-empty">
          还没有排行榜：{lb.data.empty_reason ?? DASH}
        </div>
      )}
      {cur && (
        <div className="overflow-x-auto mt-2">
          <div className="text-[11px] text-slate-400 mb-1" data-testid="ar-lb-source" data-source={lb.data?.source ?? ''} data-asof={lb.data?.as_of ?? ''}>
            来源：
            {lb.data?.source === 'daily'
              ? `每日增量（as_of ${lb.data?.as_of ?? DASH}）`
              : lb.data?.source === 'report'
                ? `G3 报告存档（批次 ${lb.data?.batch ?? DASH}，${lb.data?.report ?? DASH}）`
                : `${lb.data?.source ?? DASH}（as_of ${lb.data?.as_of ?? DASH}）`}
            {lb.data?.k_block && <span className="ml-1 text-slate-500">· {lb.data.k_block}</span>}
          </div>
          <div className="text-[11px] text-slate-400 mb-1" data-testid="ar-lb-meta">
            {cur.label ?? t} · 主 N = {cur.n ?? DASH} · {cur.rows.length} / {cur.n_expected ?? DASH} 个组合 · 区间 {cur.rows[0]?.from ?? DASH} ~ {cur.rows[0]?.to ?? DASH}
          </div>
          <table className="w-full text-[11px]" data-testid="ar-lb-table" data-tier={t}>
            <thead className="text-slate-500">
              <tr className="text-left">
                <th className="px-2 py-1 text-right">名次</th>
                <th className="px-2">风格</th>
                <th className="px-2">退出</th>
                <th className="px-2 text-right">净收益（4 相位平均）</th>
                <th className="px-2">各相位</th>
                <th className="px-2 text-right">相位数</th>
              </tr>
            </thead>
            <tbody>
              {cur.rows.map((r, i) => (
                <tr key={`${r.style}-${r.exit}-${i}`} className="border-t border-slate-800" data-testid="ar-lb-row" data-style={r.style} data-exit={r.exit}>
                  <td className="px-2 py-1 text-right font-mono text-slate-400" data-testid={`ar-lb-rank-${i}`}>
                    {fmtInt(r.rank)}
                  </td>
                  <td className="px-2 text-slate-200">{name(r.style)}</td>
                  <td className="px-2 text-slate-300">{name(r.exit)}</td>
                  <td className={`px-2 text-right font-mono ${toneCls(r.ret_mean)}`} data-testid={`ar-lb-ret-${i}`} data-value={dv(r.ret_mean)}>
                    {fmtPct(r.ret_mean)}
                  </td>
                  <td className="px-2 font-mono text-slate-400" data-testid={`ar-lb-phases-${i}`}>
                    {(r.ret_by_phase ?? []).map((x) => fmtPct(x, 1)).join(' / ') || DASH}
                  </td>
                  <td className="px-2 text-right font-mono" data-testid={`ar-lb-np-${i}`}>
                    {fmtInt(r.n_phases)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
};
