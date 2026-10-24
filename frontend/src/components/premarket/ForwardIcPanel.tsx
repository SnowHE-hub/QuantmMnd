import React, { useMemo } from 'react';
import { FlaskConical } from 'lucide-react';
import type { ForwardIcResponse } from '../../api/analytics';
import { EChart } from '../common/EChart';
import { Panel, PanelState } from '../v2/Panel';
import { DASH, fmtInt, fmtNum, fmtPct, isNum, toneCls } from '../v2/format';
import type { ApiState } from '../v2/useApi';

const UP = '#e11d48';
const DOWN = '#059669';

// 前瞻验证：模型（名称取接口返回的 model，默认是后端的 ens_20d）每个运行日的事后 Rank IC（研究池）与前 10% 相对研究池的超额，后端按 T+1 开盘复权入场计算。
export const ForwardIcPanel: React.FC<{ ic: ApiState<ForwardIcResponse>; horizon: number; onHorizon: (h: number) => void }> = ({ ic, horizon, onHorizon }) => {
  const r = ic.data;
  const done = useMemo(() => (r?.rows ?? []).filter((x) => isNum(x.ic)), [r]);
  const lastDone = done.length ? done[done.length - 1].as_of : null;
  const option = useMemo(
    () => ({
      grid: { left: 44, right: 12, top: 16, bottom: 24 },
      tooltip: { trigger: 'axis', valueFormatter: (v: number) => (Number.isFinite(v) ? v.toFixed(3) : '—') },
      xAxis: { type: 'category', data: done.map((x) => x.as_of.slice(5)), axisLabel: { color: '#94a3b8', fontSize: 10 } },
      yAxis: { type: 'value', axisLabel: { color: '#94a3b8', fontSize: 10 }, splitLine: { lineStyle: { color: '#1e293b' } } },
      series: [
        {
          name: `Rank IC（${horizon} 日）`,
          type: 'bar',
          barMaxWidth: 18,
          data: done.map((x) => ({ value: x.ic, itemStyle: { color: (x.ic ?? 0) >= 0 ? UP : DOWN } })),
        },
      ],
    }),
    [done, horizon]
  );
  return (
    <Panel
      testid="pm-forward-ic"
      icon={<FlaskConical className="w-4 h-4 text-emerald-400" />}
      title={`前瞻验证：模型事后 IC（${r?.model ?? DASH}，${horizon} 日）`}
      subtitle="T 日信号 → T+1 开盘复权入场 → 持有 h 个交易日；研究池内的 Rank IC 与前 10% 相对研究池等权的超额。"
      actions={
        <div className="flex gap-1 text-[11px]">
          {[1, 5, 10].map((h) => (
            <button
              key={h}
              data-testid={`pm-ic-h-${h}`}
              onClick={() => onHorizon(h)}
              className={`px-2 py-0.5 rounded ${h === horizon ? 'bg-emerald-700 text-white' : 'bg-slate-900 text-slate-300 border border-slate-700'}`}
            >
              {h} 日
            </button>
          ))}
        </div>
      }
      sources={[{ endpoint: ic.endpoint, asOf: lastDone, asOfNote: '接口不返回 as_of；这里写最近一个已到期的运行日', status: ic.status, error: ic.error }]}
      note={r?.note ? `接口说明：${r.note}` : undefined}
    >
      <PanelState status={ic.status} error={ic.error} what="前瞻验证" />
      {r && (
        <div className="space-y-2 text-xs">
          <div className="font-mono text-[11px] text-slate-200" data-testid="pm-ic-summary">
            已到期 {fmtInt(r.n_dates)} 个运行日，平均 IC = {isNum(r.mean_ic) ? r.mean_ic.toFixed(3) : DASH}
          </div>
          {done.length > 0 ? <EChart option={option} style={{ height: 150 }} /> : <div className="text-slate-500">还没有到期的运行日。</div>}
          <div className="max-h-48 overflow-y-auto">
            <table className="w-full text-[11px] font-mono">
              <thead className="text-slate-500 font-sans">
                <tr>
                  <th className="text-left font-normal py-1">信号日</th>
                  <th className="text-right font-normal">Rank IC</th>
                  <th className="text-right font-normal">样本</th>
                  <th className="text-right font-normal">前 10% − 研究池</th>
                  <th className="text-right font-normal">退出日 / 说明</th>
                </tr>
              </thead>
              <tbody>
                {r.rows.map((x) => (
                  <tr key={x.as_of} className="border-t border-slate-800/70" data-testid="pm-ic-row" data-asof={x.as_of}>
                    <td className="py-0.5 text-slate-300">{x.as_of}</td>
                    <td className={`text-right ${toneCls(x.ic)}`}>{isNum(x.ic) ? fmtNum(x.ic, 3) : DASH}</td>
                    <td className="text-right text-slate-400">{isNum(x.ic) ? fmtInt(x.n) : DASH}</td>
                    <td className={`text-right ${toneCls(x.top10_minus_pool)}`}>{fmtPct(x.top10_minus_pool)}</td>
                    <td className="text-right text-slate-500 font-sans">{x.exit_date ?? x.note ?? DASH}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Panel>
  );
};
