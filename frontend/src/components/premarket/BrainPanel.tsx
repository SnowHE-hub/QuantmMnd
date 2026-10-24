import React from 'react';
import { BrainCircuit } from 'lucide-react';
import type { BrainResponse } from '../../api/types';
import { Panel, PanelState } from '../v2/Panel';
import { DASH, fmtInt, fmtNum, isNum } from '../v2/format';
import type { ApiState } from '../v2/useApi';
import { BRAIN_ACTION_CN } from './TierOrdersPanel';

// Agent 大脑：结论、市况看法、风险标记（已经过代码核对）、研究请求、要问用户的问题、运行状态。全部原样来自 /api/brain/{d}。
export const BrainPanel: React.FC<{ brain: ApiState<BrainResponse>; names: Record<string, string>; onSelectTicker: (t: string) => void; skipped?: string }> = ({
  brain,
  names,
  onSelectTicker,
  skipped,
}) => {
  const memo = brain.data?.memo;
  const run = (brain.data?.run ?? {}) as Record<string, unknown>;
  const flags = memo?.flags ?? [];
  const reqs = memo?.research_requests ?? [];
  const qs = memo?.questions_for_user ?? [];
  const dropped = Array.isArray(run.dropped_flags) ? run.dropped_flags.length : Array.isArray(run.flags_dropped) ? (run.flags_dropped as unknown[]).length : null;
  return (
    <Panel
      testid="pm-brain"
      icon={<BrainCircuit className="w-4 h-4 text-purple-400" />}
      title="Agent 大脑：风险标记与研究请求"
      subtitle="大脑读当天的全部产物，给正式持仓和委托打风险标记（只提示，不改委托），并安排下一步研究。"
      sources={[{ endpoint: brain.endpoint, asOf: memo?.as_of, status: brain.status, error: brain.error }]}
    >
      {skipped && <div className="text-xs text-amber-300 py-3">{skipped}</div>}
      <PanelState status={brain.status} error={brain.error} what="大脑意见" />
      {memo && (
        <div className="space-y-3 text-xs">
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-400 font-mono">
            <span>
              运行状态 <span className="text-slate-200">{String(run.status ?? DASH)}</span>
            </span>
            <span>
              工具调用 <span className="text-slate-200">{fmtInt(run.n_tool_calls ?? run.tool_calls)}</span> 次
            </span>
            <span>
              费用 <span className="text-slate-200">{isNum(run.cost_rmb) ? `¥${fmtNum(run.cost_rmb, 4)}` : isNum(run.cost_usd) ? `$${fmtNum(run.cost_usd, 4)}` : DASH}</span>
            </span>
            <span>
              被代码核对剔除的标记 <span className="text-slate-200">{dropped === null ? DASH : fmtInt(dropped)}</span> 条
            </span>
          </div>
          <details className="rounded-lg bg-slate-900/60 border border-slate-800 p-2.5" open>
            <summary className="cursor-pointer text-slate-200 font-semibold">结论与市况看法</summary>
            <p className="mt-2 text-slate-300 leading-relaxed whitespace-pre-wrap">{memo.summary || DASH}</p>
            <p className="mt-2 text-slate-400 leading-relaxed whitespace-pre-wrap">{memo.market_view || DASH}</p>
          </details>

          <div>
            <div className="text-slate-200 font-semibold mb-1">
              风险标记 <span data-testid="pm-brain-flag-count">{fmtInt(flags.length)}</span> 条
            </div>
            {flags.length === 0 ? (
              <div className="text-slate-500">今天没有风险标记。</div>
            ) : (
              <ul className="space-y-1.5">
                {flags.map((f, i) => (
                  <li key={`${f.ticker}-${i}`} className="p-2 rounded bg-slate-950/60 border border-slate-800" data-testid="pm-brain-flag" data-ticker={f.ticker} data-action={f.action}>
                    <div className="flex flex-wrap items-center gap-2">
                      <button className="font-mono text-cyan-300 hover:underline" onClick={() => onSelectTicker(f.ticker)}>
                        {f.ticker}
                      </button>
                      <span className="text-slate-300">{names[f.ticker] ?? ''}</span>
                      <span className={`px-1.5 rounded text-[10px] ${f.action === 'avoid_new_buy' ? 'bg-rose-950 text-rose-300' : 'bg-amber-950 text-amber-300'}`}>
                        {BRAIN_ACTION_CN[f.action] ?? f.action}
                      </span>
                    </div>
                    <p className="mt-1 text-[11px] text-slate-400 leading-relaxed line-clamp-3 hover:line-clamp-none">{f.reason}</p>
                    <div className="mt-1 flex flex-wrap gap-1">
                      {(f.evidence_ids ?? []).map((e) => (
                        <span key={e} className="px-1 rounded bg-slate-800 text-[10px] font-mono text-slate-400">
                          {e}
                        </span>
                      ))}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div>
            <div className="text-slate-200 font-semibold mb-1">
              研究请求 <span data-testid="pm-brain-rr-count">{fmtInt(reqs.length)}</span> 条
            </div>
            {reqs.length === 0 ? (
              <div className="text-slate-500">没有研究请求。</div>
            ) : (
              <ul className="space-y-1">
                {reqs.map((r, i) => (
                  <li key={`${r.ticker}-${i}`} className="text-[11px] text-slate-400" data-testid="pm-brain-rr" data-ticker={r.ticker}>
                    <span className="font-mono text-cyan-300">{r.ticker}</span> <span className="text-slate-300">{names[r.ticker] ?? ''}</span>{' '}
                    <span className="font-mono text-purple-300">[{(r.roles ?? []).join(' ')}]</span> <span className="line-clamp-2 hover:line-clamp-none">{r.reason}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {qs.length > 0 && (
            <div>
              <div className="text-slate-200 font-semibold mb-1">
                要问你的问题 <span data-testid="pm-brain-q-count">{fmtInt(qs.length)}</span> 个
              </div>
              <ol className="list-decimal pl-5 space-y-1 text-[11px] text-slate-400">
                {qs.map((q, i) => (
                  <li key={i}>{q}</li>
                ))}
              </ol>
            </div>
          )}
        </div>
      )}
    </Panel>
  );
};
