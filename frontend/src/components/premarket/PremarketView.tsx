import React, { useMemo, useState } from 'react';
import { Sunrise } from 'lucide-react';
import type { AvailableDates, BrainResponse, BypassEvent, FormalReport, MarketState } from '../../api/types';
import type { ForwardIcResponse, RedTeamResponse } from '../../api/analytics';
import { RegimeBanner } from '../v2/RegimeBanner';
import { DataProvenance } from '../v2/DataProvenance';
import { DASH } from '../v2/format';
import { useApi } from '../v2/useApi';
import { TierOrdersPanel, sortedTiers } from './TierOrdersPanel';
import { BrainPanel } from './BrainPanel';
import { BypassPanel } from './BypassPanel';
import { RedTeamPanel } from './RedTeamPanel';
import { ForwardIcPanel } from './ForwardIcPanel';
import { D1Plan } from './D1Plan';

interface Props {
  selectedDate: string;
  latestDate: string;
  dates: AvailableDates | null;
  onSelectTicker: (t: string) => void;
}

const MODE_CN: Record<string, string> = { preview: '首次调仓前预览（尚未成交）', live: '实盘纸面跟踪' };

// 盘前作战室（D1）：上半部分是盘前作战计划（/api/v2/premarket/{date}：态势定调、推荐风格、持仓操作清单、精选候选），
// 下半部分是 v0 已有的面板（/api/market、/api/formal、/api/brain、/api/bypass、/api/forward_ic、/api/redteam）。
// 页面上的每个数字都来自这些接口；后端没有盘前作战接口时如实说明，不显示、不估算。
export const PremarketView: React.FC<Props> = ({ selectedDate, latestDate, dates, onSelectTicker }) => {
  const d = selectedDate;
  const [icH, setIcH] = useState(5);
  // 只请求这一天确实存在的产物（/api/dates 列出了哪些天有正式日报、大脑意见）；列表拿不到时照常请求，由接口返回 404
  const hasFormal = !dates?.formal || dates.formal.includes(d);
  const hasBrain = !dates?.brain || dates.brain.includes(d);

  const market = useApi<MarketState>(d ? `/market/${d}` : null);
  const formal = useApi<FormalReport>(d && hasFormal ? `/formal/${d}` : null);
  const brain = useApi<BrainResponse>(d && hasBrain ? `/brain/${d}` : null);
  const bypass = useApi<BypassEvent[]>(d ? `/bypass/${d}?importance=major` : null);
  const redteam = useApi<RedTeamResponse>(d && hasFormal ? `/redteam/${d}?source=formal&horizon=5&version=v2` : null);
  const ic = useApi<ForwardIcResponse>(`/forward_ic?horizon=${icH}`);

  const f = formal.data;
  const { subjects, names } = useMemo(() => {
    const s = new Set<string>();
    const n: Record<string, string> = {};
    sortedTiers(f).forEach(([, t]) => {
      (t.orders_next_open ?? []).forEach((o) => {
        s.add(o.ticker);
        n[o.ticker] = o.name;
      });
      (t.holdings ?? []).forEach((h) => {
        s.add(h.ticker);
        n[h.ticker] = h.name;
      });
    });
    return { subjects: s, names: n };
  }, [f]);

  const noFormalMsg = !hasFormal
    ? `这一天没有正式日报（/api/dates 的 formal 列表里没有 ${d}；有正式日报的日期：${dates?.formal?.join('、') || DASH}）。`
    : undefined;
  const noBrainMsg = !hasBrain
    ? `这一天没有 Agent 大脑意见（/api/dates 的 brain 列表里没有 ${d}；有大脑意见的日期：${dates?.brain?.join('、') || DASH}）。`
    : undefined;
  const isLatest = !!latestDate && d === latestDate;

  return (
    <div className="space-y-4" data-testid="premarket-view">
      {/* 页头：v0 说明 + 正式计划状态 */}
      <section className="bg-gradient-to-r from-slate-900 via-[#0c1220] to-slate-900 border border-slate-800 rounded-xl p-4">
        <div className="flex flex-wrap items-center gap-2">
          <Sunrise className="w-5 h-5 text-amber-400" />
          <h2 className="text-base font-bold text-white">盘前作战室</h2>
          <span className="px-2 py-0.5 rounded bg-amber-950 border border-amber-800 text-amber-300 text-[11px] font-mono" data-testid="pm-v0-badge">
            D1
          </span>
          <span className="text-xs text-slate-400">
            截面 <span className="font-mono text-cyan-300" data-testid="pm-date">{d || DASH}</span>
            {d && (isLatest ? '（最新运行日）' : latestDate ? `（历史截面；最新运行日 ${latestDate}）` : '')}
          </span>
        </div>
        <p className="mt-2 text-xs text-slate-400 leading-relaxed" data-testid="pm-v0-note">
          盘前作战计划：态势定调（regime-v3 规则态势）→ 推荐风格与仓位上限（规则映射；现有证据不支持按态势调权或止损规则带来改善，见风格面板）→ 持仓操作清单（B4 持仓诊断）→
          精选候选（pillars-v4 四维评分与否决：四维拆解、买入逻辑、风险、建议仓位与挂单区间，每条附证据编号）。只用决策日及以前的数据，不调用任何模型。
          下方是正式计划（纸面账户）的下一交易日开盘委托、Agent 大脑、今日重大事件、前瞻验证与红队规则。全部是盘前参考，不是投资建议。
        </p>
        {noFormalMsg && <div className="mt-2 text-xs text-amber-300" data-testid="pm-no-formal">{noFormalMsg}</div>}
        {f && (
          <div className="mt-3 grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2 text-[11px]" data-testid="pm-plan-status">
            <Kv k="模式" v={MODE_CN[f.mode] ?? f.mode} />
            <Kv k="go_live" v={f.go_live ? String(f.go_live) : DASH} />
            <Kv k="下个调仓日" v={f.next_rebalance || DASH} testid="pm-next-rebalance" />
            <Kv k="今天是调仓日" v={f.today_is_rebalance ? '是' : '否'} />
            <Kv k="熔断开关 kill_switch" v={f.kill_switch ? '已触发' : '未触发'} cls={f.kill_switch ? 'text-rose-300' : undefined} />
            <Kv k="用户批准日" v={f.approval?.approved_on || DASH} />
          </div>
        )}
        {f?.approval?.evidence_at_approval && (
          <details className="mt-2 text-[11px] text-slate-400">
            <summary className="cursor-pointer text-slate-300">批准时的证据（原文）</summary>
            <p className="mt-1 leading-relaxed">{f.approval.evidence_at_approval}</p>
          </details>
        )}
        <DataProvenance sources={[{ endpoint: formal.endpoint, asOf: f?.as_of, status: hasFormal ? formal.status : undefined, error: formal.error }]} />
      </section>

      <D1Plan date={d} onSelectTicker={onSelectTicker} />

      <RegimeBanner api={market} />

      {hasFormal ? (
        <TierOrdersPanel date={d} formal={formal} brain={brain} bypass={bypass} redteam={redteam} onSelectTicker={onSelectTicker} />
      ) : null}

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <BrainPanel brain={brain} names={names} onSelectTicker={onSelectTicker} skipped={noBrainMsg} />
        <BypassPanel bypass={bypass} date={d} subjects={subjects} formalAvailable={Boolean(f)} names={names} onSelectTicker={onSelectTicker} />
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <RedTeamPanel redteam={redteam} skipped={noFormalMsg ? '这一天没有正式委托，红队规则（source = formal）无从评估。' : undefined} />
        <ForwardIcPanel ic={ic} horizon={icH} onHorizon={setIcH} />
      </div>
    </div>
  );
};

const Kv: React.FC<{ k: string; v: string; cls?: string; testid?: string }> = ({ k, v, cls, testid }) => (
  <div className="p-2 rounded bg-slate-950/60 border border-slate-800">
    <div className="text-[10px] text-slate-500">{k}</div>
    <div className={`font-mono mt-0.5 ${cls ?? 'text-slate-100'}`} data-testid={testid}>
      {v}
    </div>
  </div>
);
