import React from 'react';
import { DataProvenance, ProvenanceSource } from './DataProvenance';
import { notFoundDetail } from './format';

// V2 面板外框：标题、副标题、右上角操作区、内容、出处脚注。
export const Panel: React.FC<{
  title: React.ReactNode;
  subtitle?: React.ReactNode;
  icon?: React.ReactNode;
  actions?: React.ReactNode;
  sources: ProvenanceSource[];
  note?: React.ReactNode;
  testid?: string;
  children: React.ReactNode;
}> = ({ title, subtitle, icon, actions, sources, note, testid, children }) => (
  <section className="bg-[#0c1220]/90 border border-slate-800 rounded-xl p-4 shadow-lg flex flex-col" data-testid={testid}>
    <div className="flex flex-wrap items-start justify-between gap-2 pb-2 mb-3 border-b border-slate-800">
      <div className="flex items-start gap-2 min-w-0">
        {icon && <span className="mt-0.5 shrink-0">{icon}</span>}
        <div className="min-w-0">
          <h3 className="text-sm font-bold text-white">{title}</h3>
          {subtitle && <div className="text-[11px] text-slate-400 mt-0.5">{subtitle}</div>}
        </div>
      </div>
      <div className="flex items-center gap-2">
        {sources.some((s) => s.refreshing) && (
          <span className="px-1.5 py-0.5 rounded border border-amber-800 bg-amber-950/60 text-amber-300 text-[10px]" data-testid="panel-refreshing">
            更新中
          </span>
        )}
        {actions}
      </div>
    </div>
    <div className="flex-1 min-w-0">{children}</div>
    <DataProvenance sources={sources} note={note} />
  </section>
);

/** 读取中 / 缺数据 / 出错时的统一提示（不显示任何数字）。 */
export const PanelState: React.FC<{ status: string; error?: string | null; what: string }> = ({ status, error, what }) => {
  if (status === 'loading') return <div className="text-xs text-slate-400 py-3">读取{what}…</div>;
  if (status === 'missing') {
    const d = notFoundDetail(error);
    return <div className="text-xs text-amber-300 py-3">这一天没有{what}（接口返回 404{d ? `：${d}` : ''}）。</div>;
  }
  if (status === 'error') return <div className="text-xs text-rose-300 py-3">读取{what}失败：{error}</div>;
  return null;
};
