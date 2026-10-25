import React, { useState, useEffect } from 'react';
import { EChart as ReactECharts, EChartHandle } from '../common/EChart';
import { BookMarked, TrendingUp, Layers, CheckCircle2, ArrowRight } from 'lucide-react';
import { BooksOverview, BookNavRow } from '../../api/types';
import { quantmindApi } from '../../api/client';
import { DASH, fmtInt, fmtNum, fmtPct, isNum, toneCls } from '../v2/format';

interface ShadowBooksProps {
  booksOverview: BooksOverview | null;
  selectedDate: string;
}

export const ShadowBooks: React.FC<ShadowBooksProps> = ({ booksOverview, selectedDate }) => {
  const books = booksOverview?.books || {};
  const bookKeys = Object.keys(books);

  // 默认选中接口返回的第一本账本（原来账本没加载时兜底成写死的 'ridge_native_20d__all_boards'）
  const [selectedBook, setSelectedBook] = useState<string>(bookKeys[0] || '');
  const [navRows, setNavRows] = useState<BookNavRow[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (bookKeys.length && !bookKeys.includes(selectedBook)) setSelectedBook(bookKeys[0]);
  }, [bookKeys.join(','), selectedBook]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!selectedBook || !selectedDate) return;
    setLoading(true);
    quantmindApi
      .getBookDetail(selectedDate, selectedBook, 'nav')
      .then((rows) => setNavRows(rows || []))
      .catch((err) => console.warn('Failed to load book detail for', selectedBook, err))
      .finally(() => setLoading(false));
  }, [selectedBook, selectedDate]);

  // Chart
  const dates = navRows.map((r) => r.date?.slice(0, 10));
  const navNets = navRows.map((r) => r.nav_net);
  const excesses = navRows.map((r) => r.excess_net);

  const option = {
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      backgroundColor: 'rgba(15, 23, 42, 0.95)',
      borderColor: '#334155',
      textStyle: { color: '#f8fafc', fontSize: 11 },
    },
    legend: {
      data: ['策略净值 (NAV Net)', '超额收益 (Excess Net)'],
      textStyle: { color: '#94a3b8', fontSize: 11 },
      top: 5,
    },
    grid: { left: '4%', right: '3%', top: '15%', bottom: '10%' },
    xAxis: {
      type: 'category',
      data: dates,
      axisLine: { lineStyle: { color: '#334155' } },
      axisLabel: { color: '#94a3b8', fontSize: 10 },
    },
    yAxis: {
      type: 'value',
      scale: true,
      axisLine: { lineStyle: { color: '#334155' } },
      axisLabel: { color: '#94a3b8', fontSize: 10 },
      splitLine: { lineStyle: { color: '#1e293b' } },
    },
    series: [
      {
        name: '策略净值 (NAV Net)',
        type: 'line',
        data: navNets,
        smooth: true,
        lineStyle: { width: 2, color: '#10b981' },
        itemStyle: { color: '#10b981' },
      },
      {
        name: '超额收益 (Excess Net)',
        type: 'line',
        data: excesses,
        smooth: true,
        lineStyle: { width: 1.5, color: '#06b6d4' },
        itemStyle: { color: '#06b6d4' },
      },
    ],
  };

  return (
    <div className="bg-[#0c1220]/90 border border-slate-800 rounded-xl p-5 shadow-lg space-y-4">
      {/* Title */}
      <div className="flex items-center justify-between pb-3 border-b border-slate-800">
        <div className="flex items-center gap-2">
          <BookMarked className="w-4 h-4 text-emerald-400" />
          <h3 className="text-sm font-bold text-white">
            前瞻影子账本（Shadow Books）多臂策略容量评测
          </h3>
        </div>
        <span className="text-xs font-mono text-slate-400">
          共跟踪 {bookKeys.length} 个策略臂
        </span>
      </div>

      {/* Books Summary Table */}
      <div className="border border-slate-800 rounded-lg overflow-x-auto">
        <table className="w-full text-left text-xs divide-y divide-slate-800">
          <thead className="bg-slate-900 text-slate-400 font-medium">
            <tr>
              <th className="px-3.5 py-2">策略臂标识 (Arm & Board)</th>
              <th className="px-3 py-2 text-right" title="nav.final_net">最新净值（扣费）</th>
              <th className="px-3 py-2 text-right" title="nav.final_bench">基准净值</th>
              <th className="px-3 py-2 text-right" title="nav.cum_return_net">累计收益率</th>
              <th className="px-3 py-2 text-right" title="nav.ann_net_excess">年化超额（扣费）</th>
              <th className="px-3 py-2 text-right" title="config.top_n">目标只数</th>
              <th className="px-3 py-2 text-right" title="period.start ~ period.end">区间</th>
              <th className="px-3 py-2 text-center">状态</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60 bg-slate-950/40 font-mono">
            {bookKeys.map((k) => {
              const b = books[k];
              const isSelected = selectedBook === k;
              return (
                <tr
                  key={k}
                  onClick={() => setSelectedBook(k)}
                  className={`cursor-pointer transition ${
                    isSelected ? 'bg-blue-950/40 text-white font-bold' : 'hover:bg-slate-900/60 text-slate-300'
                  }`}
                >
                  <td className="px-3.5 py-2">
                    <span className="text-cyan-300">{k}</span>
                  </td>
                  {/* 全部读接口真实字段（nav.* / config.top_n / period），缺失显示 “—”；原来读不存在的顶层字段并兜底 “30 只” */}
                  <td className="px-3 py-2 text-right tabular-nums" data-testid={`book-nav-${k}`}>
                    {fmtNum(b?.nav?.final_net, 4)}
                  </td>
                  <td className="px-3 py-2 text-right tabular-nums text-slate-400" data-testid={`book-bench-${k}`}>
                    {fmtNum(b?.nav?.final_bench, 4)}
                  </td>
                  <td className={`px-3 py-2 text-right tabular-nums ${toneCls(b?.nav?.cum_return_net)}`} data-testid={`book-cum-${k}`}>
                    {fmtPct(b?.nav?.cum_return_net)}
                  </td>
                  <td className={`px-3 py-2 text-right tabular-nums ${toneCls(b?.nav?.ann_net_excess)}`} data-testid={`book-excess-${k}`}>
                    {fmtPct(b?.nav?.ann_net_excess)}
                  </td>
                  <td className="px-3 py-2 text-right text-slate-400 tabular-nums" data-testid={`book-topn-${k}`}>
                    {isNum(b?.config?.top_n) ? `${fmtInt(b?.config?.top_n)} 只` : DASH}
                  </td>
                  <td className="px-3 py-2 text-right text-slate-500 tabular-nums">
                    {b?.period?.start && b?.period?.end ? `${b.period.start.slice(5)} ~ ${b.period.end.slice(5)}` : DASH}
                  </td>
                  <td className="px-3 py-2 text-center">
                    <span
                      className={`text-[10px] px-2 py-0.5 rounded ${
                        isSelected
                          ? 'bg-blue-600 text-white font-bold'
                          : 'bg-slate-800 text-slate-400'
                      }`}
                    >
                      {isSelected ? '选定查看' : '点击分析'}
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Selected Book NAV Curve */}
      <div className="pt-2">
        <div className="text-xs font-semibold text-slate-300 mb-1 flex items-center justify-between">
          <span>{selectedBook} 实时前瞻净值轨迹</span>
          <span className="text-[11px] text-slate-400 font-mono" data-testid="book-last-positions">
            最新持仓 {fmtInt(navRows.length ? navRows[navRows.length - 1].n_positions : null)} 只
            <span className="text-slate-600">（nav 最后一行 n_positions，{navRows.length ? navRows[navRows.length - 1].date?.slice(0, 10) : DASH}）</span>
          </span>
          {loading && <span className="text-cyan-400 animate-pulse font-mono">加载中...</span>}
        </div>
        <div className="h-64 w-full">
          <ReactECharts option={option} style={{ height: '100%', width: '100%' }} />
        </div>
      </div>
    </div>
  );
};
