import React, { useEffect, useMemo, useState } from 'react';
import { ArrowDownCircle, ArrowUpCircle, ShoppingCart } from 'lucide-react';
import type { BrainResponse, BypassEvent, FormalReport, TierData } from '../../api/types';
import type { RedTeamResponse } from '../../api/analytics';
import { Panel, PanelState } from '../v2/Panel';
import { PriceLevelBadge } from '../v2/PriceLevelBadge';
import { BOARD_CN, DASH, fmtAum, fmtInt, fmtPct, fmtYuan, toneCls } from '../v2/format';
import { EXEC_LABEL, execKind } from '../v2/orders';
import type { ApiState } from '../v2/useApi';

export const BRAIN_ACTION_CN: Record<string, string> = {
  avoid_new_buy: '不建议新开仓',
  caution: '谨慎',
  review_holding: '复核持仓',
};

interface Props {
  date: string;
  formal: ApiState<FormalReport>;
  brain: ApiState<BrainResponse>;
  bypass: ApiState<BypassEvent[]>;
  redteam: ApiState<RedTeamResponse>;
  onSelectTicker: (t: string) => void;
}

/** 三个资金档按接口给的 aum 从小到大排；档名由 aum 生成，不写死。 */
export const sortedTiers = (f: FormalReport | null): [string, TierData][] =>
  Object.entries(f?.tiers ?? {})
    .filter((e): e is [string, TierData] => Boolean(e[1]))
    .sort((a, b) => (a[1].aum ?? 0) - (b[1].aum ?? 0));

// 正式计划的下一交易日开盘委托：三个资金档，每笔委托的股数、参考价、金额、目标排名；
// 买不起一个最小申报单位（est_shares = 0）单独标出；同一行叠加大脑标记、重大事件、红队规则（都来自各自的接口）。
export const TierOrdersPanel: React.FC<Props> = ({ date, formal, brain, bypass, redteam, onSelectTicker }) => {
  const tiers = useMemo(() => sortedTiers(formal.data), [formal.data]);
  const [sel, setSel] = useState<string>('');
  useEffect(() => {
    if (tiers.length && !tiers.some(([k]) => k === sel)) setSel(tiers[0][0]);
  }, [tiers, sel]);
  const tier = tiers.find(([k]) => k === sel)?.[1];

  const flagBy = useMemo(() => {
    const m: Record<string, string> = {};
    brain.data?.memo?.flags?.forEach((f) => (m[f.ticker] = f.action));
    return m;
  }, [brain.data]);
  const majorBy = useMemo(() => {
    const m: Record<string, BypassEvent> = {};
    bypass.data?.forEach((e) => e.importance === 'major' && (m[e.ticker] = e));
    return m;
  }, [bypass.data]);
  const rtBy = useMemo(() => {
    const m: Record<string, string[]> = {};
    redteam.data?.rows?.forEach((r) => (m[r.ticker] = r.rules));
    return m;
  }, [redteam.data]);
  const ruleText = redteam.data?.meta?.rules ?? {};

  const orders = tier?.orders_next_open ?? [];
  const buys = orders.filter((o) => o.side === 'buy');
  const sells = orders.filter((o) => o.side === 'sell');
  // 可执行性分类见 v2/orders.ts（与 formal.py 同语义）：买不起只算买单；卖单不足一手不卖出；参考价缺失单列
  const kinds = orders.map((o) => execKind(o));
  const skipped = orders.filter((_, i) => kinds[i] === 'unaffordable');
  const belowLot = orders.filter((_, i) => kinds[i] === 'below_lot');
  const noRef = orders.filter((_, i) => kinds[i] === 'no_ref' || kinds[i] === 'no_ref_skip');
  const buySum = buys.reduce((s, o) => s + (o.est_value ?? 0), 0);
  const boards = Array.isArray(tier?.boards) ? (tier!.boards as unknown as string[]) : tier?.boards ? [String(tier.boards)] : [];

  return (
    <Panel
      testid="pm-orders"
      icon={<ShoppingCart className="w-4 h-4 text-cyan-400" />}
      title="正式计划 · 下一交易日开盘委托（三个资金档）"
      subtitle="委托由正式日报按规则生成（股数按 T 日收盘参考价估算，下一交易日开盘按规则成交）；大脑、事件、红队只作提示，不改委托。"
      sources={[
        { endpoint: formal.endpoint, asOf: formal.data?.as_of, status: formal.status, error: formal.error },
        { endpoint: brain.endpoint, asOf: brain.data?.memo?.as_of, status: brain.status, error: brain.error },
        { endpoint: bypass.endpoint, asOf: date, asOfNote: '接口不返回 as_of，按请求日期', status: bypass.status, error: bypass.error },
        { endpoint: redteam.endpoint, asOf: redteam.data?.meta?.as_of, status: redteam.status, error: redteam.error },
      ]}
      note="A 股配色：买入红、卖出绿。“买不起”= 有参考价的买单 est_shares 为 0：买不起一个最小申报单位，正式规则跳过、现金保留；“不足一手”= 卖单要减的金额不足一个申报单位，不卖出；“无参考价”= ref_close 缺失，无法估算。"
    >
      <PanelState status={formal.status} error={formal.error} what="正式日报" />
      {formal.data && (
        <div className="space-y-3">
          <div className="flex flex-wrap gap-1.5" role="tablist">
            {tiers.map(([k, t]) => (
              <button
                key={k}
                role="tab"
                data-testid={`pm-tier-tab-${k}`}
                onClick={() => setSel(k)}
                className={`px-3 py-1.5 rounded-lg text-xs border transition ${
                  k === sel ? 'bg-blue-600/30 border-blue-500/60 text-blue-100' : 'bg-slate-900 border-slate-700 text-slate-300 hover:text-white'
                }`}
              >
                {fmtAum(t.aum)}档 · <span data-testid={`pm-tier-count-${k}`}>{fmtInt(t.orders_next_open?.length ?? 0)}</span> 笔
              </button>
            ))}
          </div>

          {tier && (
            <>
              <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-8 gap-2 text-[11px]" data-testid={`pm-tier-summary-${sel}`}>
                <Stat label="本金" value={fmtYuan(tier.aum)} />
                <Stat label="总资产" value={fmtYuan(tier.equity)} testid={`pm-equity-${sel}`} />
                <Stat label="现金" value={fmtYuan(tier.cash)} testid={`pm-cash-${sel}`} />
                <Stat label="持仓" value={`${fmtInt(tier.holdings?.length ?? 0)} 只`} testid={`pm-holdings-count-${sel}`} />
                <Stat label="委托（买 / 卖）" value={`${fmtInt(buys.length)} / ${fmtInt(sells.length)}`} testid={`pm-buy-sell-${sel}`} />
                <Stat label="买单买不起，跳过" value={`${fmtInt(skipped.length)} 只`} cls={skipped.length ? 'text-amber-300' : undefined} testid={`pm-unaffordable-${sel}`} />
                <Stat
                  label="卖单不足一手 / 无参考价"
                  value={
                    <>
                      <span data-testid={`pm-belowlot-${sel}`}>{fmtInt(belowLot.length)}</span> 只 / <span data-testid={`pm-noref-${sel}`}>{fmtInt(noRef.length)}</span> 只
                    </>
                  }
                  cls={belowLot.length || noRef.length ? 'text-amber-300' : undefined}
                />
                <Stat label="计划买入金额（参考价，未含费用）" value={fmtYuan(buySum)} testid={`pm-buy-sum-${sel}`} />
                <Stat
                  label="目标只数 · 可选板块"
                  value={`${fmtInt(tier.top_n)} · ${boards.map((b) => BOARD_CN[b] ?? b).join('、') || DASH}`}
                />
              </div>
              <div className="text-[11px] text-slate-400 flex flex-wrap gap-x-4">
                <span>
                  开始以来收益 <span className={`font-mono ${toneCls(tier.return_since_start)}`} data-testid={`pm-return-${sel}`}>{fmtPct(tier.return_since_start)}</span>
                </span>
                <span>
                  同期研究池等权 <span className={`font-mono ${toneCls(tier.pool_ew_since_start)}`} data-testid={`pm-pool-${sel}`}>{fmtPct(tier.pool_ew_since_start)}</span>
                </span>
                {(tier.holdings?.length ?? 0) === 0 && <span className="text-slate-500">该档当前没有持仓（接口 holdings 为空）。</span>}
              </div>

              {(tier.holdings?.length ?? 0) > 0 && (
                <div className="border border-slate-800 rounded-lg overflow-x-auto">
                  <table className="w-full text-[11px] font-mono" data-testid={`pm-holdings-${sel}`}>
                    <thead className="bg-slate-900 text-slate-400 font-sans">
                      <tr>
                        <th className="text-left px-2 py-1.5">当前持仓</th>
                        <th className="text-left px-2">板块</th>
                        <th className="text-right px-2">股数</th>
                        <th className="text-right px-2">收盘价</th>
                        <th className="text-right px-2">市值</th>
                        <th className="text-right px-2">权重</th>
                      </tr>
                    </thead>
                    <tbody>
                      {tier.holdings.map((h) => (
                        <tr key={h.ticker} className="border-t border-slate-800/70 hover:bg-slate-900/60 cursor-pointer" onClick={() => onSelectTicker(h.ticker)}>
                          <td className="px-2 py-1">
                            <span className="text-cyan-300">{h.ticker}</span> <span className="font-sans text-slate-300">{h.name}</span>
                          </td>
                          <td className="px-2 font-sans text-slate-400">{BOARD_CN[h.board] ?? h.board}</td>
                          <td className="px-2 text-right">{fmtInt(h.shares)}</td>
                          <td className="px-2 text-right">{fmtYuan(h.price, 2)}</td>
                          <td className="px-2 text-right">{fmtYuan(h.value)}</td>
                          <td className="px-2 text-right">{fmtPct(h.weight, 2, false)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              <div className="border border-slate-800 rounded-lg overflow-x-auto max-h-[560px] overflow-y-auto">
                <table className="w-full text-[11px] whitespace-nowrap" data-testid={`pm-orders-table-${sel}`}>
                  <thead className="bg-slate-900 text-slate-400 sticky top-0">
                    <tr>
                      <th className="text-left px-2 py-1.5">方向</th>
                      <th className="text-left px-2">代码 / 名称</th>
                      <th className="text-left px-2">板块</th>
                      <th className="text-right px-2">股数</th>
                      <th className="text-right px-2">参考价</th>
                      <th className="text-right px-2">金额</th>
                      <th className="text-right px-2">目标排名</th>
                      <th className="text-left px-2">可执行性</th>
                      <th className="text-left px-2">大脑</th>
                      <th className="text-left px-2">重大事件</th>
                      <th className="text-left px-2">红队规则 {redteam.data?.meta?.rule_version ?? ''}</th>
                    </tr>
                  </thead>
                  <tbody className="font-mono">
                    {orders.length === 0 && (
                      <tr>
                        <td colSpan={11} className="px-2 py-4 text-center text-slate-500 font-sans">
                          该档这一天没有开盘委托（orders_next_open 为空）。
                        </td>
                      </tr>
                    )}
                    {orders.map((o, i) => {
                      const lab = EXEC_LABEL[kinds[i]];
                      const skip = lab.warn;
                      const flag = flagBy[o.ticker];
                      const ev = majorBy[o.ticker];
                      const rules = rtBy[o.ticker];
                      return (
                        <tr
                          key={`${o.side}-${o.ticker}`}
                          data-testid="pm-order-row"
                          data-ticker={o.ticker}
                          className={`border-t border-slate-800/70 hover:bg-slate-900/60 cursor-pointer ${skip ? 'bg-amber-950/10' : ''}`}
                          onClick={() => onSelectTicker(o.ticker)}
                        >
                          <td className="px-2 py-1 font-sans">
                            {o.side === 'buy' ? (
                              <span className="inline-flex items-center gap-1 text-rose-400" data-testid={`pm-side-${o.ticker}`}>
                                <ArrowUpCircle className="w-3 h-3" />
                                买入
                              </span>
                            ) : (
                              <span className="inline-flex items-center gap-1 text-emerald-400" data-testid={`pm-side-${o.ticker}`}>
                                <ArrowDownCircle className="w-3 h-3" />
                                卖出
                              </span>
                            )}
                          </td>
                          <td className="px-2">
                            <span className="text-cyan-300">{o.ticker}</span> <span className="font-sans text-slate-300">{o.name}</span>
                          </td>
                          <td className="px-2 font-sans text-slate-400">{BOARD_CN[o.board] ?? o.board}</td>
                          <td className={`px-2 text-right ${skip ? 'text-amber-300' : 'text-slate-100'}`} data-testid={`pm-shares-${o.ticker}`}>
                            {fmtInt(o.est_shares)}
                          </td>
                          <td className="px-2 text-right">
                            <PriceLevelBadge kind="ref" price={o.ref_close} source="T 日收盘参考价（formal.orders_next_open.ref_close）" testid={`pm-ref-${o.ticker}`} />
                          </td>
                          <td className="px-2 text-right text-slate-200" data-testid={`pm-value-${o.ticker}`}>
                            {fmtYuan(o.est_value)}
                          </td>
                          <td className="px-2 text-right text-slate-400">{fmtInt(o.rank_in_target)}</td>
                          <td className="px-2 font-sans" data-testid={`pm-skip-${o.ticker}`} data-exec={kinds[i]}>
                            <span className={lab.warn ? 'text-amber-300' : 'text-slate-500'} title={lab.title}>
                              {lab.text}
                            </span>
                          </td>
                          <td className="px-2 font-sans" data-testid={`pm-brain-${o.ticker}`}>
                            {flag ? (
                              <span className={flag === 'avoid_new_buy' ? 'text-rose-300 font-semibold' : 'text-amber-300'}>{BRAIN_ACTION_CN[flag] ?? flag}</span>
                            ) : (
                              <span className="text-slate-600">{brain.status === 'ok' ? '无标记' : DASH}</span>
                            )}
                          </td>
                          <td className="px-2 font-sans" data-testid={`pm-bypass-${o.ticker}`} title={ev ? (Array.isArray(ev.summaries) ? ev.summaries.join('\n') : String(ev.summaries)) : ''}>
                            {ev ? <span className="text-rose-300">重大</span> : <span className="text-slate-600">{bypass.status === 'ok' ? '无' : DASH}</span>}
                          </td>
                          <td className="px-2 font-sans" data-testid={`pm-rt-${o.ticker}`} data-rules={(rules ?? []).join(',')}>
                            {rules === undefined ? (
                              <span className="text-slate-600">{DASH}</span>
                            ) : rules.length === 0 ? (
                              <span className="text-slate-600">未命中</span>
                            ) : (
                              <span className="flex flex-wrap gap-1">
                                {rules.map((r) => (
                                  <span key={r} className="px-1 rounded bg-slate-800 text-slate-200 font-mono text-[10px]" title={ruleText[r] ?? r}>
                                    {r}
                                  </span>
                                ))}
                              </span>
                            )}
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

const Stat: React.FC<{ label: string; value: React.ReactNode; cls?: string; testid?: string }> = ({ label, value, cls, testid }) => (
  <div className="p-2 rounded bg-slate-950/70 border border-slate-800">
    <div className="text-[10px] text-slate-400">{label}</div>
    <div className={`font-mono font-bold mt-0.5 ${cls ?? 'text-white'}`} data-testid={testid}>
      {value}
    </div>
  </div>
);
