import React, { useEffect, useState } from 'react';
import { UserCog } from 'lucide-react';
import { BOARDS, HoldingsError, holdingsApi, type Account, type FieldError, type HoldingsMeta } from '../../api/holdings';
import { BOARD_CN, DASH, fmtYuan } from '../v2/format';
import { Field, FormMessages, btnDanger, btnGhost, btnPrimary, inputCls, numOrUndef } from './common';

interface Props {
  meta: HoldingsMeta;
  accounts: Account[];
  acctId: number | null;
  onSelect: (id: number | null) => void;
  onChanged: (selectId?: number | null) => void;
}

const BoardChecks: React.FC<{ value: string[]; onChange: (v: string[]) => void; prefix: string }> = ({ value, onChange, prefix }) => (
  <div className="flex flex-wrap gap-2">
    {BOARDS.map((b) => (
      <label key={b} className="inline-flex items-center gap-1 text-[11px] text-slate-300">
        <input
          type="checkbox"
          data-testid={`${prefix}-board-${b}`}
          checked={value.includes(b)}
          onChange={(e) => onChange(e.target.checked ? [...value, b] : value.filter((x) => x !== b))}
        />
        {BOARD_CN[b]}
      </label>
    ))}
  </div>
);

// 账户（风格偏好、本金、已开通板块）：新建 / 修改 / 删除。风格的可选值来自 /meta 的 styles，不写死。
export const AccountBar: React.FC<Props> = ({ meta, accounts, acctId, onSelect, onChanged }) => {
  const cur = accounts.find((a) => a.id === acctId) ?? null;
  const [mode, setMode] = useState<'none' | 'create' | 'edit'>(accounts.length ? 'none' : 'create');
  const [name, setName] = useState('');
  const [style, setStyle] = useState('');
  const [capital, setCapital] = useState('');
  const [boards, setBoards] = useState<string[]>([]);
  const [note, setNote] = useState('');
  const [errs, setErrs] = useState<FieldError[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const [confirmDel, setConfirmDel] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setConfirmDel(false);
    if (mode === 'edit' && cur) {
      setName(cur.name);
      setStyle(cur.style_preference);
      setCapital(cur.capital === null || cur.capital === undefined ? '' : String(cur.capital));
      setBoards(cur.boards ?? []);
      setNote(cur.note ?? '');
    }
  }, [mode, acctId]); // eslint-disable-line react-hooks/exhaustive-deps

  // （没有账户时只在第一次显示时自动打开“新建”表单；新建成功后列表要等一次刷新，不能因为那一刻列表还是空的又把表单打开）
  const reset = () => {
    setErrs([]);
    setErr(null);
  };

  const submit = async () => {
    reset();
    setOk(null);
    setBusy(true);
    try {
      const cap = numOrUndef(capital);
      if (mode === 'create') {
        const a = await holdingsApi.createAccount({
          name,
          style_preference: style,
          capital: cap === undefined ? null : (cap as number),
          ...(boards.length ? { boards } : {}),
          note: note || null,
        });
        setOk(`已新建账户 ${a.name}`);
        setMode('none');
        setName('');
        setCapital('');
        setBoards([]);
        setNote('');
        onChanged(a.id);
      } else if (mode === 'edit' && cur) {
        const a = await holdingsApi.updateAccount(cur.id, {
          name,
          style_preference: style,
          capital: cap === undefined ? null : (cap as number),
          boards,
          note: note || null,
        });
        setOk(`已保存账户 ${a.name}`);
        setMode('none');
        onChanged(a.id);
      }
    } catch (e) {
      if (e instanceof HoldingsError) {
        setErrs(e.errors);
        if (!e.errors.length) setErr(e.message);
      } else setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const del = async () => {
    if (!cur) return;
    reset();
    setBusy(true);
    try {
      const r = await holdingsApi.deleteAccount(cur.id);
      setOk(`已删除账户 ${cur.name}（连带批次 ${r.cascade?.lots ?? DASH} 条、流水 ${r.cascade?.transactions ?? DASH} 条、关注 ${r.cascade?.watchlist ?? DASH} 条）`);
      setConfirmDel(false);
      onChanged(null);
    } catch (e) {
      setErr(e instanceof HoldingsError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="bg-[#0c1220]/90 border border-slate-800 rounded-xl p-4 space-y-3" data-testid="hv-accounts">
      <div className="flex flex-wrap items-center gap-2">
        <UserCog className="w-4 h-4 text-sky-400" />
        <h3 className="text-sm font-bold text-white">账户与风格偏好</h3>
        {accounts.length > 0 && (
          <select
            className="ml-2 px-2 py-1 rounded bg-slate-950 border border-slate-700 text-xs text-slate-100"
            data-testid="hv-account-select"
            value={acctId ?? ''}
            onChange={(e) => onSelect(e.target.value ? Number(e.target.value) : null)}
          >
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}（{a.style_preference}）
              </option>
            ))}
          </select>
        )}
        <div className="ml-auto flex gap-1.5">
          <button className={btnGhost} data-testid="hv-account-new" onClick={() => { reset(); setMode(mode === 'create' ? 'none' : 'create'); }}>
            新建账户
          </button>
          {cur && (
            <button className={btnGhost} data-testid="hv-account-edit" onClick={() => { reset(); setMode(mode === 'edit' ? 'none' : 'edit'); }}>
              修改
            </button>
          )}
          {cur && !confirmDel && (
            <button className={btnDanger} data-testid="hv-account-delete" onClick={() => setConfirmDel(true)}>
              删除账户
            </button>
          )}
          {cur && confirmDel && (
            <button className={btnDanger} data-testid="hv-account-delete-confirm" disabled={busy} onClick={del}>
              确认删除（连带它的批次、流水、关注）
            </button>
          )}
        </div>
      </div>

      {cur && mode === 'none' && (
        <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-[11px]" data-testid="hv-account-info">
          <Info k="账户" v={cur.name} />
          <Info k="风格偏好" v={cur.style_preference} testid="hv-account-style" />
          <Info k="本金" v={fmtYuan(cur.capital)} testid="hv-account-capital" />
          <Info k="已开通板块" v={(cur.boards ?? []).map((b) => BOARD_CN[b] ?? b).join('、') || DASH} testid="hv-account-boards" />
          <Info k="备注" v={cur.note || DASH} />
        </div>
      )}
      {!accounts.length && mode !== 'create' && <div className="text-xs text-slate-400">本机持仓库里还没有账户。</div>}

      {mode !== 'none' && (
        <div className="p-3 rounded-lg border border-slate-700 bg-slate-950/50 space-y-2" data-testid="hv-account-form">
          <div className="text-xs font-semibold text-slate-200">{mode === 'create' ? '新建账户' : `修改账户 ${cur?.name ?? ''}`}</div>
          <div className="grid grid-cols-1 md:grid-cols-4 gap-2">
            <Field label="账户名" hint="不超过 64 字、不能是纯数字">
              <input className={inputCls} data-testid="hv-acc-name" value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
            <Field label="风格偏好">
              <select className={inputCls} data-testid="hv-acc-style" value={style} onChange={(e) => setStyle(e.target.value)}>
                <option value="">（请选择）</option>
                {meta.styles.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="本金（元）" hint="可不填">
              <input className={inputCls} data-testid="hv-acc-capital" inputMode="decimal" value={capital} onChange={(e) => setCapital(e.target.value)} />
            </Field>
            <Field label="备注">
              <input className={inputCls} data-testid="hv-acc-note" value={note} onChange={(e) => setNote(e.target.value)} />
            </Field>
          </div>
          <Field label="已开通板块" hint={mode === 'create' ? '不勾选时按后端默认值，建好后以接口返回为准' : undefined}>
            <BoardChecks value={boards} onChange={setBoards} prefix="hv-acc" />
          </Field>
          <div className="text-[10px] text-slate-500">
            风格偏好会改变卖出规则的参数（configs/v2/exits.yaml 的 styles；“共识”要求止损 / 止盈至少两条规则同时触发）。
          </div>
          <div className="flex gap-2">
            <button className={btnPrimary} data-testid="hv-acc-submit" disabled={busy} onClick={submit}>
              {mode === 'create' ? '新建' : '保存'}
            </button>
            <button className={btnGhost} onClick={() => { reset(); setMode('none'); }}>
              取消
            </button>
          </div>
        </div>
      )}
      <FormMessages errors={errs} error={err} ok={ok} testid="hv-account-msg" />
    </section>
  );
};

const Info: React.FC<{ k: string; v: string; testid?: string }> = ({ k, v, testid }) => (
  <div className="p-2 rounded bg-slate-950/60 border border-slate-800">
    <div className="text-[10px] text-slate-500">{k}</div>
    <div className="text-slate-100 mt-0.5 font-mono truncate" data-testid={testid}>
      {v}
    </div>
  </div>
);
