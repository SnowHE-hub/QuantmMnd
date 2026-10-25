import React, { useEffect, useState } from 'react';
import { HoldingsError, holdingsApi, type FieldError, type Lot } from '../../api/holdings';
import { Field, FormMessages, btnGhost, btnPrimary, inputCls, numOrUndef } from './common';

// 录入 / 修改持仓批次、记录卖出。校验全部在后端（代码与代码表、申报单位、交易日、价格、T+1 与超卖），
// 422 时一次列出全部错误；成功时显示后端的提示（例如价格不在当天最低～最高之间、没填费用按 0 记）。
const useMsgs = () => {
  const [errors, setErrors] = useState<FieldError[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [ok, setOk] = useState<string | null>(null);
  const clear = () => {
    setErrors([]);
    setError(null);
    setWarnings([]);
    setOk(null);
  };
  const fail = (e: unknown) => {
    if (e instanceof HoldingsError) {
      setErrors(e.errors);
      if (!e.errors.length) setError(e.message);
    } else setError(String(e));
  };
  return { errors, error, warnings, ok, clear, fail, setWarnings, setOk };
};

export const LotForm: React.FC<{ account: number; editing: Lot | null; onDone: () => void; onCancelEdit: () => void }> = ({
  account,
  editing,
  onDone,
  onCancelEdit,
}) => {
  const [ticker, setTicker] = useState('');
  const [date, setDate] = useState('');
  const [shares, setShares] = useState('');
  const [price, setPrice] = useState('');
  const [fees, setFees] = useState('');
  const [rationale, setRationale] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const m = useMsgs();

  useEffect(() => {
    m.clear();
    if (editing) {
      setTicker(editing.ticker);
      setDate(editing.buy_date);
      setShares(String(editing.shares));
      setPrice(String(editing.price));
      setFees(String(editing.fees));
      setRationale(editing.rationale ?? '');
      setNote(editing.note ?? '');
    }
  }, [editing?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async () => {
    m.clear();
    setBusy(true);
    try {
      const body = { buy_date: date, shares: numOrUndef(shares), price: numOrUndef(price), fees: numOrUndef(fees) ?? null, rationale: rationale || null, note: note || null };
      const r = editing ? await holdingsApi.updateLot(editing.id, body) : await holdingsApi.addLot(account, { ticker: ticker.trim().toUpperCase(), ...body });
      m.setWarnings(r.warnings ?? []);
      m.setOk(editing ? `已修改批次 #${r.id}（${r.ticker}）` : `已录入批次 #${r.id}（${r.ticker} ${r.buy_date}）`);
      if (!editing) {
        setTicker('');
        setShares('');
        setPrice('');
        setFees('');
        setRationale('');
        setNote('');
      }
      onDone();
    } catch (e) {
      m.fail(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="p-3 rounded-lg border border-slate-700 bg-slate-950/50 space-y-2" data-testid="hv-lot-form" data-mode={editing ? 'edit' : 'add'}>
      <div className="text-xs font-semibold text-slate-200">{editing ? `修改批次 #${editing.id}（${editing.ticker}，代码不能改；要改代码请删除后重新录入）` : '录入一笔买入（持仓批次）'}</div>
      <div className="grid grid-cols-2 md:grid-cols-7 gap-2">
        <Field label="代码" hint="如 600000.SH">
          <input className={inputCls} data-testid="hv-lot-ticker" value={ticker} disabled={!!editing} onChange={(e) => setTicker(e.target.value)} />
        </Field>
        <Field label="买入日期" hint="YYYY-MM-DD">
          <input className={inputCls} data-testid="hv-lot-date" value={date} onChange={(e) => setDate(e.target.value)} />
        </Field>
        <Field label="股数">
          <input className={inputCls} data-testid="hv-lot-shares" inputMode="numeric" value={shares} onChange={(e) => setShares(e.target.value)} />
        </Field>
        <Field label="成交价（元）">
          <input className={inputCls} data-testid="hv-lot-price" inputMode="decimal" value={price} onChange={(e) => setPrice(e.target.value)} />
        </Field>
        <Field label="费用（元）" hint="不填按 0 记">
          <input className={inputCls} data-testid="hv-lot-fees" inputMode="decimal" value={fees} onChange={(e) => setFees(e.target.value)} />
        </Field>
        <Field label="买入逻辑">
          <input className={inputCls} data-testid="hv-lot-rationale" value={rationale} onChange={(e) => setRationale(e.target.value)} />
        </Field>
        <Field label="备注">
          <input className={inputCls} data-testid="hv-lot-note" value={note} onChange={(e) => setNote(e.target.value)} />
        </Field>
      </div>
      <div className="flex gap-2">
        <button className={btnPrimary} data-testid="hv-lot-submit" disabled={busy} onClick={submit}>
          {editing ? '保存修改' : '录入'}
        </button>
        {editing && (
          <button className={btnGhost} data-testid="hv-lot-cancel" onClick={onCancelEdit}>
            取消修改
          </button>
        )}
      </div>
      <FormMessages errors={m.errors} error={m.error} warnings={m.warnings} ok={m.ok} testid="hv-lot-msg" />
    </div>
  );
};

export const SellForm: React.FC<{ account: number; tickers: string[]; onDone: () => void }> = ({ account, tickers, onDone }) => {
  const [ticker, setTicker] = useState('');
  const [date, setDate] = useState('');
  const [shares, setShares] = useState('');
  const [price, setPrice] = useState('');
  const [fees, setFees] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const m = useMsgs();

  const submit = async () => {
    m.clear();
    setBusy(true);
    try {
      const r = await holdingsApi.addSell(account, {
        ticker: ticker.trim().toUpperCase(),
        trade_date: date,
        shares: numOrUndef(shares) ?? '',
        price: numOrUndef(price) ?? '',
        fees: numOrUndef(fees) ?? null,
        note: note || null,
      });
      m.setWarnings(r.warnings ?? []);
      m.setOk(`已记录卖出 #${r.id}（${r.ticker} ${r.trade_date}）`);
      setShares('');
      setPrice('');
      setFees('');
      setNote('');
      onDone();
    } catch (e) {
      m.fail(e);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="p-3 rounded-lg border border-slate-700 bg-slate-950/50 space-y-2" data-testid="hv-sell-form">
      <div className="text-xs font-semibold text-slate-200">记录一笔卖出（T+1：当天买入的不能当天卖；部分卖出按申报单位）</div>
      <div className="grid grid-cols-2 md:grid-cols-6 gap-2">
        <Field label="代码">
          <input className={inputCls} data-testid="hv-sell-ticker" list="hv-sell-tickers" value={ticker} onChange={(e) => setTicker(e.target.value)} />
          <datalist id="hv-sell-tickers">
            {tickers.map((t) => (
              <option key={t} value={t} />
            ))}
          </datalist>
        </Field>
        <Field label="成交日期" hint="YYYY-MM-DD">
          <input className={inputCls} data-testid="hv-sell-date" value={date} onChange={(e) => setDate(e.target.value)} />
        </Field>
        <Field label="股数">
          <input className={inputCls} data-testid="hv-sell-shares" inputMode="numeric" value={shares} onChange={(e) => setShares(e.target.value)} />
        </Field>
        <Field label="成交价（元）">
          <input className={inputCls} data-testid="hv-sell-price" inputMode="decimal" value={price} onChange={(e) => setPrice(e.target.value)} />
        </Field>
        <Field label="费用（元）" hint="佣金 + 印花税等，不填按 0 记">
          <input className={inputCls} data-testid="hv-sell-fees" inputMode="decimal" value={fees} onChange={(e) => setFees(e.target.value)} />
        </Field>
        <Field label="备注">
          <input className={inputCls} data-testid="hv-sell-note" value={note} onChange={(e) => setNote(e.target.value)} />
        </Field>
      </div>
      <button className={btnPrimary} data-testid="hv-sell-submit" disabled={busy} onClick={submit}>
        记录卖出
      </button>
      <FormMessages errors={m.errors} error={m.error} warnings={m.warnings} ok={m.ok} testid="hv-sell-msg" />
    </div>
  );
};
