import React from 'react';
import { Link2 } from 'lucide-react';
import type { ApiStatus } from './useApi';

export interface ProvenanceSource {
  endpoint: string | null; // 例如 /api/market/2026-10-23
  asOf?: string | null; // 接口返回的 as_of；接口不返回时说明取自哪里（asOfNote）
  asOfNote?: string; // 例如 “接口未返回 as_of，按请求日期”
  status?: ApiStatus;
  error?: string | null;
  refreshing?: boolean; // 正在重新读取，显示的是上一次读取的数据
}

const STATUS_CN: Record<ApiStatus, string> = {
  idle: '未请求',
  loading: '读取中',
  ok: '已读取',
  missing: '这一天没有这项产物（404）',
  error: '读取失败',
};

// 面板脚注：每个面板都写清楚数字来自哪个接口、as_of 是哪一天。
export const DataProvenance: React.FC<{ sources: ProvenanceSource[]; note?: React.ReactNode }> = ({ sources, note }) => (
  <div className="mt-3 pt-2 border-t border-slate-800/80 text-[10px] text-slate-500 space-y-0.5" data-testid="provenance">
    {sources.map((s, i) => (
      <div key={`${s.endpoint}-${i}`} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono" data-endpoint={s.endpoint ?? ''} data-asof={s.asOf ?? ''}>
        <Link2 className="w-3 h-3 text-slate-600 shrink-0" />
        <span>
          数据来源 <span className="text-slate-400">GET {s.endpoint ?? '（未请求）'}</span>
        </span>
        <span>
          as_of <span className="text-slate-400">{s.asOf || '—'}</span>
          {s.asOfNote && <span className="font-sans">（{s.asOfNote}）</span>}
        </span>
        {s.refreshing && (
          <span className="font-sans text-amber-400" data-testid="provenance-refreshing">
            更新中（下面显示的是上一次读取的数据）
          </span>
        )}
        {!s.refreshing && s.status && s.status !== 'ok' && (
          <span className={`font-sans ${s.status === 'error' ? 'text-rose-400' : s.status === 'missing' ? 'text-amber-400' : ''}`}>
            {STATUS_CN[s.status]}
            {s.error ? `：${s.error}` : ''}
          </span>
        )}
      </div>
    ))}
    {note && <div className="font-sans text-slate-500">{note}</div>}
  </div>
);
