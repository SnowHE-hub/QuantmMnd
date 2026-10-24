import React from 'react';
import {
  Compass,
  Database,
  BarChart3,
  TrendingUp,
  BookOpen,
  PlayCircle,
  Wallet,
  Sunrise,
  LineChart,
  Briefcase,
  Swords,
  Server,
  FileText,
} from 'lucide-react';
import type { AvailableDates, HealthInfo } from '../../api/types';

export type TabKey =
  | 'premarket'
  | 'postmarket'
  | 'holdings'
  | 'arena'
  | 'topology'
  | 'data_observatory'
  | 'cockpit'
  | 'brokerage'
  | 'stock_terminal'
  | 'research_reader'
  | 'runbook';

interface SidebarProps {
  activeTab: TabKey;
  onTabChange: (tab: TabKey) => void;
  catalogCount: number;
  taskCardsCount: number;
  health?: HealthInfo | null;
  dates?: AvailableDates | null;
}

interface Item {
  key: TabKey;
  label: string;
  sublabel: string;
  icon: React.ComponentType<{ className?: string }>;
  badge: string;
  pending?: boolean; // 占位页：后端模块还没完成
}

// V2 导航：今日作战 / 我的持仓 / 策略实验室 / 研究与系统（原有页面全部保留）。
// 底部状态只显示接口返回的真实信息（原来写死的 “6 Agents”“4 族 ENS”“19 / 19 (100%)” 已去掉）。
export const Sidebar: React.FC<SidebarProps> = ({ activeTab, onTabChange, catalogCount, taskCardsCount, health, dates }) => {
  const lastFormal = dates?.formal?.length ? dates.formal[dates.formal.length - 1] : null;
  const sections: { title: string; items: Item[] }[] = [
    {
      title: '今日作战',
      items: [
        { key: 'premarket', label: '盘前作战室', sublabel: 'Pre-market War Room', icon: Sunrise, badge: 'v0' },
        { key: 'postmarket', label: '盘后复盘中心', sublabel: 'Post-market Review', icon: LineChart, badge: '待 D2', pending: true },
      ],
    },
    {
      title: '我的持仓',
      items: [{ key: 'holdings', label: '持仓顾问台', sublabel: 'Holdings Advisor', icon: Briefcase, badge: '待接口', pending: true }],
    },
    {
      title: '策略实验室',
      items: [{ key: 'arena', label: '多策略赛马', sublabel: 'Strategy Arena', icon: Swords, badge: '待竞技场', pending: true }],
    },
    {
      title: '研究与系统',
      items: [
        { key: 'cockpit', label: '核心投研工作台', sublabel: 'Formal Tiers & Radar', icon: BarChart3, badge: '正式日报' },
        { key: 'brokerage', label: '模拟账户与交割单', sublabel: 'Simulated Brokerage', icon: Wallet, badge: '逐笔记账' },
        { key: 'stock_terminal', label: '个股深度透视', sublabel: 'K-Line & Claim Inspector', icon: TrendingUp, badge: '声明核验' },
        { key: 'research_reader', label: '成果与研报精读', sublabel: 'Simulations & Reports', icon: BookOpen, badge: taskCardsCount ? `${taskCardsCount} 张任务卡` : '任务卡' },
        { key: 'data_observatory', label: '数据资产与血缘', sublabel: 'Data Lineage & Storage', icon: Database, badge: catalogCount ? `${catalogCount} 个数据集` : '数据清单' },
        { key: 'topology', label: '全景沙盘与拓扑', sublabel: 'System Topology', icon: Compass, badge: '漏斗' },
        { key: 'runbook', label: '零代码操作中心', sublabel: 'Zero-CLI Playbooks', icon: PlayCircle, badge: '白名单任务' },
      ],
    },
  ];

  return (
    <aside className="w-64 border-r border-slate-800 bg-[#070b14] flex flex-col justify-between shrink-0 select-none" data-testid="sidebar">
      <nav className="p-3 space-y-3 overflow-y-auto">
        {sections.map((sec) => (
          <div key={sec.title} data-testid={`nav-section-${sec.title}`}>
            <div className="px-3 pb-1 text-[10px] font-semibold text-slate-500 tracking-wider">{sec.title}</div>
            <div className="space-y-0.5">
              {sec.items.map((item) => {
                const Icon = item.icon;
                const isActive = activeTab === item.key;
                return (
                  <button
                    key={item.key}
                    data-testid={`nav-${item.key}`}
                    onClick={() => onTabChange(item.key)}
                    className={`w-full flex items-center justify-between px-3 py-1.5 rounded-lg text-left transition-all ${
                      isActive
                        ? 'bg-blue-600/20 text-blue-400 border border-blue-500/40 shadow-sm shadow-blue-500/10 font-medium'
                        : 'text-slate-400 hover:text-slate-200 hover:bg-slate-900/60 border border-transparent'
                    }`}
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      <Icon className={`w-4 h-4 shrink-0 ${isActive ? 'text-blue-400' : item.pending ? 'text-slate-600' : 'text-slate-500'}`} />
                      <div className="min-w-0">
                        <div className={`text-xs font-medium truncate ${item.pending ? 'text-slate-400' : 'text-slate-200'}`}>{item.label}</div>
                        <div className="text-[10px] text-slate-500 font-mono truncate">{item.sublabel}</div>
                      </div>
                    </div>
                    <span
                      className={`text-[10px] px-1.5 py-0.5 rounded font-mono shrink-0 ${
                        isActive ? 'bg-blue-500/30 text-blue-200' : item.pending ? 'bg-amber-950/60 text-amber-400/80' : 'bg-slate-800/80 text-slate-400'
                      }`}
                    >
                      {item.badge}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      {/* 底部：只放接口返回的真实状态 */}
      <div className="p-3 border-t border-slate-900 bg-slate-950/60">
        <div className="rounded-lg p-2.5 bg-slate-900/60 border border-slate-800 text-[11px] space-y-1.5" data-testid="sidebar-status">
          <div className="flex items-center justify-between text-slate-400">
            <span className="flex items-center gap-1.5">
              <Server className="w-3.5 h-3.5 text-cyan-400" />
              <span>最新运行日</span>
            </span>
            <span className="text-cyan-300 font-mono" data-testid="sidebar-latest-run">{health?.latest_run || '—'}</span>
          </div>
          <div className="flex items-center justify-between text-slate-400">
            <span className="flex items-center gap-1.5">
              <FileText className="w-3.5 h-3.5 text-blue-400" />
              <span>最近的正式日报</span>
            </span>
            <span className="text-blue-300 font-mono" data-testid="sidebar-last-formal">{lastFormal || '—'}</span>
          </div>
          <div className="text-[10px] text-slate-600 font-mono">GET /api/health · /api/dates</div>
        </div>
      </div>
    </aside>
  );
};
