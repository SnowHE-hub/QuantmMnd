import React, { useEffect, useState } from 'react';
import { Compass, ListChecks, Target, ShieldAlert } from 'lucide-react';
import { ACTION_TONE, holdingsApi, type Account } from '../../api/holdings';
import { capitalHeaders, premarketPaths, type Candidate, type PremarketMeta, type PremarketPlan } from '../../api/premarket';
import { Panel, PanelState } from '../v2/Panel';
import { PriceLevelBadge } from '../v2/PriceLevelBadge';
import { ScoreBar } from '../v2/ScoreBar';
import { DASH, fmtInt, fmtNum, fmtPct, fmtYuan, isNum } from '../v2/format';
import { useApi, type ApiState } from '../v2/useApi';

// 盘前作战（D1）：态势定调 → 推荐风格 → 持仓操作清单 → 精选候选（四维拆解、买入逻辑、风险、建议仓位、挂单区间）。
// 全部数字来自 /api/v2/premarket/{date}（后端 quantmind/v2/premarket/）；前端不计算价位、仓位、股数，缺数据显示 “—” 和接口给的原因。
// 持仓只在本机前端与本机后端之间传，不发给任何外部服务；这一页不调用任何模型。
const PILLAR_ORDER = ['fundamental', 'events', 'flow', 'price'];
const pct0 = (v: unknown, d = 1) => fmtPct(v, d, false);

export const D1Plan: React.FC<{ date: string; onSelectTicker: (t: string) => void }> = ({ date, onSelectTicker }) => {
  const meta = useApi<PremarketMeta>(premarketPaths.meta);
  const routeOk = meta.status === 'ok' || !!meta.data;
  // 账户（可选）：本机持仓库里的账户；持仓接口不可用时只能不指定账户
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [accErr, setAccErr] = useState<string | null>(null);
  const [acct, setAcct] = useState<number | null>(null);
  const [acctTouched, setAcctTouched] = useState(false);
  const [capText, setCapText] = useState('');
  const [capital, setCapital] = useState<number | null>(null);
  useEffect(() => {
    if (!routeOk) return;
    let alive = true;
    holdingsApi
      .accounts()
      .then((l) => {
        if (!alive) return;
        setAccounts(l);
        setAccErr(null);
        // 默认选第一个账户（与“我的持仓”页一致）；用户选过“不指定账户”就不再改
        setAcct((cur) => (acctTouched ? cur : cur !== null && l.some((a) => a.id === cur) ? cur : l.length ? l[0].id : null));
      })
      .catch((e) => alive && setAccErr(String((e as Error)?.message ?? e)));
    return () => {
      alive = false;
    };
  }, [routeOk]); // eslint-disable-line react-hooks/exhaustive-deps

  const accountsReady = accounts !== null || accErr !== null;
  // 本金放请求头（不进 URL）；账户用数字 id
  const plan = useApi<PremarketPlan>(routeOk && date && accountsReady ? premarketPaths.plan(date, acct) : null, 0, capitalHeaders(capital));
  const p = plan.data;
  const applyCapital = () => {
    const t = capText.trim().replace(/,/g, '');
    if (t === '') return setCapital(null);
    const v = Number(t);
    setCapital(Number.isFinite(v) && v > 0 ? v : null);
  };
  const capInvalid = capText.trim() !== '' && !(Number(capText.trim().replace(/,/g, '')) > 0);

  if (meta.status === 'missing' && !meta.data) {
    return (
      <section className="bg-slate-950/60 border border-dashed border-slate-700 rounded-xl p-4 text-xs text-amber-300" data-testid="pm-d1-unavailable">
        正在服务的后端没有盘前作战接口（GET {meta.endpoint} → {meta.error}）。态势定调、推荐风格、持仓操作清单和精选候选只在挂载了
        quantmind/v2/api/premarket.py 的 V2 后端里有（V2 合并进 main 并部署之前，8780 上的生产服务没有这些路由）；开发时用 QM_API_TARGET 把前端代理指到 V2 后端。
        下面的面板照常来自现有接口；这里不显示任何示意数据。
      </section>
    );
  }
  if (meta.status === 'error' && !meta.data) {
    return (
      <section className="bg-slate-950/60 border border-rose-900 rounded-xl p-4 text-xs text-rose-300" data-testid="pm-d1-error">
        盘前作战接口出错（GET {meta.endpoint} → {meta.error}）：接口存在，但这次读取失败。请查看后端日志后刷新；这里不显示任何示意数据。
      </section>
    );
  }

  return (
    <div className="space-y-4" data-testid="pm-d1">
      {/* 账户与本金：决定持仓操作清单与新开仓额度 */}
      <section className="bg-[#0c1220]/90 border border-slate-800 rounded-xl p-3 flex flex-wrap items-center gap-3 text-xs" data-testid="pm-d1-controls">
        <span className="text-slate-300 font-bold">盘前作战</span>
        <span className="text-slate-400">
          决策日 <span className="font-mono text-cyan-300" data-testid="pm-d1-asof">{p?.as_of ?? DASH}</span> 收盘 → 下一交易日{' '}
          <span className="font-mono text-cyan-300" data-testid="pm-d1-next">{p?.next_session ?? DASH}</span>
        </span>
        <label className="flex items-center gap-1 text-slate-400">
          账户
          <select
            className="bg-slate-900 border border-slate-700 rounded px-1 py-0.5 text-slate-100"
            data-testid="pm-account-select"
            value={acct === null ? '' : String(acct)}
            onChange={(e) => {
              setAcctTouched(true);
              setAcct(e.target.value === '' ? null : Number(e.target.value));
            }}
          >
            <option value="">不指定账户</option>
            {(accounts ?? []).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}（{a.style_preference}）
              </option>
            ))}
          </select>
        </label>
        {accErr && <span className="text-amber-300" data-testid="pm-account-error">读不到本机账户（{accErr}），只能不指定账户</span>}
        <label className="flex items-center gap-1 text-slate-400">
          本金（元，可选）
          <input
            className={`w-28 bg-slate-900 border rounded px-1 py-0.5 font-mono text-slate-100 ${capInvalid ? 'border-rose-600' : 'border-slate-700'}`}
            data-testid="pm-capital-input"
            value={capText}
            placeholder="用账户本金"
            onChange={(e) => setCapText(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && applyCapital()}
          />
          <button className="px-2 py-0.5 rounded border border-slate-600 text-slate-200 hover:bg-slate-800" data-testid="pm-capital-apply" onClick={applyCapital}>
            应用
          </button>
        </label>
        {capInvalid && <span className="text-rose-300">本金应为正数</span>}
        <span className="text-slate-400">
          计算用本金 <span className="font-mono text-slate-100" data-testid="pm-capital" data-requested={capital === null ? '' : String(capital)}>{fmtYuan(p?.capital)}</span>
          <span className="text-slate-500" data-testid="pm-capital-source">（{p?.capital_source ?? '没有本金：只给权重，不给金额与股数'}）</span>
        </span>
        <span className="text-[10px] text-emerald-400/80">{meta.data?.privacy}</span>
      </section>

      {!p && plan.status !== 'idle' && (
        <div className="text-xs py-2" data-testid={plan.status === 'missing' ? 'pm-d1-missing' : plan.status === 'error' ? 'pm-d1-plan-error' : 'pm-d1-loading'}>
          {plan.status === 'missing' ? (
            <span className="text-amber-300">
              {date} 没有盘前计划（{plan.error}）。最近有四维评分的一天：<span className="font-mono">{meta.data?.latest_date ?? DASH}</span>。
            </span>
          ) : (
            <PanelState status={plan.status} error={plan.error} what="盘前计划" />
          )}
        </div>
      )}

      {p && (
        <>
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
            <RegimePanel p={p} plan={plan} />
            <StylePanel p={p} plan={plan} />
          </div>
          <HoldingsPanel p={p} plan={plan} onSelectTicker={onSelectTicker} />
          <CandidatesPanel p={p} plan={plan} onSelectTicker={onSelectTicker} />
          <section className="rounded-xl border border-amber-800/60 bg-amber-950/20 p-3 text-[11px] text-amber-200 space-y-1" data-testid="pm-interim">
            <div className="font-bold">未经验证 / 临时的部分（照实标出）</div>
            {p.interim.map((x) => (
              <div key={x.what} data-testid="pm-interim-item" data-what={x.what}>
                <span className="text-amber-100">{x.what}</span>：{x.label}
              </div>
            ))}
            {p.notes.length > 0 && (
              <div className="text-amber-300" data-testid="pm-notes">
                输入缺失：{p.notes.join('；')}
              </div>
            )}
            <div className="text-slate-400" data-testid="pm-disclaimer">
              {p.disclaimer}
            </div>
          </section>
        </>
      )}
    </div>
  );
};

const src = (plan: ApiState<PremarketPlan>) => [{ endpoint: plan.endpoint, asOf: plan.data?.as_of, status: plan.status, error: plan.error, refreshing: plan.refreshing }];

const Ev: React.FC<{ ids: (string | null | undefined)[]; testid?: string }> = ({ ids, testid }) => {
  const xs = ids.filter((x): x is string => !!x);
  return (
    <span className="text-[10px] font-mono text-slate-500 break-all" data-testid={testid} data-ids={xs.join(' ')}>
      证据：{xs.length ? xs.join(' · ') : DASH}
    </span>
  );
};

// ---------------------------------------------------------------------------- 态势定调
const RegimePanel: React.FC<{ p: PremarketPlan; plan: ApiState<PremarketPlan> }> = ({ p, plan }) => {
  const r = p.regime;
  const hits = Object.entries(r.rule_hits ?? {});
  return (
    <Panel testid="pm-regime" icon={<Compass className="w-4 h-4 text-amber-300" />} title="态势定调" subtitle={r.label ?? r.reason} sources={src(plan)}>
      {r.state === null ? (
        <div className="text-xs text-amber-300" data-testid="pm-regime-missing">
          {r.reason ?? '没有态势'}
        </div>
      ) : (
        <div className="space-y-2 text-xs">
          <div className="flex flex-wrap items-baseline gap-3">
            <span className="text-lg font-bold text-white" data-testid="pm-regime-state" data-state={r.state}>
              {r.state_cn ?? r.state}
            </span>
            <span className="text-slate-400">
              当日原始态势 <span className="text-slate-200" data-testid="pm-regime-raw">{r.raw_state_cn ?? r.raw_state ?? DASH}</span>
            </span>
            <span className="text-slate-400">
              已持续 <span className="font-mono text-slate-200" data-testid="pm-regime-days">{fmtInt(r.days_in_state)}</span> 个交易日
            </span>
            {r.warmup && <span className="text-amber-300" data-testid="pm-regime-warmup">预热期（指标窗口未满）</span>}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {hits.map(([k, v]) => (
              <span
                key={k}
                className={`px-1.5 py-0.5 rounded border text-[10px] font-mono ${v ? 'border-amber-600 text-amber-200 bg-amber-950/40' : 'border-slate-700 text-slate-500'}`}
                data-testid={`pm-regime-hit-${k}`}
                data-hit={String(v)}
              >
                {k} {v ? '命中' : '未命中'}
              </span>
            ))}
          </div>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-1 text-[11px]">
            {Object.entries(r.metrics ?? {}).map(([k, v]) => (
              <div key={k} className="flex justify-between gap-2 px-1.5 py-0.5 rounded bg-slate-950/60 border border-slate-800">
                <span className="font-mono text-slate-500">{k}</span>
                <span className="font-mono text-slate-200" data-testid={`pm-regime-metric-${k}`} data-value={isNum(v) ? String(v) : ''}>
                  {fmtNum(v, 4)}
                </span>
              </div>
            ))}
          </div>
          <Ev ids={[r.evidence_id]} testid="pm-regime-evidence" />
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 推荐风格
const StylePanel: React.FC<{ p: PremarketPlan; plan: ApiState<PremarketPlan> }> = ({ p, plan }) => {
  const s = p.style;
  return (
    <Panel testid="pm-style-panel" icon={<Target className="w-4 h-4 text-sky-300" />} title="推荐风格与仓位上限" subtitle={<span data-testid="pm-style-label">{s.label}</span>} sources={src(plan)}>
      {s.style === null ? (
        <div className="text-xs text-amber-300" data-testid="pm-style-missing">
          {s.reason}
        </div>
      ) : (
        <div className="space-y-2 text-xs">
          <div className="flex flex-wrap items-baseline gap-3">
            <span className="text-lg font-bold text-white" data-testid="pm-style">
              {s.style}
            </span>
            <span className="font-mono text-slate-400">{s.arena_style}</span>
            <span className="text-slate-400">
              仓位上限（持仓市值 / 本金）<span className="font-mono text-slate-100" data-testid="pm-style-cap" data-value={isNum(s.exposure_cap) ? String(s.exposure_cap) : ''}>{pct0(s.exposure_cap, 0)}</span>
            </span>
          </div>
          <div className="text-slate-300" data-testid="pm-style-why">
            {s.why}
          </div>
          {s.account_note && (
            <div className="text-amber-200" data-testid="pm-style-account-note">
              {s.account_note}
            </div>
          )}
          <Ev ids={[s.evidence_id]} testid="pm-style-evidence" />
        </div>
      )}
    </Panel>
  );
};

// ---------------------------------------------------------------------------- 持仓操作清单
const HoldingsPanel: React.FC<{ p: PremarketPlan; plan: ApiState<PremarketPlan>; onSelectTicker: (t: string) => void }> = ({ p, plan, onSelectTicker }) => {
  const h = p.holdings;
  return (
    <Panel
      testid="pm-holdings"
      icon={<ListChecks className="w-4 h-4 text-rose-300" />}
      title="持仓操作清单"
      subtitle={h.status === 'ok' ? `来自 B4 持仓诊断（规则版本 ${h.config_version ?? DASH}）：动作、规则、价位、股数照搬，不在这里改判断。` : undefined}
      sources={src(plan)}
    >
      {h.status !== 'ok' ? (
        <div className="text-xs text-slate-400" data-testid="pm-hold-reason" data-status={h.status}>
          {h.reason}
        </div>
      ) : (
        <div className="space-y-2 text-xs">
          <div className="text-[11px] text-slate-400">
            持仓市值 <span className="font-mono text-slate-100" data-testid="pm-hold-mv">{fmtYuan(h.market_value, 2)}</span> · 占本金{' '}
            <span className="font-mono text-slate-100" data-testid="pm-hold-exposure">{pct0(h.exposure)}</span>
            {h.note && (
              <span className="ml-2 text-amber-300" data-testid="pm-hold-note">
                {h.note}
              </span>
            )}
          </div>
          {h.interim_notice && <div className="text-[11px] text-amber-200/90">{h.interim_notice}</div>}
          {h.rows.length === 0 ? (
            <div className="text-slate-500" data-testid="pm-hold-empty">
              这个账户在 {p.as_of} 没有持仓。
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-[11px]" data-testid="pm-hold-table">
                <thead className="text-slate-500">
                  <tr className="text-left">
                    <th className="px-2 py-1">股票</th>
                    <th className="px-2">动作</th>
                    <th className="px-2">触发规则</th>
                    <th className="px-2 text-right">持有 / 建议卖出（股）</th>
                    <th className="px-2">止损 / 止盈</th>
                    <th className="px-2">说明与证据</th>
                  </tr>
                </thead>
                <tbody>
                  {h.rows.map((r) => (
                    <tr key={r.ticker} className="border-t border-slate-800 align-top" data-testid="pm-hold-row" data-ticker={r.ticker}>
                      <td className="px-2 py-1">
                        <button className="font-mono text-cyan-300 hover:underline" onClick={() => onSelectTicker(r.ticker)}>
                          {r.ticker}
                        </button>
                        <div className="text-slate-400">{r.name ?? DASH}</div>
                      </td>
                      <td className="px-2">
                        <span className={`px-1.5 py-0.5 rounded border font-semibold ${ACTION_TONE[r.action] ?? 'bg-slate-800 text-slate-200 border-slate-600'}`} data-testid={`pm-hold-action-${r.ticker}`}>
                          {r.action}
                        </span>
                      </td>
                      <td className="px-2 font-mono text-slate-300" data-testid={`pm-hold-rules-${r.ticker}`} data-rules={r.triggered_rules.join(',')}>
                        {r.triggered_rules.join('、') || DASH}
                      </td>
                      <td className="px-2 text-right font-mono">
                        <span data-testid={`pm-hold-shares-${r.ticker}`}>{fmtInt(r.shares)}</span> /{' '}
                        <span data-testid={`pm-hold-sell-${r.ticker}`}>{fmtInt(r.suggested_shares)}</span>
                      </td>
                      <td className="px-2 space-x-1 whitespace-nowrap">
                        <PriceLevelBadge kind="stop" price={r.stop} refPrice={r.close} testid={`pm-hold-stop-${r.ticker}`} />
                        <PriceLevelBadge kind="target" label="止盈" price={r.take_profit} refPrice={r.close} testid={`pm-hold-tp-${r.ticker}`} />
                      </td>
                      <td className="px-2 text-slate-300 space-y-0.5">
                        <div>{r.reason}</div>
                        <Ev ids={r.evidence_ids} testid={`pm-hold-evidence-${r.ticker}`} />
                      </td>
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

// ---------------------------------------------------------------------------- 精选候选
const CandidatesPanel: React.FC<{ p: PremarketPlan; plan: ApiState<PremarketPlan>; onSelectTicker: (t: string) => void }> = ({ p, plan, onSelectTicker }) => {
  const c = p.candidates;
  const b = c.budget;
  return (
    <Panel
      testid="pm-candidates"
      icon={<ShieldAlert className="w-4 h-4 text-emerald-300" />}
      title={`精选候选（${c.rows.length} 只）`}
      subtitle={c.ranking ?? c.reason}
      sources={src(plan)}
      note="建议仓位 = min(波动目标, 凯利上限, 单票上限)，再受“态势仓位上限 × 本金 − 现有持仓市值”的剩余额度约束；股数按申报单位向下取整并含买入费用（佣金 max(成交额 × 万 2.5, 5 元)、过户费 0.001%，买入不收印花税）；挂单区间截到下一交易日涨跌停以内。"
    >
      <div className="space-y-3 text-xs">
        {b && (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-[11px]" data-testid="pm-budget">
            <Kv k="仓位上限 × 本金" v={fmtYuan(b.cap_amount)} testid="pm-budget-cap-amount" />
            <Kv k="现有持仓市值" v={fmtYuan(b.holdings_mv)} testid="pm-budget-holdings" />
            <Kv k="新开仓额度" v={fmtYuan(b.available_before)} testid="pm-budget-available" />
            <Kv k="按排名扣减后剩余" v={fmtYuan(b.left_after)} testid="pm-budget-left" />
            <div className="col-span-2 md:col-span-4 text-slate-500">{b.formula}</div>
          </div>
        )}
        {Object.keys(c.excluded).length > 0 && (
          <details className="rounded border border-slate-800 p-2" data-testid="pm-excluded">
            <summary className="cursor-pointer text-slate-300">没进候选的（按原因）</summary>
            <ul className="mt-1 space-y-0.5 text-[11px] text-slate-400">
              {Object.entries(c.excluded).map(([k, v]) => (
                <li key={k} data-testid="pm-excluded-row" data-reason={k} data-n={v.n}>
                  {k}：<span className="font-mono text-slate-200">{fmtInt(v.n)}</span> 只
                  {v.examples.length > 0 && <span className="font-mono text-slate-500">（例：{v.examples.join('、')}）</span>}
                </li>
              ))}
            </ul>
          </details>
        )}
        {c.rows.length === 0 ? (
          <div className="text-amber-300" data-testid="pm-cand-empty">
            {c.reason ?? '过滤之后没有候选。'}
          </div>
        ) : (
          <div className="grid grid-cols-1 2xl:grid-cols-2 gap-3">
            {c.rows.map((r) => (
              <CandidateCard key={r.ticker} r={r} onSelectTicker={onSelectTicker} />
            ))}
          </div>
        )}
      </div>
    </Panel>
  );
};

const CandidateCard: React.FC<{ r: Candidate; onSelectTicker: (t: string) => void }> = ({ r, onSelectTicker }) => {
  const s = r.sizing;
  const t = r.ticker;
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3 space-y-2" data-testid="pm-cand" data-ticker={t} data-rank={r.rank}>
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="font-mono text-slate-500">#{r.rank}</span>
        <button className="font-mono font-bold text-cyan-300 hover:underline" onClick={() => onSelectTicker(t)}>
          {t}
        </button>
        <span className="text-slate-200">{r.name || DASH}</span>
        <span className="text-slate-500">
          {r.board_cn ?? r.board} · {r.industry ?? DASH}
        </span>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-5 gap-2">
        <ScoreBar value={r.composite} label="四维合成" testid={`pm-cand-composite-${t}`} hint={r.composite_label ?? undefined} />
        {PILLAR_ORDER.map((k) => (
          <ScoreBar key={k} value={r.pillars[k]?.score} label={r.pillars[k]?.name ?? k} testid={`pm-cand-pillar-${t}-${k}`} compact />
        ))}
      </div>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-2 text-[11px]">
        <div>
          <div className="text-slate-400 font-bold">买入逻辑</div>
          {r.logic.length === 0 ? (
            <div className="text-slate-500">没有 ≥ 50 分且有正向贡献子项的维度</div>
          ) : (
            <ul className="space-y-0.5" data-testid={`pm-cand-logic-${t}`} data-n={r.logic.length}>
              {r.logic.map((x, i) => (
                <li key={i} className="text-slate-200">
                  {x.text} <Ev ids={x.evidence_ids} />
                </li>
              ))}
            </ul>
          )}
        </div>
        <div>
          <div className="text-slate-400 font-bold">风险</div>
          <ul className="space-y-0.5" data-testid={`pm-cand-risk-${t}`} data-n={r.risks.length}>
            {r.risks.map((x, i) => (
              <li key={i} className={x.kind === 'metric' ? 'text-slate-300' : 'text-amber-200'}>
                {x.text}
              </li>
            ))}
          </ul>
        </div>
      </div>
      {/* 建议仓位：公式的每一步 */}
      <div className="rounded border border-slate-800 p-2 text-[11px] space-y-1" data-testid={`pm-cand-sizing-${t}`}>
        <div className="flex flex-wrap gap-x-4 gap-y-0.5">
          <span>
            波动目标 <span className="font-mono text-slate-100" data-testid={`pm-cand-wvt-${t}`}>{pct0(s.w_vol_target, 2)}</span>
          </span>
          <span>
            凯利上限 <span className="font-mono text-slate-100" data-testid={`pm-cand-wkelly-${t}`}>{pct0(s.w_kelly, 2)}</span>
          </span>
          <span>
            单票上限 <span className="font-mono text-slate-100">{pct0(s.w_max, 0)}</span>
          </span>
          <span>
            → 建议权重 <span className="font-mono font-bold text-white" data-testid={`pm-cand-weight-${t}`}>{pct0(s.weight, 2)}</span>
            <span className="text-slate-500" data-testid={`pm-cand-binding-${t}`}>（{s.binding ? `受${s.binding}约束` : DASH}）</span>
          </span>
        </div>
        <div className="flex flex-wrap gap-x-4 gap-y-0.5">
          <span>
            金额 <span className="font-mono text-slate-100" data-testid={`pm-cand-value-${t}`}>{fmtYuan(s.value)}</span>
          </span>
          <span>
            股数 <span className="font-mono font-bold text-white" data-testid={`pm-cand-shares-${t}`}>{fmtInt(s.shares)}</span>
            {s.lot && <span className="text-slate-500">（{s.lot.min} 股起、{s.lot.step} 股递增）</span>}
          </span>
          <span>
            成交额 <span className="font-mono text-slate-100" data-testid={`pm-cand-gross-${t}`}>{fmtYuan(s.gross, 2)}</span>
          </span>
          <span>
            买入费用 <span className="font-mono text-slate-100" data-testid={`pm-cand-fees-${t}`}>{fmtYuan(s.fees?.total, 2)}</span>
          </span>
          <span>
            需要现金 <span className="font-mono text-slate-100" data-testid={`pm-cand-cash-${t}`}>{fmtYuan(s.cash_needed, 2)}</span>
          </span>
        </div>
        <div className="text-slate-500">
          σ（{fmtPct(s.inputs.sigma, 1, false)}）· μ（{fmtPct(s.inputs.mu, 2)}，ENS 百分位{' '}
          <span className="font-mono" data-testid={`pm-cand-ens-pct-${t}`}>{fmtNum(r.ens.pct, 1)}</span> 所在十分位第 <span className="font-mono" data-testid={`pm-cand-ens-bin-${t}`}>{isNum(r.ens.bin) ? r.ens.bin : DASH}</span> 档（0 起、0 为最低
          {Array.isArray(r.ens.pct_range) ? `，百分位 ${r.ens.pct_range[0]}–${r.ens.pct_range[1]}` : ''}）的历史 {r.ens.horizon === undefined || r.ens.horizon === null ? DASH : String(r.ens.horizon).replace(/d$/, '')} 个交易日超额，
          {r.ens.interim ? <span className="text-amber-300">临时评分</span> : null}）{r.ens.reason ? <span className="text-amber-300">（{r.ens.reason}）</span> : null} · {s.formula}
        </div>
        {s.reasons.length > 0 && (
          <div className="text-amber-300" data-testid={`pm-cand-reasons-${t}`}>
            {s.reasons.join('；')}
          </div>
        )}
      </div>
      {/* 挂单区间与参考止损 */}
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <PriceLevelBadge kind="entry" label="挂单下沿" price={r.entry.low} refPrice={r.price.close} testid={`pm-cand-entry-low-${t}`} source={r.entry.formula} />
        <PriceLevelBadge kind="entry" label="挂单上沿" price={r.entry.high} refPrice={r.price.close} testid={`pm-cand-entry-high-${t}`} source={r.entry.formula} />
        <PriceLevelBadge kind="ref" label="收盘" price={r.price.close} testid={`pm-cand-close-${t}`} />
        <PriceLevelBadge kind="target" label="涨停" price={r.limits.up} refPrice={r.price.close} testid={`pm-cand-limit-up-${t}`} source={r.limits.source} />
        <PriceLevelBadge kind="stop" label="跌停" price={r.limits.down} refPrice={r.price.close} testid={`pm-cand-limit-down-${t}`} source={r.limits.source} />
        <PriceLevelBadge kind="stop" label="参考止损" price={r.stop?.stop} refPrice={r.stop?.entry_ref} testid={`pm-cand-stop-${t}`} source={r.stop?.formula} />
        {r.entry.clipped.length > 0 && <span className="text-amber-300">{r.entry.clipped.join('、')}</span>}
        {r.entry.reason && <span className="text-amber-300">{r.entry.reason}</span>}
      </div>
      <div className="text-[10px] text-slate-500">
        {r.entry.formula}；ATR14 {fmtNum(r.price.atr14, 2)}、近 20 日支撑 {fmtNum(r.price.support_20d, 2)}；{r.stop?.formula ?? r.stop?.reason ?? DASH}
      </div>
      <details className="text-[11px]">
        <summary className="cursor-pointer text-slate-400">四维子项拆解与证据编号</summary>
        <div className="mt-1 space-y-1">
          {PILLAR_ORDER.map((k) => {
            const pl = r.pillars[k];
            if (!pl) return null;
            return (
              <div key={k}>
                <span className="text-slate-300">
                  {pl.name} {fmtNum(pl.score, 1)}（覆盖 {pct0(pl.coverage, 0)}）
                </span>
                <ul className="ml-3">
                  {pl.drivers.map((x) => (
                    <li key={x.feature} className="text-slate-400" data-testid={`pm-cand-driver-${t}-${x.feature}`}>
                      <span className="font-mono">{x.feature}</span> = {fmtNum(x.value, 4)}，子项分 {fmtNum(x.subscore, 2)}，贡献 {fmtNum(x.contribution, 3)}
                      {x.definition ? `（${x.definition}）` : ''} <Ev ids={[x.evidence_id]} />
                    </li>
                  ))}
                </ul>
              </div>
            );
          })}
          <Ev ids={r.evidence_ids} testid={`pm-cand-evidence-${t}`} />
        </div>
      </details>
    </div>
  );
};

const Kv: React.FC<{ k: string; v: string; testid?: string }> = ({ k, v, testid }) => (
  <div className="p-2 rounded bg-slate-950/60 border border-slate-800">
    <div className="text-[10px] text-slate-500">{k}</div>
    <div className="font-mono mt-0.5 text-slate-100" data-testid={testid}>
      {v}
    </div>
  </div>
);
