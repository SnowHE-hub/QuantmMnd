import React from 'react';
import { DASH, isNum } from './format';

interface ScoreBarProps {
  value: number | null | undefined; // 0–100（分数或百分位），由接口给出
  label?: React.ReactNode;
  digits?: number;
  hint?: string; // 悬停说明：口径、出处
  testid?: string;
  compact?: boolean;
}

// 0–100 的分数条（之后的四维评分、截面百分位都用它）。
// 只画位置，不用颜色暗示好坏；缺数据显示 “—” 和空条；超出 0–100 的值照实显示数字并标出“超出范围”，条形截断到 0–100，不悄悄改数。
export const ScoreBar: React.FC<ScoreBarProps> = ({ value, label, digits = 1, hint, testid, compact }) => {
  const ok = isNum(value);
  const out = ok && (value < 0 || value > 100);
  const w = ok ? Math.max(0, Math.min(100, value)) : 0;
  return (
    <div className={compact ? 'space-y-0.5' : 'space-y-1'} title={hint}>
      <div className="flex items-center justify-between gap-2 text-[10px]">
        {label ? <span className="text-slate-400">{label}</span> : <span />}
        <span className="font-mono text-slate-200" data-testid={testid} data-value={ok ? String(value) : ''}>
          {ok ? value.toFixed(digits) : DASH}
          {out && <span className="text-amber-400 font-sans ml-1">超出 0–100</span>}
        </span>
      </div>
      <div
        className={`${compact ? 'h-1' : 'h-1.5'} rounded bg-slate-800 overflow-hidden`}
        role="meter"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={ok ? value : undefined}
      >
        <div className={`h-full ${ok ? 'bg-sky-500' : 'bg-transparent'}`} style={{ width: `${w}%` }} />
      </div>
    </div>
  );
};
