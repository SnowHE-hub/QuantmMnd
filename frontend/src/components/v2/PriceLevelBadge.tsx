import React from 'react';
import { DASH, fmtNum, fmtPct, isNum } from './format';

export type PriceLevelKind = 'entry' | 'stop' | 'target' | 'ref';

const KIND: Record<PriceLevelKind, { label: string; cls: string }> = {
  entry: { label: '入场', cls: 'bg-sky-950/70 text-sky-300 border-sky-800/70' },
  stop: { label: '止损', cls: 'bg-emerald-950/70 text-emerald-300 border-emerald-800/70' }, // 亏损方向：绿
  target: { label: '目标', cls: 'bg-rose-950/70 text-rose-300 border-rose-800/70' }, // 盈利方向：红
  ref: { label: '参考价', cls: 'bg-slate-900 text-slate-300 border-slate-700' },
};

interface PriceLevelBadgeProps {
  kind: PriceLevelKind;
  price: number | null | undefined; // 由后端给出的价位（入场 / 止损 / 目标），或参考收盘价
  refPrice?: number | null; // 可选：相对这个价格的距离（例如止损距参考价 −8%）
  label?: string; // 覆盖默认标签
  source?: string; // 悬停说明：这个价位怎么来的（例如 “ATR×2 移动止损”“T 日收盘价”）
  testid?: string;
}

// 价位徽标：入场 / 止损 / 目标 / 参考价。前端不计算任何价位，缺数据显示 “—”。
export const PriceLevelBadge: React.FC<PriceLevelBadgeProps> = ({ kind, price, refPrice, label, source, testid }) => {
  const k = KIND[kind];
  const ok = isNum(price);
  const dist = ok && isNum(refPrice) && refPrice > 0 && kind !== 'ref' ? price / refPrice - 1 : null;
  return (
    <span
      className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[10px] font-mono whitespace-nowrap ${k.cls}`}
      title={source}
      data-kind={kind}
    >
      <span className="font-sans">{label ?? k.label}</span>
      <span className="font-bold" data-testid={testid} data-value={ok ? String(price) : ''}>
        {ok ? fmtNum(price, 2) : DASH}
      </span>
      {dist !== null && <span className="opacity-80">（{fmtPct(dist, 1)}）</span>}
    </span>
  );
};
