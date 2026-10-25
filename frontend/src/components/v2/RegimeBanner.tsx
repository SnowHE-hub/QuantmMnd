import React from 'react';
import { Gauge } from 'lucide-react';
import type { MarketState } from '../../api/types';
import { DataProvenance } from './DataProvenance';
import { ScoreBar } from './ScoreBar';
import { BREADTH_RULE, DASH, breadthTone, fmtInt, fmtNum, fmtPct, isNum, toneCls } from './format';
import type { ApiState } from './useApi';

// 市场态势横幅：只展示 /api/market/{d}（m_market JSON）里的真实字段——指数相对 MA20 / MA60、HAR 波动、广度、风格、两融。
// 不做态势分类（那是 Alpha 的 A4），缺字段一律显示 “—”。每个数字的悬停提示写着它在 JSON 里的字段名。
interface RegimeBannerProps {
  api: ApiState<MarketState>;
}

const Cell: React.FC<{ label: string; field: string; value: string; cls?: string; testid?: string }> = ({ label, field, value, cls, testid }) => (
  <div className="flex items-center justify-between gap-2 text-[11px]" title={field}>
    <span className="text-slate-400">{label}</span>
    <span className={`font-mono font-semibold ${cls ?? 'text-slate-100'}`} data-testid={testid}>
      {value}
    </span>
  </div>
);

export const RegimeBanner: React.FC<RegimeBannerProps> = ({ api }) => {
  const m = api.data;
  const trend = (m?.trend ?? {}) as Record<string, Record<string, number | string | undefined>>;
  const idx = Object.entries(trend);
  const vol = m?.volatility_hs300;
  const br = m?.breadth;
  const st = m?.style;
  const mg = m?.margin;
  const nb = m?.northbound;
  const above20 = idx.filter(([, t]) => isNum(t?.vs_ma20) && (t.vs_ma20 as number) > 0).length;
  const above60 = idx.filter(([, t]) => isNum(t?.vs_ma60) && (t.vs_ma60 as number) > 0).length;
  const known20 = idx.filter(([, t]) => isNum(t?.vs_ma20)).length;
  const known60 = idx.filter(([, t]) => isNum(t?.vs_ma60)).length;
  const pct100 = (v: unknown) => (isNum(v) ? v * 100 : null);

  return (
    <section className="bg-[#0c1220]/90 border border-slate-800 rounded-xl p-4 shadow-lg" data-testid="regime-banner">
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-800">
        <div className="flex items-center gap-2">
          <Gauge className="w-4 h-4 text-cyan-400" />
          <h3 className="text-sm font-bold text-white">市场态势横幅</h3>
          <span className="text-[10px] text-slate-500">指数相对均线 · HAR 波动 · 广度 · 风格 · 两融（只展示事实，不做态势分类）</span>
        </div>
        {idx.length > 0 && (
          <span className="text-[11px] text-slate-300" data-testid="regime-ma-count">
            站上 MA20 的指数 {known20 ? `${above20}/${known20}` : DASH}，站上 MA60 的 {known60 ? `${above60}/${known60}` : DASH}
          </span>
        )}
      </div>

      {api.status === 'loading' && <div className="py-4 text-xs text-slate-400">读取市场状态…</div>}
      {(api.status === 'missing' || api.status === 'error') && (
        <div className="py-4 text-xs text-amber-300">这一天没有可用的市场状态：{api.error}</div>
      )}

      {m && (
        <div className="space-y-3 pt-3">
          {/* 指数趋势 */}
          <div className="overflow-x-auto">
            <table className="w-full text-[11px] font-mono" data-testid="regime-index-table">
              <thead className="text-slate-500 font-sans">
                <tr>
                  <th className="text-left font-normal py-1">指数</th>
                  <th className="text-right font-normal">收盘</th>
                  <th className="text-right font-normal">相对 MA20</th>
                  <th className="text-right font-normal">相对 MA60</th>
                  <th className="text-right font-normal">5 日</th>
                  <th className="text-right font-normal">20 日</th>
                  <th className="text-right font-normal">60 日</th>
                  <th className="text-right font-normal">行情日</th>
                </tr>
              </thead>
              <tbody>
                {idx.length === 0 && (
                  <tr>
                    <td colSpan={8} className="py-2 text-slate-500 font-sans">
                      接口没有返回指数趋势（trend 为空）。
                    </td>
                  </tr>
                )}
                {idx.map(([name, t]) => (
                  <tr key={name} className="border-t border-slate-800/70" data-testid={`regime-row-${name}`}>
                    <td className="py-1 font-sans text-slate-200">{name}</td>
                    <td className="text-right text-slate-100" title={`trend.${name}.close`} data-testid={`regime-close-${name}`}>
                      {fmtNum(t?.close, 2)}
                    </td>
                    <td className={`text-right ${toneCls(t?.vs_ma20)}`} title={`trend.${name}.vs_ma20`} data-testid={`regime-ma20-${name}`}>
                      {fmtPct(t?.vs_ma20)}
                    </td>
                    <td className={`text-right ${toneCls(t?.vs_ma60)}`} title={`trend.${name}.vs_ma60`} data-testid={`regime-ma60-${name}`}>
                      {fmtPct(t?.vs_ma60)}
                    </td>
                    <td className={`text-right ${toneCls(t?.ret_5d)}`} title={`trend.${name}.ret_5d`}>
                      {fmtPct(t?.ret_5d)}
                    </td>
                    <td className={`text-right ${toneCls(t?.ret_20d)}`} title={`trend.${name}.ret_20d`}>
                      {fmtPct(t?.ret_20d)}
                    </td>
                    <td className={`text-right ${toneCls(t?.ret_60d)}`} title={`trend.${name}.ret_60d`}>
                      {fmtPct(t?.ret_60d)}
                    </td>
                    <td className="text-right text-slate-500">{(t?.last_date as string) || DASH}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-5 gap-3">
            <div className="p-2.5 rounded-lg bg-slate-900/60 border border-slate-800 space-y-1">
              <div className="text-[11px] font-semibold text-slate-200">沪深300 波动（HAR）</div>
              <Cell label="HAR 次日预测（年化）" field="volatility_hs300.next_day_vol_ann" value={fmtPct(vol?.next_day_vol_ann, 2, false)} testid="regime-har" />
              <Cell label="20 日已实现（年化）" field="volatility_hs300.realized_vol_20d_ann" value={fmtPct(vol?.realized_vol_20d_ann, 2, false)} testid="regime-rv20" />
              <ScoreBar compact label="20 日已实现波动 · 近三年分位" value={pct100(vol?.realized_vol_20d_pct3y)} hint="volatility_hs300.realized_vol_20d_pct3y × 100" testid="regime-rv20-pct3y" />
              <Cell label="HAR 拟合样本（天）" field="volatility_hs300.n_fit" value={fmtInt(vol?.n_fit)} />
            </div>

            <div className="p-2.5 rounded-lg bg-slate-900/60 border border-slate-800 space-y-1">
              <div className="text-[11px] font-semibold text-slate-200">
                全市场广度 <span className="text-slate-500 font-normal">（{fmtInt(br?.n)} 只）</span>
              </div>
              <Cell label="当日上涨占比" field={`breadth.up_share；${BREADTH_RULE}`} value={fmtPct(br?.up_share, 2, false)} cls={breadthTone(br?.up_share)} testid="regime-up-share" />
              <div className="text-[9px] text-slate-500 text-right" data-testid="regime-breadth-rule">（{BREADTH_RULE}）</div>
              <Cell label="站上 MA20 占比" field="breadth.above_ma20_share" value={fmtPct(br?.above_ma20_share, 2, false)} testid="regime-above-ma20" />
              <Cell label="站上 MA60 占比" field="breadth.above_ma60_share" value={fmtPct(br?.above_ma60_share, 2, false)} testid="regime-above-ma60" />
              <Cell label="20 日新高 / 新低（只）" field="breadth.new_high_20d / breadth.new_low_20d" value={`${fmtInt(br?.new_high_20d)} / ${fmtInt(br?.new_low_20d)}`} testid="regime-hi-lo" />
            </div>

            <div className="p-2.5 rounded-lg bg-slate-900/60 border border-slate-800 space-y-1">
              <div className="text-[11px] font-semibold text-slate-200">风格：中证2000 相对沪深300</div>
              <Cell label="20 日相对强弱" field="style.csi2000_vs_hs300_rs20" value={fmtPct(st?.csi2000_vs_hs300_rs20)} cls={toneCls(st?.csi2000_vs_hs300_rs20)} testid="regime-rs20" />
              <Cell label="60 日相对强弱" field="style.csi2000_vs_hs300_rs60" value={fmtPct(st?.csi2000_vs_hs300_rs60)} cls={toneCls(st?.csi2000_vs_hs300_rs60)} testid="regime-rs60" />
              <ScoreBar compact label="60 日相对强弱 · 近三年分位" value={pct100(st?.rs60_pct3y)} hint="style.rs60_pct3y × 100" testid="regime-rs60-pct3y" />
              <Cell label="成交额 20 日比" field="style.amount_ratio_20d" value={fmtNum(st?.amount_ratio_20d, 3)} testid="regime-amount-ratio" />
              <ScoreBar compact label="成交额比 · 近三年分位" value={pct100(st?.amount_ratio_pct3y)} hint="style.amount_ratio_pct3y × 100" />
            </div>

            <div className="p-2.5 rounded-lg bg-slate-900/60 border border-slate-800 space-y-1">
              <div className="text-[11px] font-semibold text-slate-200">
                两融余额 <span className="text-slate-500 font-normal">（截至 {mg?.last_date || DASH}）</span>
              </div>
              <Cell label="余额（万亿元）" field="margin.balance_yuan / 1e12" value={isNum(mg?.balance_yuan) ? fmtNum(mg!.balance_yuan! / 1e12, 3) : DASH} testid="regime-margin" />
              <Cell label="5 日变化" field="margin.chg_5d" value={fmtPct(mg?.chg_5d)} cls={toneCls(mg?.chg_5d)} testid="regime-margin-5d" />
              <Cell label="20 日变化" field="margin.chg_20d" value={fmtPct(mg?.chg_20d)} cls={toneCls(mg?.chg_20d)} />
              <ScoreBar compact label="余额 · 近三年分位" value={pct100(mg?.pct3y)} hint="margin.pct3y × 100" />
            </div>

            <div className="p-2.5 rounded-lg bg-slate-900/60 border border-slate-800 space-y-1">
              <div className="text-[11px] font-semibold text-slate-200">
                北向资金 <span className="text-slate-500 font-normal">（截至 {nb?.last_date || DASH}）</span>
              </div>
              <div className="text-[11px] font-mono text-slate-300" title="northbound.status">
                {nb?.status || DASH}
              </div>
              <div className="text-[10px] text-slate-500" title="northbound.note">
                {nb?.note || '接口没有说明'}
              </div>
            </div>
          </div>
        </div>
      )}

      <DataProvenance
        sources={[{ endpoint: api.endpoint, asOf: m?.as_of, status: api.status, error: api.error }]}
        note="A 股配色：红涨绿跌。“站上 MA20 的指数”按 trend.*.vs_ma20 > 0 计数；分位条是接口给的近三年分位 × 100。"
      />
    </section>
  );
};
