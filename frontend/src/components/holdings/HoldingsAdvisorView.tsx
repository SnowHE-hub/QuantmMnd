import React, { useEffect, useState } from 'react';
import { Briefcase, Lock } from 'lucide-react';
import { holdingsApi, type Account, type Diagnosis, type DiagnosisDetail, type HoldingsMeta, type Lot, type Txn, type Valuation } from '../../api/holdings';
import { DataProvenance } from '../v2/DataProvenance';
import { DASH } from '../v2/format';
import { useApi } from '../v2/useApi';
import { AccountBar } from './AccountBar';
import { CsvPanel } from './CsvPanel';
import { DiagnosisPanel } from './DiagnosisPanel';
import { LotForm, SellForm } from './EntryForms';
import { PositionsPanel } from './PositionsPanel';

// 我的持仓 · 持仓顾问台（F2）：账户（风格偏好）→ 持仓表（批次、成本、可卖、浮盈）→ 录入 / 修改 / 删除、CSV →
// 每只持仓的诊断与价位 → 换股配对。全部数字来自本机的 /api/v2/holdings/*；没有数据就显示 “—” 和原因。
// 持仓、成本、股数只在本机前端与本机后端之间传，不发给任何外部服务。
export const HoldingsAdvisorView: React.FC<{ selectedDate: string }> = ({ selectedDate }) => {
  const [version, setVersion] = useState(0);
  const [acctId, setAcctId] = useState<number | null>(null);
  const [editing, setEditing] = useState<Lot | null>(null);
  const [detailTicker, setDetailTicker] = useState<string | null>(null);
  const P = holdingsApi.paths;
  const date = selectedDate || undefined;

  const meta = useApi<HoldingsMeta>(P.meta, version);
  // 账户列表自己管（不用 useApi）：新建 / 删除之后要在同一步里拿到新列表并选中目标账户，避免先用旧列表选错账户
  const [list, setList] = useState<Account[]>([]);
  const [accErr, setAccErr] = useState<string | null>(null);
  const [accLoaded, setAccLoaded] = useState(false);
  const loadAccounts = async (select?: number | null) => {
    try {
      const l = await holdingsApi.accounts();
      setList(l);
      setAccErr(null);
      setAccLoaded(true);
      setAcctId((cur) => {
        const want = select !== undefined ? select : cur;
        return want !== null && l.some((a) => a.id === want) ? want : l.length ? l[0].id : null;
      });
    } catch (e) {
      setAccErr(String((e as Error)?.message ?? e));
    }
  };
  const metaOk = meta.status === 'ok' || !!meta.data;
  useEffect(() => {
    if (metaOk) loadAccounts();
  }, [metaOk]); // eslint-disable-line react-hooks/exhaustive-deps

  const val = useApi<Valuation>(acctId !== null && date ? P.valuation(acctId, date) : null, version);
  const lots = useApi<Lot[]>(acctId !== null ? P.lots(acctId) : null, version);
  const txns = useApi<Txn[]>(acctId !== null ? P.transactions(acctId) : null, version);
  const nPos = val.data?.positions.length ?? 0;
  const diag = useApi<Diagnosis>(acctId !== null && date && nPos > 0 ? P.diagnosis(acctId, date) : null, version);
  const detail = useApi<DiagnosisDetail>(acctId !== null && date && detailTicker ? P.diagnosisTicker(acctId, detailTicker, date) : null, version);

  const changed = (selectId?: number | null) => {
    setEditing(null);
    if (selectId !== undefined) {
      setDetailTicker(null);
      loadAccounts(selectId);
    }
    setVersion((v) => v + 1);
  };
  const selectAccount = (id: number | null) => {
    setAcctId(id);
    setEditing(null);
    setDetailTicker(null);
  };

  const unavailable = meta.status === 'missing' || meta.status === 'error';

  return (
    <div className="space-y-4" data-testid="holdings-view">
      <section className="bg-gradient-to-r from-slate-900 via-[#0c1220] to-slate-900 border border-slate-800 rounded-xl p-4">
        <div className="flex flex-wrap items-center gap-2">
          <Briefcase className="w-5 h-5 text-sky-400" />
          <h2 className="text-base font-bold text-white">我的持仓 · 持仓顾问台</h2>
          <span className="text-xs text-slate-400">
            估值与诊断截面 <span className="font-mono text-cyan-300" data-testid="hv-date">{selectedDate || DASH}</span>（顶部日期选择器；晚于截面日期的买卖流水不计入这次估值与诊断）
          </span>
        </div>
        <p className="mt-2 text-xs text-slate-400 leading-relaxed flex items-start gap-1.5">
          <Lock className="w-3.5 h-3.5 mt-0.5 text-emerald-400 shrink-0" />
          <span data-testid="hv-privacy">{meta.data?.privacy ?? '持仓数据只在本机读写。'}</span>
        </p>
        {meta.data && (
          <div className="mt-2 text-[11px] text-slate-400 flex flex-wrap gap-x-4" data-testid="hv-meta">
            <span>
              本机持仓库：<span className={meta.data.db_exists ? 'text-emerald-300' : 'text-amber-300'} data-testid="hv-meta-db">{meta.data.db_exists ? '已建' : '尚未创建'}</span>
              {meta.data.note ? `（${meta.data.note}）` : ''}
            </span>
            <span>
              卖出 / 调仓规则版本 <span className="font-mono text-slate-200">{meta.data.rules_version ?? DASH}</span>
            </span>
            <span>可选风格：{meta.data.styles.join(' / ') || DASH}</span>
          </div>
        )}
        {meta.status === 'loading' && !meta.data && <div className="mt-2 text-xs text-slate-400">读取持仓接口…</div>}
        {unavailable && (
          <div className="mt-2 text-xs text-amber-300" data-testid="hv-unavailable">
            正在服务的后端没有 V2 个人持仓接口（GET {meta.endpoint} → {meta.error}）。持仓账本与诊断只在挂载了 quantmind/v2/api/holdings.py
            的后端里有（V2 合并进 main 并部署之前，8780 上的生产服务没有这些路由）；开发时用 QM_API_TARGET 把前端代理指到 V2 后端。这里不显示任何示意数据。
          </div>
        )}
        <DataProvenance sources={[{ endpoint: meta.endpoint, asOf: null, asOfNote: '接口元信息，没有 as_of', status: meta.status, error: meta.error }]} />
      </section>

      {meta.data && (
        <>
          {accLoaded && <AccountBar meta={meta.data} accounts={list} acctId={acctId} onSelect={selectAccount} onChanged={changed} />}
          {accErr && <div className="text-xs text-rose-300">读取账户失败（GET /api/v2/holdings/accounts）：{accErr}</div>}
          {acctId !== null && (
            <>
              <PositionsPanel val={val} lots={lots} txns={txns} onEditLot={(l) => setEditing(l)} onChanged={() => changed()} />
              <div className="grid grid-cols-1 gap-3">
                <LotForm account={acctId} editing={editing} onDone={() => changed()} onCancelEdit={() => setEditing(null)} />
                <SellForm account={acctId} tickers={(val.data?.positions ?? []).map((p) => p.ticker)} onDone={() => changed()} />
              </div>
              <DiagnosisPanel diag={diag} hasPositions={nPos > 0} detailTicker={detailTicker} onDetail={setDetailTicker} detail={detail} />
              <CsvPanel account={acctId} kinds={meta.data.csv_kinds} onImported={() => changed()} />
            </>
          )}
        </>
      )}
    </div>
  );
};
