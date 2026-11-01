import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { holdingsApi, HoldingsError, type Account } from '../../api/holdings';
import type { ApiStatus } from './useApi';

// 本机账户列表 /api/v2/holdings/accounts 在 App 层只读一次，盘前（D1）/ 我的持仓 / 盘后复盘 / 研究助手共用（U14，Judge P4.3-F4 §8.4：
// 原来每页各读一次，开发模式下 StrictMode 再翻倍，进盘后复盘页就发 3 次）。
// - 第一个用到它的页面触发读取；读取中的请求共用（StrictMode 双挂载、几个页面同时要都不会重复发）；
// - 只有新建 / 修改 / 删除账户之后（持仓页）调用 reload() 才重新读，所有页面跟着更新；
// - 状态与 useApi 一致：404 → missing（后端没有持仓接口），其他错误 → error，不给兜底列表。
export interface AccountsState {
  endpoint: string;
  status: ApiStatus;
  data: Account[] | null;
  error: string | null;
}

interface AccountsCtx extends AccountsState {
  ensure: () => void;
  reload: () => Promise<Account[]>;
}

const ENDPOINT = `${holdingsApi.base}/accounts`;
const Ctx = createContext<AccountsCtx | null>(null);

export const AccountsProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [st, setSt] = useState<AccountsState>({ endpoint: ENDPOINT, status: 'idle', data: null, error: null });
  const inflight = useRef<Promise<Account[]> | null>(null);
  const started = useRef(false);

  const fetchList = useCallback((): Promise<Account[]> => {
    if (inflight.current) return inflight.current;
    setSt((s) => ({ ...s, status: 'loading', error: null }));
    const p = holdingsApi
      .accounts()
      .then((l) => {
        setSt({ endpoint: ENDPOINT, status: 'ok', data: l, error: null });
        return l;
      })
      .catch((e: unknown) => {
        const missing = e instanceof HoldingsError && e.status === 404;
        setSt({ endpoint: ENDPOINT, status: missing ? 'missing' : 'error', data: null, error: String((e as Error)?.message ?? e) });
        throw e;
      })
      .finally(() => {
        inflight.current = null;
      });
    inflight.current = p;
    return p;
  }, []);

  const ensure = useCallback(() => {
    if (started.current) return;
    started.current = true;
    fetchList().catch(() => undefined);
  }, [fetchList]);

  // 写操作之后：等正在进行的读取结束，再读一次最新列表（不能拿写之前发出的那次结果）
  const reload = useCallback(async (): Promise<Account[]> => {
    started.current = true;
    if (inflight.current) await inflight.current.catch(() => undefined);
    return fetchList();
  }, [fetchList]);

  const value = useMemo(() => ({ ...st, ensure, reload }), [st, ensure, reload]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
};

/** 共享的账户列表；enabled = false 时不触发读取（例如页面自己的接口还没确认存在）。 */
export function useAccounts(enabled = true): AccountsCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error('useAccounts 需要在 AccountsProvider 里使用（App 层）');
  const { ensure } = c;
  useEffect(() => {
    if (enabled) ensure();
  }, [enabled, ensure]);
  return c;
}
