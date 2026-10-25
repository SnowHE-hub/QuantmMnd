import React from 'react';
import { Hourglass } from 'lucide-react';

// 盘前作战室 v0 还没有的部分：等对应的后端模块完成、通过验收、挂到正在服务的接口上之后才出现。
// 这里只写在等什么，不放任何示意数字，也不请求还不存在的接口（本批只用现有接口）。
const ITEMS = [
  { what: '四维评分（基本面 / 消息事件 / 资金情绪 / 量价波动）与子项拆解、事件否决（分数条组件会用在这里）', task: 'A3', owner: 'Alpha' },
  { what: '市场态势分类与推荐风格（态势横幅目前只展示原始指标，不做分类）', task: 'A4', owner: 'Alpha' },
  { what: '盘前的持仓操作清单（每只持仓的诊断已在「我的持仓」页，需要后端挂载 V2 持仓接口；汇总进盘前作战室要等盘前作战生成器）', task: 'D1', owner: 'Delta' },
  { what: '精选候选：买入逻辑、风险、建议仓位与挂单区间（价位徽标会用在这里）', task: 'D1', owner: 'Delta' },
];

export const ComingSoonPanel: React.FC = () => (
  <section className="bg-slate-950/60 border border-dashed border-slate-700 rounded-xl p-4" data-testid="pm-coming-soon">
    <div className="flex items-center gap-2 text-sm font-bold text-slate-200">
      <Hourglass className="w-4 h-4 text-amber-400" /> 后端模块完成后才会出现在这里
    </div>
    <ul className="mt-2 space-y-1 text-[11px] text-slate-400">
      {ITEMS.map((x) => (
        <li key={x.what} className="flex flex-wrap gap-x-2">
          <span className="font-mono text-slate-200">{x.task}</span>
          <span>（{x.owner}）</span>
          <span>{x.what}</span>
          <span className="text-slate-500">· 尚未接入</span>
        </li>
      ))}
    </ul>
  </section>
);
