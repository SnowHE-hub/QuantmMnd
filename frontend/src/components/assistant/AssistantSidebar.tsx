import React, { useRef, useState } from 'react';
import { Bot, Send, X } from 'lucide-react';
import { assistantApi, assistantPaths, buildAskBody, Budget, parseTickerInput } from '../../api/assistant';
import { useApi } from '../v2/useApi';
import { useAccounts } from '../v2/AccountsContext';
import { DASH, isNum } from '../v2/format';
import { AssistantTurn, Turn, fmtRaw } from './AssistantTurn';

// 研究助手对话侧栏（S2）：后端是 S1 的 POST /api/v2/assistant/ask。
// 隐私硬约束：
// - 问题只由用户自己输入；股票代码只来自用户在代码框里自己输入的（不从持仓 / 自选 / 诊断里取，也没有“带入持仓”一类的按钮）；
// - 勾选“附上本机持仓诊断”时只把账户名放进请求体（只到本机后端），持仓代码不进 tickers；诊断由后端在本机生成，
//   出现在响应的 local_sections 里，这里原样显示；
// - 账户列表用 App 层共享的那一份（勾选之后才用到），只显示账户名；对话只在当前页面的内存里，不写浏览器存储。

const PRIVACY_HINT =
  '问题会发给外部模型：不要写自己的股数、成本、金额、本金和账户名，也不要写自己买过 / 持有哪只。' +
  '想看自己的持仓，勾选“附上本机持仓诊断”——诊断只在本机计算，不发给模型。代码框里只放这次要问的股票。';

const BudgetBar: React.FC<{ version: number }> = ({ version }) => {
  const b = useApi<Budget>(assistantPaths.budget, version);
  if (b.status === 'missing') return <div data-testid="as-budget" data-state="missing" className="text-[11px] text-amber-300">后端没有助手接口（{b.endpoint}）</div>;
  if (b.status === 'error') return <div data-testid="as-budget" data-state="error" className="text-[11px] text-amber-300">预算读取出错：{b.error}</div>;
  const d = b.data;
  return (
    <div data-testid="as-budget" data-state={b.status} className="text-[11px] text-slate-400 space-y-0.5" title={d?.note ?? ''}>
      <div>
        今日（北京 <span data-testid="as-budget-date" className="font-mono">{d?.date_bj ?? DASH}</span>）估算已用{' '}
        <span data-testid="as-budget-spent" className="font-mono text-slate-200">{d && isNum(d.spent_rmb) ? `¥${fmtRaw(d.spent_rmb)}` : DASH}</span> / 日上限{' '}
        <span data-testid="as-budget-daily" className="font-mono text-slate-200">{d && isNum(d.daily_rmb) ? `¥${fmtRaw(d.daily_rmb)}` : DASH}</span>，剩余{' '}
        <span data-testid="as-budget-remaining" className="font-mono text-slate-200">{d && isNum(d.remaining_rmb) ? `¥${fmtRaw(d.remaining_rmb)}` : DASH}</span>
        （可用 <span data-testid="as-budget-usable" className="font-mono">{d && isNum(d.usable_rmb) ? `¥${fmtRaw(d.usable_rmb)}` : DASH}</span>，
        已调用模型 <span data-testid="as-budget-calls" className="font-mono">{d?.n_llm_calls ?? DASH}</span> 次）
      </div>
      <div>
        单次上限 <span data-testid="as-budget-per-request" className="font-mono">{d && isNum(d.per_request_rmb) ? `¥${fmtRaw(d.per_request_rmb)}` : DASH}</span>，单次费用上界{' '}
        <span data-testid="as-budget-per-request-max" className="font-mono">{d && isNum(d.per_request_max_rmb) ? `¥${fmtRaw(d.per_request_max_rmb)}` : DASH}</span>
        {b.refreshing && <span className="ml-1 text-sky-400">更新中</span>}
      </div>
      {d?.note && (
        <details className="text-slate-500">
          <summary className="cursor-pointer">费用怎么估算</summary>
          <div data-testid="as-budget-note">{d.note}</div>
        </details>
      )}
    </div>
  );
};

const AccountPicker: React.FC<{ value: string; onChange: (v: string) => void }> = ({ value, onChange }) => {
  const a = useAccounts(); // App 层共享的账户列表（U14：全站只读一次）；只取账户名
  if (a.status === 'missing') return <span data-testid="as-account-missing" className="text-[11px] text-amber-300">后端没有本机持仓接口</span>;
  if (a.status === 'error') return <span className="text-[11px] text-amber-300">账户列表读取出错：{a.error}</span>;
  const accs = a.data ?? [];
  if (a.status === 'ok' && accs.length === 0) return <span data-testid="as-account-none" className="text-[11px] text-slate-400">本机还没有账户</span>;
  return (
    <select data-testid="as-account" value={value} onChange={(e) => onChange(e.target.value)} className="bg-slate-900 border border-slate-700 rounded px-1.5 py-0.5 text-xs text-slate-200">
      <option value="">选择账户</option>
      {accs.map((x) => (
        <option key={x.id} value={x.name}>
          {x.name}
        </option>
      ))}
    </select>
  );
};

export const AssistantSidebar: React.FC<{ open: boolean; onClose: () => void }> = ({ open, onClose }) => {
  const [question, setQuestion] = useState('');
  const [tickers, setTickers] = useState<string[]>([]);
  const [tickerText, setTickerText] = useState('');
  const [tickerErr, setTickerErr] = useState<string[]>([]);
  const [asOf, setAsOf] = useState('');
  const [includeHoldings, setIncludeHoldings] = useState(false);
  const [account, setAccount] = useState('');
  const [turns, setTurns] = useState<Turn[]>([]);
  const [budgetVersion, setBudgetVersion] = useState(0);
  const seq = useRef(0);

  const addTickers = () => {
    const { tickers: ok, invalid } = parseTickerInput(tickerText);
    setTickers((cur) => [...new Set([...cur, ...ok])]);
    setTickerErr(invalid);
    if (!invalid.length) setTickerText('');
  };

  const pending = turns.some((t) => t.pending);
  const needAccount = includeHoldings && !account;
  const canSend = question.trim().length > 0 && !pending && !needAccount;

  const submit = async () => {
    if (!canSend) return;
    const body = buildAskBody({ question, tickers, asOf, includeHoldings, account });
    const id = ++seq.current;
    setTurns((ts) => [...ts, { id, body, pending: true, response: null, error: null }]);
    setQuestion(''); // 发出的原文留在这一轮里显示；代码、as_of、诊断开关保留给下一问
    const res = await assistantApi.ask(body);
    setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, pending: false, response: res.ok ? res.data : null, error: res.ok ? null : res.error } : t)));
    setBudgetVersion((v) => v + 1);
  };

  return (
    <aside
      data-testid="assistant-panel"
      data-open={String(open)}
      className={`fixed top-0 right-0 z-50 h-full w-full sm:w-[560px] bg-[#0b1120] border-l border-slate-700 shadow-2xl flex-col ${open ? 'flex' : 'hidden'}`}
    >
      <div className="flex items-center justify-between px-3 py-2 border-b border-slate-800">
        <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
          <Bot className="w-4 h-4 text-sky-400" /> 研究助手
          <span className="text-[10px] font-normal text-slate-500">只用公开数据回答，数字逐条代码核对</span>
        </div>
        <button data-testid="as-close" onClick={onClose} className="p-1 text-slate-400 hover:text-white" title="关闭">
          <X className="w-4 h-4" />
        </button>
      </div>

      <div className="px-3 py-2 border-b border-slate-800 space-y-1.5">
        <div data-testid="as-privacy-hint" className="text-[11px] text-amber-200/90 bg-amber-950/30 border border-amber-800/50 rounded px-2 py-1">
          {PRIVACY_HINT}
        </div>
        {open && <BudgetBar version={budgetVersion} />}
      </div>

      <div className="flex-1 overflow-y-auto px-3 py-2 space-y-3" data-testid="as-turns">
        {turns.length === 0 && <div className="text-xs text-slate-500">还没有提问。对话只保存在当前页面里，刷新后清空。</div>}
        {turns.map((t) => (
          <AssistantTurn key={t.id} t={t} />
        ))}
      </div>

      <div className="border-t border-slate-800 px-3 py-2 space-y-1.5">
        <textarea
          data-testid="as-question-input"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) submit();
          }}
          rows={3}
          placeholder="例如：贵州茅台最近一期财报怎么样？（Ctrl+Enter 发送）"
          className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-sm text-slate-100 placeholder:text-slate-600"
        />
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <input
            data-testid="as-ticker-input"
            value={tickerText}
            onChange={(e) => setTickerText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                addTickers();
              }
            }}
            placeholder="要问的股票代码，如 600519.SH"
            className="w-44 bg-slate-900 border border-slate-700 rounded px-1.5 py-0.5 text-slate-200 placeholder:text-slate-600"
          />
          <button data-testid="as-ticker-add" onClick={addTickers} className="px-2 py-0.5 rounded border border-slate-600 text-slate-300 hover:bg-slate-800">
            加入代码
          </button>
          {tickers.map((t) => (
            <span key={t} data-testid="as-ticker-chip" data-ticker={t} className="px-1.5 py-0.5 rounded bg-slate-800 border border-slate-600 font-mono text-slate-200">
              {t}
              <button data-testid="as-ticker-remove" onClick={() => setTickers((cur) => cur.filter((x) => x !== t))} className="ml-1 text-slate-500 hover:text-white" title="移除">
                ×
              </button>
            </span>
          ))}
        </div>
        {tickerErr.length > 0 && (
          <div data-testid="as-ticker-error" className="text-[11px] text-amber-300">
            代码格式应为 6 位数字加 .SH / .SZ / .BJ，没有加入：{tickerErr.join('、')}
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
          <label className="flex items-center gap-1">
            as_of
            <input data-testid="as-asof-input" type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} className="bg-slate-900 border border-slate-700 rounded px-1 py-0.5 text-slate-200" />
          </label>
          {!asOf && <span className="text-[10px] text-slate-500">不填 = 后端用今天（非交易日回退到上一交易日）</span>}
          <label className="flex items-center gap-1">
            <input data-testid="as-include-holdings" type="checkbox" checked={includeHoldings} onChange={(e) => setIncludeHoldings(e.target.checked)} />
            附上本机持仓诊断
          </label>
          {includeHoldings && <AccountPicker value={account} onChange={setAccount} />}
        </div>
        <div className="flex items-center justify-between">
          <span className="text-[10px] text-slate-500">
            {needAccount ? '附上本机持仓诊断需要先选账户' : '请求只发往本机后端；模型只收到问题、代码和公开数据'}
          </span>
          <button
            data-testid="as-submit"
            onClick={submit}
            disabled={!canSend}
            className="flex items-center gap-1 px-3 py-1 rounded bg-sky-700 hover:bg-sky-600 text-white text-xs disabled:opacity-40"
          >
            <Send className="w-3.5 h-3.5" /> {pending ? '等待中' : '提问'}
          </button>
        </div>
      </div>
    </aside>
  );
};
