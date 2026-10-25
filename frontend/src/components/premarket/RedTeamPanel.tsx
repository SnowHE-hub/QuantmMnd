import React from 'react';
import { ShieldAlert } from 'lucide-react';
import type { RedTeamResponse } from '../../api/analytics';
import { Panel, PanelState } from '../v2/Panel';
import { DASH, fmtInt, fmtPct } from '../v2/format';
import type { ApiState } from '../v2/useApi';

// 红队规则（后端统一判定，source = formal：正式委托与持仓）：每条规则的定义与命中笔数、整体标记比例、事后表现（到期后才有）。
export const RedTeamPanel: React.FC<{ redteam: ApiState<RedTeamResponse>; skipped?: string }> = ({ redteam, skipped }) => {
  const r = redteam.data;
  const rows = r?.rows ?? [];
  const rules = Object.entries(r?.meta?.rules ?? {});
  const g = r?.by_group?.excess_pool;
  return (
    <Panel
      testid="pm-redteam"
      icon={<ShieldAlert className="w-4 h-4 text-amber-400" />}
      title={`红队规则：逐笔委托的风险提示${r?.meta?.rule_version ? `（${r.meta.rule_version}）` : ''}`}
      subtitle="规则命中只作提示与事后评估，不改变委托；要和未标记组比较才有信息量。"
      sources={[{ endpoint: redteam.endpoint, asOf: r?.meta?.as_of, status: redteam.status, error: redteam.error }]}
      note={r?.meta?.definition}
    >
      {skipped && <div className="text-xs text-amber-300 py-3">{skipped}</div>}
      <PanelState status={redteam.status} error={redteam.error} what="红队判定" />
      {r && (
        <div className="space-y-2 text-xs">
          <div className="text-[11px] text-slate-400">
            评估对象 <span className="font-mono text-slate-200" data-testid="pm-rt-n">{fmtInt(r.meta.n_subjects)}</span> 只（正式委托 ∪ 持仓），被至少一条规则标记的比例{' '}
            <span className="font-mono text-amber-300" data-testid="pm-rt-flagged-share">
              {fmtPct(r.meta.flagged_share, 1, false)}
            </span>
            。
          </div>
          <table className="w-full text-[11px]">
            <thead className="text-slate-500">
              <tr>
                <th className="text-left font-normal py-1">规则</th>
                <th className="text-left font-normal">定义</th>
                <th className="text-right font-normal">命中只数</th>
              </tr>
            </thead>
            <tbody>
              {rules.map(([k, def]) => (
                <tr key={k} className="border-t border-slate-800/70">
                  <td className="py-1 font-mono text-slate-200">{k}</td>
                  <td className="text-slate-400">{def}</td>
                  <td className="text-right font-mono text-slate-200" data-testid={`pm-rt-rule-${k}`}>
                    {fmtInt(rows.filter((x) => x.rules?.includes(k)).length)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="text-[11px] text-slate-400 space-y-0.5">
            <div>
              事后表现（{fmtInt(r.meta.horizon)} 日、相对研究池等权）：标记组跑输率 <span className="font-mono">{fmtPct(g?.hit_rate, 0, false)}</span>（n ={' '}
              {fmtInt(g?.flagged?.n)}），未标记组 <span className="font-mono">{fmtPct(g?.base_rate, 0, false)}</span>（n = {fmtInt(g?.unflagged?.n)}），差值{' '}
              <span className="font-mono">{fmtPct(g?.lift, 0)}</span>。
            </div>
            {r.meta.note && <div className="text-slate-500">接口说明：{r.meta.note}</div>}
            {r.warning && <div className="text-amber-300/90">{r.warning}</div>}
            {(r.missing_inputs?.length ?? 0) > 0 && <div className="text-amber-300/90">这一天缺少规则输入：{r.missing_inputs!.join('、')}，标记少不代表风险低。</div>}
            {r.meta.entry_date === null && <div className="text-slate-500">入场日：{DASH}（还没有下一交易日的行情，事后表现未到期）。</div>}
          </div>
        </div>
      )}
    </Panel>
  );
};
