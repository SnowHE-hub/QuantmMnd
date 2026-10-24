import React from 'react';
import { Hourglass, LineChart, Swords, Wallet } from 'lucide-react';

// 占位页：如实说明在等哪个后端模块，不显示任何数字（任务编号除外），不放示例行、示意图或模拟结果，
// 也不请求还不存在的接口（本批只用现有接口）。后端模块完成并通过验收后，由前端任务 F2 / F3 / F4 接入真实接口。
interface PlaceholderSpec {
  key: 'postmarket' | 'holdings' | 'arena';
  title: string;
  icon: React.ReactNode;
  headline: string; // 例如 “待后端 D2 完成”
  waitingFor: { task: string; owner: string; files: string }[];
  willShow: string[];
  frontendTask: string;
}

const SPECS: Record<PlaceholderSpec['key'], PlaceholderSpec> = {
  postmarket: {
    key: 'postmarket',
    title: '盘后复盘中心',
    icon: <LineChart className="w-5 h-5 text-sky-400" />,
    headline: '待后端 D2 完成',
    waitingFor: [
      { task: 'D2', owner: 'Delta', files: 'quantmind/v2/daily/postmarket.py（盘后复盘生成器）' },
      { task: 'G3', owner: 'Gamma', files: 'quantmind/v2/api/arena.py（赛马当日排名）' },
    ],
    willShow: ['市场回顾', '持仓盈亏归因', '昨日建议的事后对错（与 /api/forward 同一口径：次日开盘复权入场）', '赛马当日排名', '各维度、各 Agent 的命中率', '明日观察清单'],
    frontendTask: 'F4',
  },
  holdings: {
    key: 'holdings',
    title: '我的持仓 · 持仓顾问台',
    icon: <Wallet className="w-5 h-5 text-sky-400" />,
    headline: '待后端持仓接口完成',
    waitingFor: [
      { task: 'B1', owner: 'Beta', files: 'quantmind/v2/holdings/（个人持仓账本，只存在本机）' },
      { task: 'B4', owner: 'Beta', files: 'quantmind/v2/api/holdings.py（每只持仓的诊断）' },
    ],
    willShow: ['录入、修改、删除个人持仓（数据只存在本机，不发给任何外部模型）', '每只持仓的去留诊断与触发的卖出规则', '止损价、止盈价与建议区间', '换股配对（扣除双边税费后的净增益）', '每条建议的证据编号'],
    frontendTask: 'F2',
  },
  arena: {
    key: 'arena',
    title: '策略实验室 · 多策略赛马',
    icon: <Swords className="w-5 h-5 text-sky-400" />,
    headline: '待赛马竞技场接口完成',
    waitingFor: [
      { task: 'G1', owner: 'Gamma', files: 'quantmind/v2/arena/（竞技场模拟器）' },
      { task: 'G3', owner: 'Gamma', files: 'quantmind/v2/api/arena.py（全矩阵结果与排行榜接口）' },
    ],
    willShow: ['各策略同屏净值', '指标表（同一模拟器、同一套执行规则与费用）', '按市场态势分段的表现', '近期排行榜（只作展示，不自动切换实盘规则）', '确认性比较的置信区间与多重比较说明'],
    frontendTask: 'F3',
  },
};

export const PlaceholderView: React.FC<{ kind: PlaceholderSpec['key'] }> = ({ kind }) => {
  const s = SPECS[kind];
  return (
    <div className="max-w-3xl mx-auto mt-6 bg-[#0c1220]/90 border border-slate-800 rounded-xl p-6 space-y-4" data-testid={`placeholder-${kind}`}>
      <div className="flex items-center gap-3">
        {s.icon}
        <div>
          <h2 className="text-base font-bold text-white">{s.title}</h2>
          <div className="text-sm text-amber-300 flex items-center gap-1.5 mt-0.5" data-testid="placeholder-headline">
            <Hourglass className="w-4 h-4" />
            {s.headline}
          </div>
        </div>
      </div>
      <p className="text-xs text-slate-400 leading-relaxed">
        这个页面还没有接入数据：它依赖的后端模块还在开发中，正在服务的接口里还没有它。为了不误导，这里不显示任何示意数字、示例持仓或模拟结果；
        后端模块完成并通过独立验收后，前端任务 {s.frontendTask} 会把真实接口接进来。
      </p>
      <div>
        <div className="text-xs font-semibold text-slate-200 mb-1.5">在等这些后端任务</div>
        <ul className="space-y-1">
          {s.waitingFor.map((w) => (
            <li key={w.task} className="text-[11px] text-slate-400 flex flex-wrap gap-x-2">
              <span className="font-mono text-slate-200">{w.task}</span>
              <span>（{w.owner}）</span>
              <span className="font-mono text-slate-500">{w.files}</span>
              <span className="text-slate-500">· 尚未接入</span>
            </li>
          ))}
        </ul>
      </div>
      <div>
        <div className="text-xs font-semibold text-slate-200 mb-1.5">接入后这里会显示</div>
        <ul className="list-disc pl-5 space-y-0.5 text-[11px] text-slate-400">
          {s.willShow.map((x) => (
            <li key={x}>{x}</li>
          ))}
        </ul>
      </div>
    </div>
  );
};
