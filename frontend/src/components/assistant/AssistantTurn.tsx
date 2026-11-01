import React from 'react';
import {
  AskBody,
  AskError,
  AskResponse,
  BadgeKind,
  ClaimRow,
  EvidenceVersions,
  RESPONSE_STATUS_CN,
  claimBadge,
  toolTrace,
} from '../../api/assistant';

// 被更正 / 取代或 as_of 时还不可考的证据（后端 evidence_versions，U14）：只显示编号、公告日、取代它的编号与原因，没有数值
const VersionsBlock: React.FC<{ v: EvidenceVersions | null | undefined }> = ({ v }) => {
  const sup = v?.superseded ?? [];
  const wh = v?.withheld ?? [];
  if (!v) return <div data-testid="as-versions" data-state="absent" className="text-[11px] text-slate-500">后端没有给出证据版本摘要（evidence_versions）</div>;
  if (sup.length === 0 && wh.length === 0) return <div data-testid="as-versions" data-state="empty" className="text-[11px] text-slate-500">这次的工具结果里没有被取代或不可考的证据</div>;
  const rows: [string, string, typeof sup][] = [['superseded', '被更正 / 取代（只给了现值）', sup], ['withheld', 'as_of 时还没有已生效版本（没有给数值）', wh]];
  return (
    <div data-testid="as-versions" data-state="ok" className="rounded-lg border border-slate-800 p-2 text-[11px] space-y-1">
      {rows.filter(([, , xs]) => xs.length > 0).map(([kind, title, xs]) => (
        <div key={kind}>
          <div className="text-slate-400">{title}（{xs.length} 条）</div>
          <ul className="font-mono text-slate-300 space-y-0.5">
            {xs.map((x) => (
              <li key={x.id} data-testid="as-version-row" data-kind={kind} data-id={x.id} className="break-all">
                {x.id} <span className="text-slate-500">公告日</span> {x.ann_date ?? DASH}
                {kind === 'superseded' && <> <span className="text-slate-500">→ 取代它的</span> {x.superseded_by ?? DASH}</>}
                <span className="text-slate-500"> · {x.reason ?? DASH}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}
      {v.note && <div className="text-slate-500">{v.note}</div>}
    </div>
  );
};
import { DASH, fmtNum, isNum, toneCls } from '../v2/format';

// 一轮问答的展示：问题与实际发出的请求、工具调用轨迹（名称 + as_of）、每条声明的核验徽章、被删的声明与句子、
// 本机持仓段落（后端返回什么就显示什么）、本次费用。所有数字、说明文字都来自接口，没有就显示 “—”。

export interface Turn {
  id: number;
  body: AskBody; // 实际发出的请求体（页面上照样列出，便于核对没有带入持仓）
  pending: boolean;
  response: AskResponse | null;
  error: AskError | null;
}

const BADGE_CLS: Record<BadgeKind, string> = {
  // 核验徽章不用红 / 绿（红绿留给涨跌）
  verified: 'bg-sky-950/70 text-sky-300 border-sky-700',
  binding_mismatch: 'bg-amber-950/70 text-amber-300 border-amber-600',
  removed: 'bg-slate-800 text-slate-300 border-slate-600',
};

/** 原值照样显示（千分位、最多 6 位小数，负号用 “−”）；缺失为 “—”。 */
export const fmtRaw = (v: unknown): string =>
  isNum(v) ? `${v < 0 ? '−' : ''}${Math.abs(v).toLocaleString('zh-CN', { maximumFractionDigits: 6 })}` : DASH;

/** 带方向的数（计算类：差额 / 增速；或单位是 %）按红涨绿跌着色，其余（营收、利润这类水平值）中性。 */
const valueTone = (c: ClaimRow): string => (c.claim_type === 'computed' || /%/.test(c.unit ?? '') ? toneCls(c.value) : 'text-slate-200');

const ClaimItem: React.FC<{ c: ClaimRow; removed?: boolean }> = ({ c, removed }) => {
  const b = claimBadge(c);
  return (
    <li
      data-testid={removed ? 'as-removed-item' : 'as-claim'}
      data-status={c.status}
      data-badge={b.kind}
      data-local-id={c.local_id ?? ''}
      data-claim-type={c.claim_type}
      className="rounded-lg border border-slate-800 bg-slate-950/60 p-2 space-y-1"
    >
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <span data-testid="as-badge" data-kind={b.kind} className={`px-1.5 py-0.5 rounded border font-mono ${BADGE_CLS[b.kind]}`}>
          {b.label}
        </span>
        <span className="text-slate-500 font-mono">{c.local_id ?? (c.claim_type === 'answer_sentence' ? '回答句子' : DASH)}</span>
        {c.claim_type !== 'answer_sentence' && <span className="text-slate-500">{c.claim_type}</span>}
      </div>
      <div data-testid="as-claim-text" className={`text-xs ${removed ? 'text-slate-400' : 'text-slate-100'}`}>
        {c.text}
      </div>
      {c.claim_type !== 'answer_sentence' && (
        <div className="text-[11px] text-slate-400">
          声明数值 <span data-testid="as-claim-value" className={`font-mono ${valueTone(c)}`}>{fmtRaw(c.value)}</span>
          <span className="ml-1">{c.unit ?? ''}</span>
          {(c.evidence_ids ?? []).length > 0 && (
            <span className="ml-2 font-mono text-slate-500 break-all" data-testid="as-claim-evidence">
              证据 {(c.evidence_ids ?? []).join('，')}
            </span>
          )}
        </div>
      )}
      {(c.binding ?? []).length > 0 && (
        <table className="w-full text-[10px] font-mono text-slate-400" data-testid="as-binding">
          <tbody>
            {(c.binding ?? []).map((r, i) => (
              <tr key={i} data-testid="as-binding-row">
                <td className="pr-1 text-slate-200">{r.text}</td>
                <td className="pr-1">{r.item_text ?? DASH} → {r.fields.join('/') || DASH}</td>
                <td className="pr-1">{r.subject.join('/') || DASH}</td>
                <td className="pr-1">{r.period_text ?? DASH} → {r.period.join('/') || DASH}</td>
                <td>{r.unit ?? DASH}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {c.notes.length > 0 && (
        <ul className="text-[11px] text-amber-200/90 list-disc pl-4" data-testid="as-claim-notes">
          {c.notes.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      )}
    </li>
  );
};

const RequestLine: React.FC<{ body: AskBody }> = ({ body }) => (
  <div className="text-[10px] text-slate-500 font-mono" data-testid="as-sent">
    发出：tickers [{body.tickers.join(', ')}] · as_of {body.as_of ?? '后端默认（今天，非交易日回退）'} · 本机持仓诊断 {body.include_holdings ? '附上' : '不附'}
  </div>
);

const ErrorBlock: React.FC<{ e: AskError }> = ({ e }) => (
  <div data-testid="as-error" data-kind={e.kind} data-status-code={e.status} className="rounded-lg border border-amber-700/70 bg-amber-950/40 p-2 text-xs space-y-1">
    <div data-testid="as-error-title" className="font-semibold text-amber-200">{e.title}</div>
    <ul className="list-disc pl-4 text-amber-100/90">
      {e.messages.map((m, i) => (
        <li key={i} data-testid="as-error-msg">{m}</li>
      ))}
    </ul>
  </div>
);

export const AssistantTurn: React.FC<{ t: Turn }> = ({ t }) => {
  const r = t.response;
  const steps = r ? toolTrace(r) : [];
  return (
    <div data-testid="as-turn" data-turn-id={t.id} className="space-y-2 border-b border-slate-800 pb-3">
      <div className="rounded-lg bg-slate-800/60 px-2.5 py-1.5 text-sm text-slate-100 whitespace-pre-wrap" data-testid="as-question">
        {t.body.question}
      </div>
      <RequestLine body={t.body} />
      {t.pending && <div className="text-xs text-slate-400" data-testid="as-pending">等待本机后端返回…</div>}
      {t.error && <ErrorBlock e={t.error} />}
      {r && (
        <div className="space-y-2" data-testid="as-response" data-request-id={r.request_id}>
          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            <span data-testid="as-status" data-status={r.status} className={`px-1.5 py-0.5 rounded border ${r.status === 'ok' ? 'border-sky-700 text-sky-300' : 'border-amber-600 text-amber-300'}`}>
              {RESPONSE_STATUS_CN[r.status] ?? r.status}
            </span>
            <span className="text-slate-400">as_of <span data-testid="as-asof" className="font-mono text-slate-200">{r.as_of}</span></span>
            <span className="text-slate-500 font-mono">{r.model} · {r.config_version ?? DASH} · {fmtNum(r.latency_s, 3)} s</span>
          </div>
          {r.error && <div data-testid="as-status-error" className="text-xs text-amber-200">{r.error}</div>}

          <div data-testid="as-answer" className="text-sm text-slate-100 whitespace-pre-wrap leading-relaxed">
            {r.answer || <span className="text-slate-500">（没有通过核对的回答正文）</span>}
          </div>

          <div data-testid="as-tools" className="rounded-lg border border-slate-800 p-2">
            <div className="text-[11px] text-slate-400 mb-1">工具调用轨迹（{steps.length} 次；每个工具都按本次 as_of 取数）</div>
            {steps.length === 0 ? (
              <div className="text-[11px] text-slate-500">这次没有调用工具</div>
            ) : (
              <ol className="text-[11px] font-mono space-y-0.5">
                {steps.map((s) => (
                  <li key={s.seq} data-testid="as-tool" data-name={s.name} data-asof={s.as_of} className="text-slate-300">
                    #{s.seq} {s.name} <span className="text-slate-500">as_of</span> {s.as_of}
                  </li>
                ))}
              </ol>
            )}
          </div>

          <div data-testid="as-verif" className="text-[11px] text-slate-400">
            声明 <span data-testid="as-n-claims" className="text-slate-200">{r.verification?.n_claims ?? DASH}</span> 条，通过{' '}
            <span data-testid="as-n-passed" className="text-slate-200">{r.verification?.n_passed ?? DASH}</span>、没通过{' '}
            <span data-testid="as-n-failed" className="text-slate-200">{r.verification?.n_failed ?? DASH}</span>；回答里删掉的句子{' '}
            <span data-testid="as-n-sent-removed" className="text-slate-200">{r.verification?.n_answer_sentences_removed ?? DASH}</span> 句
            <div className="text-slate-500">{r.verification?.verifier ?? ''}</div>
          </div>

          {r.claims.length > 0 && (
            <ul className="space-y-1.5" data-testid="as-claims">
              {r.claims.map((c, i) => (
                <ClaimItem key={`${c.local_id}-${i}`} c={c} />
              ))}
            </ul>
          )}
          {r.removed.length > 0 && (
            <div>
              <div className="text-[11px] text-slate-400 mb-1">没通过核对、已从回答里删掉的（{r.removed.length} 条）</div>
              <ul className="space-y-1.5" data-testid="as-removed">
                {r.removed.map((c, i) => (
                  <ClaimItem key={`${c.local_id}-${i}`} c={c} removed />
                ))}
              </ul>
            </div>
          )}

          <VersionsBlock v={r.evidence_versions} />

          {r.local_sections.map((s, i) => (
            <div key={i} data-testid="as-local-section" data-status={s.status} data-kind={s.kind} className="rounded-lg border border-indigo-800/70 bg-indigo-950/30 p-2">
              <div className="text-[11px] text-indigo-300 mb-1">
                本机段落（{s.kind}{s.local_only ? '，只在本机生成，没有发给模型' : ''}；状态 {s.status}）
              </div>
              <div data-testid="as-local-text" className="text-xs text-slate-200 whitespace-pre-wrap">{s.text}</div>
            </div>
          ))}

          <div data-testid="as-cost" className="text-[11px] text-slate-400">
            本次估算费用 <span data-testid="as-cost-rmb" className="font-mono text-slate-200">{isNum(r.cost_rmb) ? `¥${fmtRaw(r.cost_rmb)}` : DASH}</span>
            {r.budget && (
              <>
                {' '}· 今日（北京 {r.budget.date_bj}）已用 <span data-testid="as-cost-spent" className="font-mono">¥{fmtRaw(r.budget.spent_rmb)}</span> / 上限 ¥{fmtRaw(r.budget.daily_rmb)}
              </>
            )}
          </div>
          <div className="text-[10px] text-slate-500">{r.disclaimer}</div>
        </div>
      )}
    </div>
  );
};
