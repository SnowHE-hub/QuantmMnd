import React, { useState } from 'react';
import { Wallet } from 'lucide-react';
import { HoldingsError, holdingsApi, type Lot, type Txn, type Valuation } from '../../api/holdings';
import { Panel, PanelState } from '../v2/Panel';
import { DASH, fmtInt, fmtNum, fmtPct, fmtYuan, toneCls } from '../v2/format';
import type { ApiState } from '../v2/useApi';
import { btnDanger, btnGhost } from './common';

const TXN_CN: Record<string, string> = { buy: '买入', sell: '卖出', dividend: '分红', adjust: '调整' };

// 持仓表：估值来自 /valuation（流水重放、分红送转按除权日调整、移动加权成本、T+1 可卖），批次来自 /lots，流水来自 /transactions。
// A 股配色：浮盈红、浮亏绿；没有行情的持仓市值与浮盈显示 “—” 并写明原因（接口 notes）。
export const PositionsPanel: React.FC<{
  val: ApiState<Valuation>;
  lots: ApiState<Lot[]>;
  txns: ApiState<Txn[]>;
  onEditLot: (l: Lot) => void;
  onChanged: () => void;
}> = ({ val, lots, txns, onEditLot, onChanged }) => {
  const v = val.data;
  const s = v?.summary;
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [confirm, setConfirm] = useState<string | null>(null); // `lot-<id>` / `txn-<id>`
  const [msg, setMsg] = useState<string | null>(null);
  const byTicker = (t: string) => (lots.data ?? []).filter((l) => l.ticker === t);
  const others = (txns.data ?? []).filter((x) => x.lot_id === null);

  const del = async (kind: 'lot' | 'txn', id: number) => {
    setMsg(null);
    try {
      if (kind === 'lot') await holdingsApi.deleteLot(id);
      else await holdingsApi.deleteTransaction(id);
      setMsg(`已删除${kind === 'lot' ? '批次' : '流水'} #${id}`);
      setConfirm(null);
      onChanged();
    } catch (e) {
      setMsg(e instanceof HoldingsError ? `删除失败：${e.message}` : String(e));
    }
  };

  return (
    <Panel
      testid="hv-positions"
      icon={<Wallet className="w-4 h-4 text-cyan-400" />}
      title={`持仓（${v?.as_of ?? DASH} 收盘估值）`}
      subtitle="股数与成本只以流水为准（批次 = 买入流水）；分红送转按除权日、与 ledger 同口径；成本为移动加权平均（含买入费用），摊薄成本扣掉归属的现金红利。"
      sources={[
        { endpoint: val.endpoint, asOf: v?.as_of, status: val.status, error: val.error, refreshing: val.refreshing },
        { endpoint: lots.endpoint, asOf: null, asOfNote: '账本记录，没有 as_of', status: lots.status, error: lots.error, refreshing: lots.refreshing },
        { endpoint: txns.endpoint, asOf: null, asOfNote: '账本记录，没有 as_of', status: txns.status, error: txns.error, refreshing: txns.refreshing },
      ]}
      note={v?.checks ? `会计核对：${v.checks.identity}，最大偏差 ${fmtNum(v.checks.cashflow_identity_max_abs, 6)} 元 → ${v.checks.passed ? '通过' : '未通过'}` : undefined}
    >
      {!val.refreshing && <PanelState status={val.status} error={val.error} what="持仓估值" />}
      {v && s && (
        <div className="space-y-3">
          <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-8 gap-2 text-[11px]" data-testid="hv-summary">
            <Stat k="持仓只数" v={`${fmtInt(s.n_positions)} 只`} testid="hv-sum-n" />
            <Stat k="市值（收盘）" v={fmtYuan(s.market_value, 2)} testid="hv-sum-mv" />
            <Stat k="持仓成本" v={fmtYuan(s.cost_basis, 2)} testid="hv-sum-cost" />
            <Stat k="浮动盈亏" v={fmtYuan(s.unrealized_pnl, 2)} cls={toneCls(s.unrealized_pnl)} testid="hv-sum-pnl" />
            <Stat k="已实现盈亏" v={fmtYuan(s.realized_pnl, 2)} cls={toneCls(s.realized_pnl)} testid="hv-sum-realized" />
            <Stat k="累计现金红利" v={fmtYuan(s.dividends_total, 2)} />
            <Stat k="本金" v={fmtYuan(s.capital)} />
            <Stat k="持仓 / 本金" v={fmtPct(s.exposure_of_capital, 1, false)} testid="hv-sum-exposure" />
          </div>
          <div className="text-[11px]" data-testid="hv-check">
            会计核对 <span className={v.checks.passed ? 'text-emerald-300' : 'text-rose-300'}>{v.checks.passed ? '通过' : '未通过'}</span>
            {s.missing_price.length > 0 && <span className="ml-3 text-amber-300">没有行情：{s.missing_price.join('、')}</span>}
          </div>

          <div className="border border-slate-800 rounded-lg overflow-x-auto">
            <table className="w-full text-[11px] whitespace-nowrap" data-testid="hv-positions-table">
              <thead className="bg-slate-900 text-slate-400">
                <tr>
                  <th className="text-left px-2 py-1.5">代码 / 名称</th>
                  <th className="text-left px-2">板块</th>
                  <th className="text-right px-2">股数</th>
                  <th className="text-right px-2" title="as_of 当天可卖（T+1） / 下一交易日可卖">可卖（今 / 下一交易日）</th>
                  <th className="text-right px-2">平均成本</th>
                  <th className="text-right px-2">摊薄成本</th>
                  <th className="text-right px-2">收盘价（日期）</th>
                  <th className="text-right px-2">市值</th>
                  <th className="text-right px-2">浮盈（元）</th>
                  <th className="text-right px-2">浮盈（%）</th>
                  <th className="text-right px-2">含分红总收益</th>
                  <th className="text-right px-2">持有天数（自然日 / 交易日）</th>
                  <th className="text-right px-2">权重</th>
                  <th className="text-left px-2">批次</th>
                </tr>
              </thead>
              <tbody className="font-mono">
                {v.positions.length === 0 && (
                  <tr>
                    <td colSpan={14} className="px-2 py-4 text-center text-slate-500 font-sans">
                      这个账户在 {v.as_of} 没有持仓（接口 positions 为空）。用下面的表单录入一笔买入。
                    </td>
                  </tr>
                )}
                {v.positions.map((p) => {
                  const mine = byTicker(p.ticker);
                  const isOpen = open[p.ticker];
                  return (
                    <React.Fragment key={p.ticker}>
                      <tr className="border-t border-slate-800/70" data-testid="hv-pos-row" data-ticker={p.ticker}>
                        <td className="px-2 py-1">
                          <span className="text-cyan-300">{p.ticker}</span> <span className="font-sans text-slate-300">{p.name}</span>
                        </td>
                        <td className="px-2 font-sans text-slate-400">{p.board || DASH}</td>
                        <td className="px-2 text-right" data-testid={`hv-pos-shares-${p.ticker}`}>{fmtInt(p.shares)}</td>
                        <td className="px-2 text-right" data-testid={`hv-pos-sellable-${p.ticker}`}>
                          {fmtInt(p.sellable_today)} / {fmtInt(p.sellable_next_session)}
                        </td>
                        <td className="px-2 text-right" data-testid={`hv-pos-cost-${p.ticker}`}>{fmtNum(p.avg_cost, 4)}</td>
                        <td className="px-2 text-right text-slate-400">{fmtNum(p.diluted_cost, 4)}</td>
                        <td className="px-2 text-right" data-testid={`hv-pos-close-${p.ticker}`}>
                          {fmtNum(p.close, 2)}
                          <span className={`ml-1 ${p.stale_price ? 'text-amber-300' : 'text-slate-500'}`}>{p.close_date ? `（${p.close_date.slice(5)}）` : ''}</span>
                        </td>
                        <td className="px-2 text-right" data-testid={`hv-pos-mv-${p.ticker}`}>{fmtYuan(p.market_value, 2)}</td>
                        <td className={`px-2 text-right ${toneCls(p.unrealized_pnl)}`} data-testid={`hv-pos-pnl-${p.ticker}`}>{fmtYuan(p.unrealized_pnl, 2)}</td>
                        <td className={`px-2 text-right ${toneCls(p.unrealized_pct)}`} data-testid={`hv-pos-pnlpct-${p.ticker}`}>{fmtPct(p.unrealized_pct)}</td>
                        <td className={`px-2 text-right ${toneCls(p.total_return_incl_div)}`}>{fmtPct(p.total_return_incl_div)}</td>
                        <td className="px-2 text-right text-slate-400">
                          {fmtInt(p.holding_days)} / {fmtInt(p.holding_trading_days)}
                        </td>
                        <td className="px-2 text-right">{fmtPct(p.weight, 1, false)}</td>
                        <td className="px-2 font-sans">
                          <button className="text-sky-300 hover:underline" data-testid={`hv-pos-lots-btn-${p.ticker}`} onClick={() => setOpen((o) => ({ ...o, [p.ticker]: !o[p.ticker] }))}>
                            {isOpen ? '收起' : `展开 ${fmtInt(mine.length)} 笔`}
                          </button>
                        </td>
                      </tr>
                      {p.notes.length > 0 && (
                        <tr>
                          <td colSpan={14} className="px-2 pb-1 text-[10px] text-amber-300 font-sans">
                            {p.notes.join('；')}
                          </td>
                        </tr>
                      )}
                      {isOpen &&
                        mine.map((l) => (
                          <tr key={l.id} className="bg-slate-950/60 text-slate-300" data-testid="hv-lot-row" data-lot-id={l.id} data-ticker={l.ticker}>
                            <td className="px-2 py-1 pl-6 font-sans text-slate-400" colSpan={2}>
                              批次 #{l.id} · {l.origin === 'buy' ? '买入' : '公司行为'} · {l.buy_date}
                            </td>
                            <td className="px-2 text-right">{fmtInt(l.shares)}</td>
                            <td />
                            <td className="px-2 text-right">{fmtNum(l.price, 4)}</td>
                            <td className="px-2 text-right text-slate-500">费 {fmtNum(l.fees, 2)}</td>
                            <td colSpan={5} className="px-2 font-sans text-slate-400 truncate max-w-[260px]" title={l.rationale ?? ''}>
                              {l.rationale ? `逻辑：${l.rationale}` : '（没写买入逻辑）'}
                              {l.note ? ` · ${l.note}` : ''}
                            </td>
                            <td colSpan={3} className="px-2 font-sans text-right space-x-1">
                              <button className={btnGhost} data-testid={`hv-lot-edit-${l.id}`} onClick={() => onEditLot(l)}>
                                修改
                              </button>
                              {confirm === `lot-${l.id}` ? (
                                <button className={btnDanger} data-testid={`hv-lot-delete-confirm-${l.id}`} onClick={() => del('lot', l.id)}>
                                  确认删除
                                </button>
                              ) : (
                                <button className={btnDanger} data-testid={`hv-lot-delete-${l.id}`} onClick={() => setConfirm(`lot-${l.id}`)}>
                                  删除
                                </button>
                              )}
                            </td>
                          </tr>
                        ))}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>

          {v.closed.length > 0 && (
            <div className="text-[11px] text-slate-400" data-testid="hv-closed">
              已清仓：
              {v.closed.map((c) => (
                <span key={c.ticker} className="ml-2 font-mono">
                  {c.ticker} 已实现 <span className={toneCls(c.realized_pnl)}>{fmtYuan(c.realized_pnl, 2)}</span>
                </span>
              ))}
            </div>
          )}

          <div>
            <div className="text-xs font-semibold text-slate-200 mb-1">
              其他流水（卖出 / 分红 / 调整）<span className="text-slate-500 font-normal">· 买入流水随批次增删</span>
            </div>
            {others.length === 0 ? (
              <div className="text-[11px] text-slate-500">没有。</div>
            ) : (
              <table className="w-full text-[11px] font-mono" data-testid="hv-txns-table">
                <tbody>
                  {others.map((x) => (
                    <tr key={x.id} className="border-t border-slate-800/70" data-testid="hv-txn-row" data-txn-id={x.id} data-type={x.type}>
                      <td className="py-1 text-slate-400">#{x.id}</td>
                      <td className={x.type === 'sell' ? 'text-emerald-300' : 'text-slate-300'}>{TXN_CN[x.type] ?? x.type}</td>
                      <td className="text-cyan-300">{x.ticker}</td>
                      <td>{x.trade_date}</td>
                      <td className="text-right">{fmtInt(x.shares)} 股</td>
                      <td className="text-right">{fmtNum(x.price, 4)}</td>
                      <td className="text-right text-slate-500">费 {fmtNum(x.fees, 2)}</td>
                      <td className="text-slate-500 font-sans px-2">{x.note ?? ''}</td>
                      <td className="text-right">
                        {confirm === `txn-${x.id}` ? (
                          <button className={btnDanger} data-testid={`hv-txn-delete-confirm-${x.id}`} onClick={() => del('txn', x.id)}>
                            确认删除
                          </button>
                        ) : (
                          <button className={btnDanger} data-testid={`hv-txn-delete-${x.id}`} onClick={() => setConfirm(`txn-${x.id}`)}>
                            删除
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
          {msg && <div className="text-[11px] text-slate-300" data-testid="hv-positions-msg">{msg}</div>}
        </div>
      )}
    </Panel>
  );
};

const Stat: React.FC<{ k: string; v: string; cls?: string; testid?: string }> = ({ k, v, cls, testid }) => (
  <div className="p-2 rounded bg-slate-950/70 border border-slate-800">
    <div className="text-[10px] text-slate-400">{k}</div>
    <div className={`font-mono font-bold mt-0.5 ${cls ?? 'text-white'}`} data-testid={testid}>
      {v}
    </div>
  </div>
);
