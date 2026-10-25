import React, { useState } from 'react';
import { FileSpreadsheet } from 'lucide-react';
import { HoldingsError, holdingsApi, type ImportResult } from '../../api/holdings';
import { fmtInt } from '../v2/format';
import { FormMessages, btnGhost, btnPrimary, inputCls } from './common';

const KIND_CN: Record<string, string> = { lots: '持仓批次', transactions: '流水（卖出 / 分红 / 调整）', watchlist: '关注 / 模拟持仓' };

// CSV 导入（整批校验：任一行出错整体回滚并给出行号）与导出。先“预览校验”（dry_run，不写入），
// 预览没有错误、而且之后没改过文本，才允许“确认导入”。
export const CsvPanel: React.FC<{ account: number; kinds: string[]; onImported: () => void }> = ({ account, kinds, onImported }) => {
  const [kind, setKind] = useState(kinds[0] ?? 'lots');
  const [text, setText] = useState('');
  const [preview, setPreview] = useState<{ text: string; kind: string; result: ImportResult } | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [err, setErr] = useState<HoldingsError | null>(null);
  const [exported, setExported] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (dry: boolean) => {
    setErr(null);
    setResult(null);
    setBusy(true);
    try {
      const r = await holdingsApi.importCsv(account, kind, text, dry);
      if (r.result) {
        setResult(r.result);
        if (dry) setPreview({ text, kind, result: r.result });
        else {
          setPreview(null);
          if (r.result.committed) onImported();
        }
      } else setErr(r.error);
    } finally {
      setBusy(false);
    }
  };

  const doExport = async () => {
    setErr(null);
    try {
      setExported(await holdingsApi.exportCsv(account, kind));
    } catch (e) {
      setErr(e instanceof HoldingsError ? e : new HoldingsError(0, String(e)));
    }
  };

  const canCommit = !!preview && preview.text === text && preview.kind === kind && preview.result.errors.length === 0 && preview.result.valid_rows > 0;

  return (
    <section className="bg-[#0c1220]/90 border border-slate-800 rounded-xl p-4 space-y-2" data-testid="hv-csv">
      <div className="flex flex-wrap items-center gap-2">
        <FileSpreadsheet className="w-4 h-4 text-emerald-400" />
        <h3 className="text-sm font-bold text-white">CSV 导入 / 导出</h3>
        <select className="px-2 py-1 rounded bg-slate-950 border border-slate-700 text-xs text-slate-100" data-testid="hv-csv-kind" value={kind} onChange={(e) => setKind(e.target.value)}>
          {kinds.map((k) => (
            <option key={k} value={k}>
              {KIND_CN[k] ?? k}
            </option>
          ))}
        </select>
        <button className={btnGhost} data-testid="hv-csv-export" onClick={doExport}>
          导出当前账户
        </button>
      </div>
      <div className="text-[10px] text-slate-500">
        第一行是表头。持仓批次至少要有 ticker、buy_date、shares、price 列（可选 fees、origin、rationale、tags、note）；流水至少要有 ticker、type、trade_date。
      </div>
      <textarea
        className={`${inputCls} h-28`}
        data-testid="hv-csv-text"
        placeholder="ticker,buy_date,shares,price,fees"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <div className="flex gap-2">
        <button className={btnGhost} data-testid="hv-csv-dryrun" disabled={busy || !text.trim()} onClick={() => run(true)}>
          预览校验（不写入）
        </button>
        <button className={btnPrimary} data-testid="hv-csv-commit" disabled={busy || !canCommit} onClick={() => run(false)}>
          确认导入
        </button>
        {!canCommit && preview && <span className="text-[10px] text-slate-500 self-center">预览有错误或文本已改动，需重新预览</span>}
      </div>
      {result && (
        <div className="text-[11px] text-slate-300" data-testid="hv-csv-result" data-dry={String(result.dry_run)} data-committed={String(result.committed)}>
          {result.dry_run ? '预览' : '导入'}：共 <span data-testid="hv-csv-rows">{fmtInt(result.rows)}</span> 行，校验通过{' '}
          <span data-testid="hv-csv-valid">{fmtInt(result.valid_rows)}</span> 行，错误 <span data-testid="hv-csv-nerr">{fmtInt(result.errors.length)}</span> 处，写入{' '}
          <span data-testid="hv-csv-imported">{fmtInt(result.imported)}</span> 行
          {result.dry_run ? '（预览不写入）' : result.committed ? '' : '（有错误，整批回滚，什么都没写入）'}。
        </div>
      )}
      <FormMessages errors={result?.errors ?? err?.errors} error={err && !err.errors.length ? err.message : null} testid="hv-csv-msg" />
      {exported !== null && (
        <div>
          <div className="text-[10px] text-slate-500">导出内容（可复制保存为 .csv）：</div>
          <textarea readOnly className={`${inputCls} h-24`} data-testid="hv-csv-exported" value={exported} />
        </div>
      )}
    </section>
  );
};
