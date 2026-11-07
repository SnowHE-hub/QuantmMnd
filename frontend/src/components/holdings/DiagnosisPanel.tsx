import React from 'react';
import { Stethoscope, Repeat } from 'lucide-react';
import { ACTION_TONE, REGIME_CN, RULE_STATUS_CN, type Diagnosis, type DiagnosisDetail, type DiagnosisHolding, type RuleFull, type Swap } from '../../api/holdings';
import { Panel, PanelState } from '../v2/Panel';
import { PriceLevelBadge } from '../v2/PriceLevelBadge';
import { ScoreBar } from '../v2/ScoreBar';
import { DASH, fmtInt, fmtNum, fmtPct, fmtYuan, isNum, toneCls } from '../v2/format';
import type { ApiState } from '../v2/useApi';
import { btnGhost } from './common';

// 每只持仓的诊断（/diagnosis）：六个动作之一、触发的规则与说明、价位、建议股数、按 as_of 收盘估算的卖出到手金额、可执行性、证据编号。
// 评分与态势是临时提供者（interim），页面照实标注；全部阈值是待验证的研究臂。
export const DiagnosisPanel: React.FC<{
  diag: ApiState<Diagnosis>;
  hasPositions: boolean;
  detailTicker: string | null;
  onDetail: (t: string | null) => void;
  detail: ApiState<DiagnosisDetail>;
}> = ({ diag, hasPositions, detailTicker, onDetail, detail }) => {
  const d = diag.data;
  const m = d?.meta;
  return (
    <Panel
      testid="hv-diag"
      icon={<Stethoscope className="w-4 h-4 text-rose-300" />}
      title={`持仓诊断（${d?.as_of ?? DASH}）`}
      subtitle={d ? `优先级：${d.precedence}；规则版本 ${d.config_version ?? DASH}，风格 ${d.style ?? DASH}` : '每只持仓一个动作，附触发规则、价位、建议股数和证据编号。'}
      sources={[
        { endpoint: diag.endpoint, asOf: d?.as_of, status: diag.status, error: diag.error, refreshing: diag.refreshing },
        ...(detail.endpoint ? [{ endpoint: detail.endpoint, asOf: detail.data?.as_of, status: detail.status, error: detail.error, refreshing: detail.refreshing }] : []),
      ]}
      note="诊断只是提示，不连接券商、不下单；建议股数按申报单位取整，到手金额按 as_of 收盘价估算（含佣金、过户费、印花税、模拟冲击成本、红利税），实际成交会不同。"
    >
      {!hasPositions && diag.status === 'idle' && <div className="text-xs text-slate-500 py-2">没有持仓，无从诊断。</div>}
      {!diag.refreshing && <PanelState status={diag.status} error={diag.error} what="持仓诊断（每次约需几秒）" />}
      {d && (
        <div className="space-y-3 text-xs">
          <div className="p-2 rounded border border-amber-800/60 bg-amber-950/20 text-[11px] text-amber-200" data-testid="hv-diag-interim">
            {d.interim_notice}
          </div>
          <div className="flex flex-wrap gap-1.5" data-testid="hv-diag-summary">
            {d.actions.map((a) => (
              <span key={a} className={`px-2 py-0.5 rounded border text-[11px] ${ACTION_TONE[a] ?? 'bg-slate-800 text-slate-200 border-slate-600'}`} data-testid={`hv-diag-summary-${a}`} data-n={d.summary[a] ?? 0}>
                {a} {fmtInt(d.summary[a] ?? 0)}
              </span>
            ))}
          </div>
          {m && (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-2 text-[11px] text-slate-400">
              <div>
                评分：{m.scores?.source ?? DASH}（{m.scores?.score_date ?? DASH}）{m.scores?.interim ? <span className="text-amber-300"> · 临时</span> : null}
              </div>
              <div>
                市场态势：<span className="text-slate-200" data-testid="hv-diag-regime">{REGIME_CN[m.regime?.label ?? ''] ?? m.regime?.label ?? DASH}</span>（{m.regime?.source ?? DASH}）
                {m.regime?.interim ? <span className="text-amber-300"> · 临时</span> : null}
              </div>
              <div>
                换股候选池：{m.candidate_universe?.source ?? DASH} · 下一交易日 {m.next_session ?? DASH}
              </div>
              {m.event_sources && (
                <div className="md:col-span-3">
                  事件来源：
                  {Object.entries(m.event_sources).map(([k, s]) => (
                    <span key={k} className={`ml-2 font-mono ${s === 'ok' ? 'text-slate-400' : 'text-amber-300'}`} title={s}>
                      {k}
                      {s === 'ok' ? '' : '（缺失）'}
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}
          {d.holdings.length === 0 && <div className="text-slate-500">接口没有返回持仓的诊断（这一天没有持仓）。</div>}
          {d.holdings.map((h) => (
            <HoldingCard key={h.ticker} h={h} open={detailTicker === h.ticker} onToggle={() => onDetail(detailTicker === h.ticker ? null : h.ticker)} detail={detailTicker === h.ticker ? detail : null} />
          ))}
        </div>
      )}
    </Panel>
  );
};

const HoldingCard: React.FC<{ h: DiagnosisHolding; open: boolean; onToggle: () => void; detail: ApiState<DiagnosisDetail> | null }> = ({ h, open, onToggle, detail }) => {
  const lv = h.price_levels;
  const p = h.position;
  const close = p?.close;
  const es = h.estimated_sell;
  const zoneInverted = isNum(lv.sell_zone_low) && isNum(lv.sell_zone_high) && lv.sell_zone_low > lv.sell_zone_high;
  return (
    <div className="p-3 rounded-lg border border-slate-800 bg-slate-950/50 space-y-2" data-testid="hv-diag-row" data-ticker={h.ticker} data-action={h.action}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-cyan-300">{h.ticker}</span>
        <span className="text-slate-300">{h.name}</span>
        <span className={`px-2 py-0.5 rounded border font-semibold ${ACTION_TONE[h.action] ?? 'bg-slate-800 text-slate-200 border-slate-600'}`} data-testid={`hv-diag-action-${h.ticker}`}>
          {h.action}
        </span>
        <span className="text-[11px] text-slate-500 font-mono" data-testid={`hv-diag-rules-${h.ticker}`} data-rules={h.triggered_rules.join(',')}>
          {h.triggered_rules.length ? `触发：${h.triggered_rules.join('、')}` : '没有规则触发'}
        </span>
        <span className="ml-auto text-[11px] text-slate-400 font-mono">
          收盘 {fmtNum(close, 2)} · 浮盈 <span className={toneCls(p?.unrealized_pct)}>{fmtPct(p?.unrealized_pct)}</span>
        </span>
      </div>
      <p className="text-[11px] text-slate-300 leading-relaxed" data-testid={`hv-diag-reason-${h.ticker}`}>
        {h.reason || DASH}
      </p>
      {h.decision_item_id && (
        <p className="text-[10px] text-slate-500 font-mono break-all" data-testid={`hv-diag-item-${h.ticker}`}>
          记录编号 {h.decision_item_id}
        </p>
      )}
      {h.skipped.length > 0 && (
        <div className="text-[11px] text-amber-300">
          {h.skipped.map((s, i) => (
            <div key={i}>
              没采用「{s.action}」：{s.why}（{s.rules.join('、')}）
            </div>
          ))}
        </div>
      )}
      <div className="flex flex-wrap gap-1.5 items-center">
        <PriceLevelBadge kind="stop" price={lv.stop} refPrice={close} source={`止损价（${lv.sources?.stop ?? '—'}）`} testid={`hv-diag-stop-${h.ticker}`} />
        <PriceLevelBadge kind="target" price={lv.take_profit} refPrice={close} label="下一档止盈" source={`止盈阶梯（${lv.sources?.take_profit ?? '—'}）`} testid={`hv-diag-tp-${h.ticker}`} />
        {lv.trailing_take_profit !== undefined && <PriceLevelBadge kind="target" price={lv.trailing_take_profit} refPrice={close} label="回撤止盈" source="R3_drawdown_tp" />}
        <PriceLevelBadge kind="ref" price={lv.ma20} label="MA20" source="R2 均线（前复权）" />
        <PriceLevelBadge kind="ref" price={lv.ma60} label="MA60" source="R2 均线（前复权）" />
        <span className="text-[10px] text-slate-500" data-testid={`hv-diag-zone-${h.ticker}`}>
          过热区（R4）：
          {!isNum(lv.sell_zone_low) ? DASH : zoneInverted ? `未进入（下沿 ${fmtNum(lv.sell_zone_low, 2)} 高于当日最高 ${fmtNum(lv.sell_zone_high, 2)}）` : `${fmtNum(lv.sell_zone_low, 2)} ～ ${fmtNum(lv.sell_zone_high, 2)}`}
        </span>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-[11px]">
        <div className="p-2 rounded bg-slate-900/60 border border-slate-800">
          <div className="text-[10px] text-slate-500">建议股数</div>
          <div className="font-mono text-slate-100" data-testid={`hv-diag-shares-${h.ticker}`}>
            {isNum(h.suggested_shares) ? `${fmtInt(h.suggested_shares)} 股` : DASH}
            {isNum(h.sell_fraction) && <span className="text-slate-500">（比例 {fmtPct(h.sell_fraction, 0, false)}）</span>}
          </div>
          {h.suggested_shares_note && <div className="text-[10px] text-amber-300">{h.suggested_shares_note}</div>}
        </div>
        <div className="p-2 rounded bg-slate-900/60 border border-slate-800" title={es?.note}>
          <div className="text-[10px] text-slate-500">预计到手（按 as_of 收盘估算）</div>
          <div className="font-mono text-slate-100" data-testid={`hv-diag-net-${h.ticker}`}>
            {es ? fmtYuan(es.net, 2) : DASH}
          </div>
          {es && (
            <div className="text-[10px] text-slate-500 font-mono">
              成交额 {fmtYuan(es.gross, 2)} − 佣金 {fmtNum(es.commission, 2)} − 过户 {fmtNum(es.transfer, 2)} − 印花 {fmtNum(es.stamp, 2)} − 冲击 {fmtNum(es.slippage, 2)}（{fmtNum(es.slip_bp, 0)}bp）− 红利税 {fmtNum(es.dividend_tax, 2)}
            </div>
          )}
        </div>
        <div className="p-2 rounded bg-slate-900/60 border border-slate-800">
          <div className="text-[10px] text-slate-500">可执行性（{h.execution?.next_session ?? DASH} 开盘）</div>
          {h.execution ? (
            <div className="font-mono text-slate-200" data-testid={`hv-diag-exec-${h.ticker}`}>
              可卖 {fmtInt(h.execution.sellable_next_session)} 股 · {h.execution.fillable_today ? '可成交' : '不可成交'}
              {h.execution.limit_down_close && <span className="text-emerald-300"> · 收盘封跌停</span>}
              {h.execution.one_line_limit_down && <span className="text-emerald-300"> · 一字跌停</span>}
              {h.execution.no_bar_today && <span className="text-amber-300"> · 当天没有 K 线（停牌？）</span>}
            </div>
          ) : (
            <div className="text-slate-500">{DASH}（不是卖出类动作）</div>
          )}
        </div>
        <div className="p-2 rounded bg-slate-900/60 border border-slate-800">
          <ScoreBar
            label={`评分百分位${h.score?.interim ? '（临时）' : ''}`}
            value={h.score?.pct ?? null}
            hint={`${h.score?.source ?? '—'} · ${h.score?.score_date ?? '—'}`}
            testid={`hv-diag-score-${h.ticker}`}
          />
          <div className="text-[10px] text-slate-500 mt-0.5">
            风险分档：波动 {h.score?.vol_bucket ?? DASH} · beta {h.score?.beta_bucket ?? DASH}（0 低 / 1 中 / 2 高）
          </div>
        </div>
      </div>
      {h.add && (
        <div className="text-[11px] text-sky-200" data-testid={`hv-diag-add-${h.ticker}`}>
          加仓估算：买 {fmtInt(h.add.shares)} 股 @ {fmtNum(h.add.price, 2)}，成交额 {fmtYuan(h.add.gross, 2)}，费用 {fmtNum(h.add.cost, 2)}，预算 {fmtYuan(h.add.budget, 2)}（{h.add.cap_note ?? ''}）
        </div>
      )}
      {h.swap && <SwapBox s={h.swap} title="换股配对（已触发）" />}
      <div className="flex flex-wrap gap-1">
        {h.evidence_ids.map((e) => (
          <span key={e} className="px-1 rounded bg-slate-800 text-[10px] font-mono text-slate-400" data-testid="hv-diag-evidence">
            {e}
          </span>
        ))}
      </div>
      {h.data_notes.length > 0 && <div className="text-[10px] text-amber-300">数据说明：{h.data_notes.join('；')}</div>}
      <button className={btnGhost} data-testid={`hv-diag-detail-btn-${h.ticker}`} onClick={onToggle}>
        {open ? '收起规则明细' : '规则明细与换股配对'}
      </button>
      {open && detail && <RuleDetail detail={detail} />}
    </div>
  );
};

const RuleDetail: React.FC<{ detail: ApiState<DiagnosisDetail> }> = ({ detail }) => {
  const h = detail.data?.holding;
  const r7 = h?.rules.find((r) => r.rule_id === 'R7_alpha_swap') as RuleFull | undefined;
  return (
    <div className="space-y-2" data-testid="hv-diag-detail">
      <PanelState status={detail.status} error={detail.error} what="规则明细" />
      {h && (
        <>
          <table className="w-full text-[11px]" data-testid="hv-rules-table">
            <thead className="text-slate-500">
              <tr>
                <th className="text-left font-normal py-1">规则</th>
                <th className="text-left font-normal">状态</th>
                <th className="text-left font-normal">建议</th>
                <th className="text-left font-normal">说明（含数值依据）</th>
              </tr>
            </thead>
            <tbody>
              {h.rules.map((r) => (
                <tr key={r.rule_id} className="border-t border-slate-800/70 align-top" data-testid="hv-rule-row" data-rule={r.rule_id} data-status={r.status}>
                  <td className="py-1 pr-2 font-mono text-slate-200 whitespace-nowrap">
                    {r.rule_id}
                    <div className="font-sans text-[10px] text-slate-500">{r.name}</div>
                  </td>
                  <td className={`pr-2 whitespace-nowrap ${r.status === 'triggered' ? 'text-rose-300' : r.status === 'insufficient_data' ? 'text-amber-300' : 'text-slate-400'}`}>
                    {RULE_STATUS_CN[r.status] ?? r.status}
                  </td>
                  <td className="pr-2 whitespace-nowrap text-slate-300">{r.suggested_action ?? DASH}</td>
                  <td className="text-slate-400">
                    {r.explanation}
                    {r.evidence?.evidence_ids?.length > 0 && <div className="text-[10px] font-mono text-slate-500">证据：{r.evidence.evidence_ids.join('、')}</div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="p-2 rounded border border-purple-900/60 bg-purple-950/10 space-y-1" data-testid="hv-swap" data-status={r7?.status ?? ''}>
            <div className="flex items-center gap-1.5 text-[11px] font-semibold text-purple-200">
              <Repeat className="w-3.5 h-3.5" /> 换股配对（R7 Alpha 衰减换股）：{r7 ? RULE_STATUS_CN[r7.status] ?? r7.status : '接口没有返回 R7'}
            </div>
            {r7 && <div className="text-[11px] text-slate-300" data-testid="hv-swap-explanation">{r7.explanation}</div>}
            {Array.isArray(r7?.evidence?.numbers?.evaluated) && (
              <table className="w-full text-[11px] font-mono" data-testid="hv-swap-evaluated">
                <thead className="text-slate-500 font-sans">
                  <tr>
                    <th className="text-left font-normal">候选</th>
                    <th className="text-right font-normal">评分百分位</th>
                    <th className="text-right font-normal">净增益下界</th>
                    <th className="text-right font-normal">点估计</th>
                    <th className="text-right font-normal">双边成本</th>
                    <th className="text-right font-normal">门槛</th>
                    <th className="text-right font-normal">结论</th>
                  </tr>
                </thead>
                <tbody>
                  {(r7!.evidence.numbers.evaluated as any[]).map((e) => (
                    <tr key={e.candidate} className="border-t border-slate-800/70" data-testid="hv-swap-row" data-candidate={e.candidate} data-passes={String(e.passes)}>
                      <td className="text-cyan-300">{e.candidate}</td>
                      <td className="text-right">{fmtNum(e.candidate_pct, 1)}</td>
                      <td className={`text-right ${toneCls(e.net_gain_lower)}`}>{fmtYuan(e.net_gain_lower, 0)}</td>
                      <td className={`text-right ${toneCls(e.net_gain_point)}`}>{fmtYuan(e.net_gain_point, 0)}</td>
                      <td className="text-right">{fmtYuan(e.round_trip_cost, 2)}</td>
                      <td className="text-right">{fmtYuan(e.hurdle, 0)}</td>
                      <td className={`text-right font-sans ${e.passes ? 'text-purple-300' : 'text-slate-400'}`}>{e.passes ? '过门槛' : '未过门槛，不换'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {r7?.extra?.swap && <SwapBox s={r7.extra.swap} title="最优候选的测算" />}
          </div>
        </>
      )}
    </div>
  );
};

const SwapBox: React.FC<{ s: Swap; title: string }> = ({ s, title }) => {
  const e = s.expected;
  return (
    <div className="p-2 rounded bg-slate-950/70 border border-slate-800 text-[11px] text-slate-300 space-y-0.5" data-testid="hv-swap-box" data-passes={String(s.passes)}>
      <div className="font-semibold text-slate-200">
        {title}：{s.candidate} {s.candidate_name}（评分百分位 {fmtNum(s.hold_pct, 0)} → {fmtNum(s.candidate_pct, 0)}）
      </div>
      <div className="font-mono">
        卖出 {fmtInt(s.sell.shares)} 股 @ {fmtNum(s.sell.price, 2)}，到手 {fmtYuan(s.sell.net, 2)}（成本 {fmtNum(s.sell.cost, 2)}）；买入 {fmtInt(s.buy.shares)} 股 @ {fmtNum(s.buy.price, 2)}（成本 {fmtNum(s.buy.cost, 2)}），整手剩余现金 {fmtYuan(s.leftover_cash, 2)}
      </div>
      <div className="font-mono">
        历史 {e.horizon} 超额：持仓 {fmtPct(e.e_hold)} / 候选 {fmtPct(e.e_cand)}，差 {fmtPct(e.diff)}（标准误 {fmtPct(e.diff_se, 2, false)}，{fmtInt(e.n_dates)} 期，{e.first} ～ {e.last}，下界 {fmtPct(e.diff_lower)}）
      </div>
      <div className="font-mono" data-testid="hv-swap-gain">
        预期净增益下界 <span className={toneCls(s.net_gain_lower)}>{fmtYuan(s.net_gain_lower, 2)}</span> vs 门槛 {fmtYuan(s.hurdle, 2)} →{' '}
        <span className={s.passes ? 'text-purple-300' : 'text-slate-400'}>{s.passes ? '过门槛' : '未过门槛：按验收口径不换'}</span>
      </div>
      <div className="text-[10px] text-slate-500">{e.label}；{(e.caveats ?? []).join('；')}</div>
    </div>
  );
};
