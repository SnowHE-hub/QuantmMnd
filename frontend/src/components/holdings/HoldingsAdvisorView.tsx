import React, { useEffect, useState } from 'react';
import { Briefcase, Lock } from 'lucide-react';
import { holdingsApi, type Account, type Diagnosis, type DiagnosisDetail, type HoldingsMeta, type Lot, type Txn, type Valuation } from '../../api/holdings';
import { DataProvenance } from '../v2/DataProvenance';
import { DASH } from '../v2/format';
import { useApi } from '../v2/useApi';
import { useAccounts } from '../v2/AccountsContext';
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
  // 账户列表来自 App 层共享的 AccountsContext（U14：全站只读一次）；新建 / 删除之后 reload() 拿到新列表，
  // 在同一步里选中目标账户，避免先用旧列表选错账户
  const metaOk = meta.status === 'ok' || !!meta.data;
  const accs = useAccounts(metaOk);
  const list: Account[] = accs.data ?? [];
  const accErr = accs.status === 'error' || accs.status === 'missing' ? accs.error : null;
  const accLoaded = accs.status === 'ok';
  const pick = (l: Account[], want: number | null) => (want !== null && l.some((a) => a.id === want) ? want : l.length ? l[0].id : null);
  useEffect(() => {
    if (accs.data) setAcctId((cur) => pick(accs.data ?? [], cur));
  }, [accs.data]);
  const loadAccounts = async (select?: number | null) => {
    try {
      const l = await accs.reload();
      setAcctId((cur) => pick(l, select !== undefined ? select : cur));
    } catch {
      /* 出错时 accs.status / accs.error 已记下，页面照样显示 */
    }
  };

  const valPath = acctId !== null && date ? P.valuation(acctId, date) : null;
  const val = useApi<Valuation>(valPath, version);
  const lots = useApi<Lot[]>(acctId !== null ? P.lots(acctId) : null, version);
  const txns = useApi<Txn[]>(acctId !== null ? P.transactions(acctId) : null, version);
  // 估值必须是当前账户 + 当前日期的（切日期 / 切账户的第一轮渲染里 val 还是旧的）：否则会按旧持仓多发一次 /diagnosis
  const valReady = valPath !== null && val.endpoint === `/api${valPath}` && val.data !== null;
  const nPos = valReady ? (val.data?.positions.length ?? 0) : 0;
  const diag = useApi<Diagnosis>(acctId !== null && date && valReady && nPos > 0 ? P.diagnosis(acctId, date) : null, version);
  const detail = useApi<DiagnosisDetail>(acctId !== null && date && valReady && detailTicker ? P.diagnosisTicker(acctId, detailTicker, date) : null, version);
  // 换日期：上一个日期打开的明细不再沿用（那只股票在新日期可能已经不持有）
  useEffect(() => {
    setDetailTicker(null);
  }, [date]);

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

  // /meta 404 = 正在服务的后端没有 V2 持仓接口；其他错误（5xx、网络）= 接口在但出错了，两种情况分开说明
  const noRoute = meta.status === 'missing' && !meta.data;
  const metaFailed = meta.status === 'error' && !meta.data;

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
        {metaFailed && (
          <div className="mt-2 text-xs text-rose-300" data-testid="hv-meta-error">
            V2 个人持仓接口出错（GET {meta.endpoint} → {meta.error}）：接口存在，但这次读取失败（后端报错或连接中断）。请查看后端日志后刷新；这里不显示任何示意数据。
          </div>
        )}
        {noRoute && (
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
