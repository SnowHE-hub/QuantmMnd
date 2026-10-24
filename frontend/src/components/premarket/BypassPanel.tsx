import React from 'react';
import { Siren } from 'lucide-react';
import type { BypassEvent } from '../../api/types';
import { Panel, PanelState } from '../v2/Panel';
import { fmtInt } from '../v2/format';
import type { ApiState } from '../v2/useApi';

const list = (v: string | string[] | undefined): string[] => (Array.isArray(v) ? v : v ? [v] : []);

// 今天的重大事件（全市场事件监测，importance = major），只挑出涉及正式持仓或明日委托的股票；其余的折叠在下面。
export const BypassPanel: React.FC<{
  bypass: ApiState<BypassEvent[]>;
  date: string;
  subjects: Set<string>; // 正式持仓 ∪ 明日委托的股票（来自 /api/formal）
  formalAvailable: boolean;
  names: Record<string, string>;
  onSelectTicker: (t: string) => void;
}> = ({ bypass, date, subjects, formalAvailable, names, onSelectTicker }) => {
  const all = (bypass.data ?? []).filter((e) => e.importance === 'major');
  const relevant = all.filter((e) => subjects.has(e.ticker));
  const others = all.filter((e) => !subjects.has(e.ticker));
  return (
    <Panel
      testid="pm-bypass"
      icon={<Siren className="w-4 h-4 text-rose-400" />}
      title="今日重大事件：涉及持仓或委托的股票"
      subtitle="全市场事件监测（公告分类 + 事件规则）判为重大的股票；这里只展开正式持仓和明日委托里的。"
      sources={[{ endpoint: bypass.endpoint, asOf: date, asOfNote: '接口不返回 as_of，按请求日期', status: bypass.status, error: bypass.error }]}
    >
      <PanelState status={bypass.status} error={bypass.error} what="事件监测结果" />
      {bypass.status === 'ok' && (
        <div className="space-y-2 text-xs">
          <div className="text-[11px] text-slate-400">
            全市场重大事件 <span className="font-mono text-slate-200" data-testid="pm-bypass-total">{fmtInt(all.length)}</span> 只股票，其中涉及持仓或委托的{' '}
            <span className="font-mono text-rose-300" data-testid="pm-bypass-relevant-count">
              {formalAvailable ? fmtInt(relevant.length) : '—'}
            </span>{' '}
            只{formalAvailable ? '' : '（这一天没有正式日报，无法判断哪些涉及持仓或委托）'}。
          </div>
          {formalAvailable && relevant.length === 0 && <div className="text-slate-500">持仓和委托里没有今天的重大事件。</div>}
          {relevant.map((e) => (
            <div key={e.ticker} className="p-2 rounded bg-rose-950/20 border border-rose-900/50" data-testid="pm-bypass-row" data-ticker={e.ticker}>
              <div className="flex flex-wrap items-center gap-2">
                <button className="font-mono text-cyan-300 hover:underline" onClick={() => onSelectTicker(e.ticker)}>
                  {e.ticker}
                </button>
                <span className="text-slate-300">{names[e.ticker] ?? ''}</span>
                <span className="text-[10px] text-slate-500 font-mono">
                  规则 {list(e.rules).join(' ') || '—'}
                  {e.rule_version ? ` · ${String(e.rule_version)}` : ''} · 事件 {fmtInt(e.n_events)} 条
                </span>
              </div>
              <ul className="mt-1 list-disc pl-5 text-[11px] text-slate-300">
                {list(e.summaries).map((s, i) => (
                  <li key={i}>{s}</li>
                ))}
              </ul>
              <div className="mt-1 flex flex-wrap gap-1">
                {list(e.evidence_ids).map((x) => (
                  <span key={x} className="px-1 rounded bg-slate-800 text-[10px] font-mono text-slate-400">
                    {x}
                  </span>
                ))}
              </div>
            </div>
          ))}
          {others.length > 0 && (
            <details className="rounded bg-slate-900/50 border border-slate-800 p-2">
              <summary className="cursor-pointer text-[11px] text-slate-400">其余 {fmtInt(others.length)} 只股票的重大事件（不涉及持仓或委托）</summary>
              <ul className="mt-2 space-y-0.5 max-h-56 overflow-y-auto text-[11px]">
                {others.map((e) => (
                  <li key={e.ticker} className="text-slate-400 truncate">
                    <span className="font-mono text-slate-300">{e.ticker}</span> {list(e.summaries)[0] ?? ''}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </Panel>
  );
};
