import { useEffect, useState } from 'react';

// 带“出处”的取数钩子：每个面板都知道自己读的是哪个接口、什么状态。
// 404 记为 missing（某一天没有这一步的产物），其他错误记为 error；都不给兜底值。
export type ApiStatus = 'idle' | 'loading' | 'ok' | 'missing' | 'error';

export interface ApiState<T> {
  endpoint: string | null; // 完整路径，例如 /api/market/2026-10-23
  status: ApiStatus;
  data: T | null;
  error: string | null;
  // 同一个接口重新读取（version 变了）期间为 true：data 还是上一次读取的结果，页面要标“更新中”
  refreshing: boolean;
}

// version：调用方在写操作之后加 1，强制重新读取同一个接口（例如持仓页录入之后刷新估值）
// headers：可选的请求头（例如盘前计划的本金 X-QM-Capital：个人数据不放进 URL）；值变了会重新读取
export function useApi<T>(path: string | null, version = 0, headers: Record<string, string> | null = null): ApiState<T> {
  const endpoint = path ? `/api${path}` : null;
  const hdrKey = headers ? JSON.stringify(headers) : '';
  const [state, setState] = useState<ApiState<T>>({ endpoint, status: path ? 'loading' : 'idle', data: null, error: null, refreshing: false });

  useEffect(() => {
    if (!endpoint) {
      setState({ endpoint: null, status: 'idle', data: null, error: null, refreshing: false });
      return;
    }
    let alive = true;
    // 同一个接口重新读取（version 变了）时先保留旧数据，避免表格闪一下，并标 refreshing（页面显示“更新中”）；换了接口就清空
    setState((s) => {
      const keep = s.endpoint === endpoint ? s.data : null;
      return { endpoint, status: 'loading', data: keep, error: null, refreshing: keep !== null };
    });
    fetch(endpoint, hdrKey ? { headers: JSON.parse(hdrKey) as Record<string, string> } : undefined)
      .then(async (r) => {
        if (!alive) return;
        if (r.ok) {
          const data = (await r.json()) as T;
          if (alive) setState({ endpoint, status: 'ok', data, error: null, refreshing: false });
          return;
        }
        let detail = `${r.status} ${r.statusText}`;
        try {
          const j = await r.json();
          if (j?.detail) detail = `${r.status}：${typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)}`;
        } catch {
          /* 不是 JSON，用状态行 */
        }
        if (alive) setState({ endpoint, status: r.status === 404 ? 'missing' : 'error', data: null, error: detail, refreshing: false });
      })
      .catch((e) => alive && setState({ endpoint, status: 'error', data: null, error: String(e?.message || e), refreshing: false }));
    return () => {
      alive = false;
    };
  }, [endpoint, version, hdrKey]);

  return state;
}
