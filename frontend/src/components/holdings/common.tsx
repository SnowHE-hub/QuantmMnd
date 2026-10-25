import React from 'react';
import type { FieldError } from '../../api/holdings';

// 持仓页共用的小部件：字段名中文、校验错误一次全部显示、输入框样式。
export const FIELD_CN: Record<string, string> = {
  ticker: '代码',
  buy_date: '买入日期',
  trade_date: '成交日期',
  shares: '股数',
  price: '价格',
  fees: '费用',
  origin: '来源',
  rationale: '买入逻辑',
  tags: '标签',
  note: '备注',
  name: '账户名',
  style_preference: '风格偏好',
  capital: '本金',
  boards: '已开通板块',
  transactions: '流水一致性',
  header: '表头',
  csv: 'CSV',
  kind: '类型',
  body: '请求体',
  confirm: '确认',
  date: '日期',
  id: '记录',
};

export const fieldCn = (f?: string) => (f ? FIELD_CN[f] ?? f : '');

/** 后端一次返回的全部校验错误（422），逐条列出；另列成功后的提示（warnings）。 */
export const FormMessages: React.FC<{ errors?: FieldError[]; error?: string | null; warnings?: string[]; ok?: string | null; testid: string }> = ({
  errors,
  error,
  warnings,
  ok,
  testid,
}) => {
  const errs = errors ?? [];
  if (!errs.length && !error && !(warnings ?? []).length && !ok) return null;
  return (
    <div className="space-y-1 text-[11px]" data-testid={testid}>
      {errs.length > 0 && (
        <div className="p-2 rounded border border-rose-800/70 bg-rose-950/30 text-rose-200">
          <div className="font-semibold">后端校验没有通过，共 {errs.length} 处（一次全部列出，什么都没写入）：</div>
          <ul className="list-disc pl-5 mt-1 space-y-0.5">
            {errs.map((e, i) => (
              <li key={i} data-testid={`${testid}-error`} data-field={e.field ?? ''} data-line={e.line ?? ''}>
                {e.line !== undefined && <span className="font-mono text-rose-300">第 {e.line} 行 · </span>}
                <span className="font-semibold">{fieldCn(e.field)}</span>
                {e.field ? '：' : ''}
                {e.msg}
              </li>
            ))}
          </ul>
        </div>
      )}
      {!errs.length && error && (
        <div className="p-2 rounded border border-rose-800/70 bg-rose-950/30 text-rose-200" data-testid={`${testid}-error`}>
          {error}
        </div>
      )}
      {ok && (
        <div className="p-2 rounded border border-emerald-800/60 bg-emerald-950/20 text-emerald-200" data-testid={`${testid}-ok`}>
          {ok}
        </div>
      )}
      {(warnings ?? []).length > 0 && (
        <ul className="p-2 rounded border border-amber-800/60 bg-amber-950/20 text-amber-200 list-disc pl-6 space-y-0.5">
          {(warnings ?? []).map((w, i) => (
            <li key={i} data-testid={`${testid}-warning`}>
              {w}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};

export const inputCls = 'w-full px-2 py-1 rounded bg-slate-950 border border-slate-700 text-slate-100 text-xs font-mono focus:outline-none focus:border-blue-500';
export const btnCls = 'px-3 py-1.5 rounded text-xs border transition disabled:opacity-40 disabled:cursor-not-allowed';
export const btnPrimary = `${btnCls} bg-blue-600 hover:bg-blue-500 border-blue-500 text-white`;
export const btnGhost = `${btnCls} bg-slate-900 hover:bg-slate-800 border-slate-700 text-slate-200`;
export const btnDanger = `${btnCls} bg-rose-900/60 hover:bg-rose-800 border-rose-700 text-rose-100`;

export const Field: React.FC<{ label: string; hint?: string; children: React.ReactNode }> = ({ label, hint, children }) => (
  <label className="block text-[11px] text-slate-400 space-y-0.5">
    <span>
      {label}
      {hint && <span className="text-slate-600 ml-1">{hint}</span>}
    </span>
    {children}
  </label>
);

/** 文本框里的数字：空串 → undefined（让后端按“没填”处理并提示），否则原样交给后端校验（不在前端改数）。 */
export const numOrUndef = (s: string): number | string | undefined => {
  const t = s.trim();
  if (t === '') return undefined;
  const n = Number(t);
  return Number.isFinite(n) ? n : t;
};
