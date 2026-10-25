import React from 'react';
import { Gauge, TrendingUp, TrendingDown, Activity, DollarSign, Compass, BarChart2 } from 'lucide-react';
import { MarketState } from '../../api/types';
import { BREADTH_RULE, breadthTone, isNum, toneCls } from '../v2/format';

interface MarketBarometerProps {
  market: MarketState | null;
}

export const MarketBarometer: React.FC<MarketBarometerProps> = ({ market }) => {
  if (!market) {
    return (
      <div className="bg-[#0c1220]/80 border border-slate-800 rounded-xl p-6 text-center text-slate-500 text-xs">
        暂无市场状态数据
      </div>
    );
  }

  const { trend, style, volatility_hs300, breadth, margin, northbound } = market;

  const hs300 = (trend && (trend['沪深300'] || trend['hs300'])) || null;
  const cs500 = (trend && (trend['中证500'] || trend['cs500'])) || null;

  // 缺字段一律显示 “—”（原来的兜底值 '4,105'、'96'、'(极高)'、'(分化)' 是 10-23 的数，任何日期都会显示，已去掉）。
  // 只认有限数字：null / NaN 也显示 “—”，不会被乘成 “0.0”。
  const pct = (v: unknown, digits: number) => (isNum(v) ? (v * 100).toFixed(digits) : '—');
  const upShare = pct(breadth?.up_share, 1);
  const aboveMa20 = pct(breadth?.above_ma20_share, 1);

  const rv20 = pct(volatility_hs300?.realized_vol_20d_ann, 1);
  const nextDayVol = pct(volatility_hs300?.next_day_vol_ann, 1);

  const marginChg5d = pct(margin?.chg_5d, 2);
  const marginBalanceTrillion = isNum(margin?.balance_yuan) ? (margin!.balance_yuan! / 1e12).toFixed(2) : '—';

  const rs60 = pct(style?.csi2000_vs_hs300_rs60, 1);

  // A 股配色：上涨家数过半为红、过半下跌为绿（按 up_share − 0.5 的正负）；两融 5 日变动按正负着色；缺数据中性
  const upTone = breadthTone(breadth?.up_share);
  const marginTone = toneCls(margin?.chg_5d);

  return (
    <div className="bg-[#0c1220]/90 border border-slate-800 rounded-xl p-5 shadow-lg space-y-4">
      {/* Title */}
      <div className="flex items-center justify-between pb-3 border-b border-slate-800">
        <div className="flex items-center gap-2">
          <Gauge className="w-4 h-4 text-cyan-400" />
          <h3 className="text-sm font-bold text-white">大盘环境与宏观晴雨表 (Market Regime)</h3>
        </div>
        <span className="text-xs font-mono text-slate-400">
          时点: {market.as_of}
        </span>
      </div>

      {/* 6 Key Grid Cards */}
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3 text-xs">
        {/* Trend (HS300) */}
        <div className="p-3 rounded-lg bg-slate-900/60 border border-slate-800">
          <div className="text-[11px] text-slate-400 font-medium mb-1 flex items-center gap-1">
            <TrendingDown className="w-3.5 h-3.5 text-rose-400" />
            <span>沪深300 趋势</span>
          </div>
          <div className="text-sm font-bold text-white font-mono">
            {typeof hs300?.close === 'number' ? hs300.close.toFixed(0) : '—'}
          </div>
          <div className="text-[10px] text-slate-400 font-mono mt-0.5">
            较MA20:{' '}
            <span className={`font-bold ${toneCls(hs300?.vs_ma20)}`} data-testid="mb-hs300-ma20">
              {typeof hs300?.vs_ma20 === 'number' ? `${(hs300.vs_ma20 * 100).toFixed(1)}%` : '—'}
            </span>
          </div>
        </div>

        {/* Style (CSI2000 vs HS300) */}
        <div className="p-3 rounded-lg bg-slate-900/60 border border-slate-800">
          <div className="text-[11px] text-slate-400 font-medium mb-1 flex items-center gap-1">
            <Compass className="w-3.5 h-3.5 text-purple-400" />
            <span>小盘相对强弱 (60日)</span>
          </div>
          <div className="text-sm font-bold font-mono text-purple-300 tabular-nums">
            {rs60 === '—' ? rs60 : `${rs60}%`}
          </div>
          <div className="text-[10px] text-slate-400 font-mono mt-0.5">
            三年分位: {typeof style?.rs60_pct3y === 'number' ? `${(style.rs60_pct3y * 100).toFixed(0)}%` : '—'}
          </div>
        </div>

        {/* Volatility */}
        <div className="p-3 rounded-lg bg-slate-900/60 border border-slate-800">
          <div className="text-[11px] text-slate-400 font-medium mb-1 flex items-center gap-1">
            <Activity className="w-3.5 h-3.5 text-rose-400" />
            <span>20日已实现年化波动</span>
          </div>
          <div className="text-sm font-bold font-mono text-rose-300 tabular-nums">
            {rv20 === '—' ? rv20 : `${rv20}%`}
          </div>
          <div className="text-[10px] text-slate-400 font-mono mt-0.5">
            HAR次日预测: <span className="text-amber-400 font-bold">{nextDayVol === '—' ? nextDayVol : `${nextDayVol}%`}</span>
          </div>
        </div>

        {/* Breadth */}
        <div className="p-3 rounded-lg bg-slate-900/60 border border-slate-800">
          <div className="text-[11px] text-slate-400 font-medium mb-1 flex items-center gap-1">
            <BarChart2 className="w-3.5 h-3.5 text-emerald-400" />
            <span>市场多空广度</span>
          </div>
          <div className="text-sm font-bold font-mono tabular-nums" title={`breadth.up_share；${BREADTH_RULE}`}>
            今日上涨: <span className={upTone} data-testid="mb-up-share">{upShare === '—' ? upShare : `${upShare}%`}</span>
          </div>
          <div className="text-[9px] text-slate-500" data-testid="mb-breadth-rule">（{BREADTH_RULE}）</div>
          <div className="text-[10px] text-slate-400 font-mono mt-0.5">
            站上MA20: <span className="text-amber-400 font-bold">{aboveMa20 === '—' ? aboveMa20 : `${aboveMa20}%`}</span>
          </div>
        </div>

        {/* Margin */}
        <div className="p-3 rounded-lg bg-slate-900/60 border border-slate-800">
          <div className="text-[11px] text-slate-400 font-medium mb-1 flex items-center gap-1">
            <DollarSign className="w-3.5 h-3.5 text-amber-400" />
            <span>两融余额变动</span>
          </div>
          <div className="text-sm font-bold font-mono text-amber-300 tabular-nums">
            {marginBalanceTrillion === '—' ? marginBalanceTrillion : `¥${marginBalanceTrillion} 万亿`}
          </div>
          <div className="text-[10px] text-slate-400 font-mono mt-0.5">
            5日变动: <span className={`${marginTone} font-bold`} data-testid="mb-margin-5d">{marginChg5d === '—' ? marginChg5d : `${marginChg5d}%`}</span>
          </div>
        </div>

        {/* Northbound */}
        <div className="p-3 rounded-lg bg-slate-900/60 border border-slate-800">
          <div className="text-[11px] text-slate-400 font-medium mb-1 flex items-center gap-1">
            <TrendingUp className="w-3.5 h-3.5 text-cyan-400" />
            <span>北向披露状态</span>
          </div>
          <div className="text-sm font-bold text-slate-300 truncate" title={northbound?.status}>
            {northbound?.status || '—'}
          </div>
          <div className="text-[10px] text-slate-500 mt-0.5 truncate" title={northbound?.note}>
            {northbound?.note || '—'}
          </div>
        </div>
      </div>
    </div>
  );
};
