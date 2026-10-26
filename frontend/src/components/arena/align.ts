// 同屏净值的对齐（纯函数，没有 import，单元测试直接用）：
// - 横轴是交易日（/run/{key} 的 nav.date，取前 10 位 YYYY-MM-DD）；只保留所有选中组合都有总资产的日子（共同区间）；
// - 每条曲线除以它在共同起点那天的总资产，所以共同起点 = 1（不同窗口 L / LE、不同资金档的组合可以放在一起看形状）；
// - 共同区间收益 = 共同终点总资产 / 共同起点总资产 − 1；某一天缺总资产（null）的那天不进共同区间。
// 没有任何共同交易日时返回 dates = []，并给出原因，不补数。

export interface NavLike {
  date: string;
  equity: number | null | undefined;
}

export interface Aligned {
  dates: string[];
  series: Record<string, (number | null)[]>; // key → 归一化净值（共同区间内，按 dates 对齐）
  commonStart: string | null;
  commonEnd: string | null;
  periodReturn: Record<string, number | null>; // key → 共同区间收益
  reason: string | null;
}

const ok = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v) && v > 0;

export function alignNav(input: { key: string; nav: NavLike[] }[]): Aligned {
  const empty = (reason: string): Aligned => ({ dates: [], series: {}, commonStart: null, commonEnd: null, periodReturn: {}, reason });
  if (!input.length) return empty('还没有选组合');
  const maps = input.map(({ key, nav }) => {
    const m = new Map<string, number>();
    for (const p of nav ?? []) if (p && typeof p.date === 'string' && ok(p.equity)) m.set(p.date.slice(0, 10), p.equity);
    return { key, m };
  });
  const bad = maps.filter((x) => x.m.size === 0).map((x) => x.key);
  if (bad.length) return empty(`这些组合没有可用的逐日总资产：${bad.join('、')}`);
  const dates = [...maps[0].m.keys()].filter((d) => maps.every((x) => x.m.has(d))).sort();
  if (!dates.length) return empty('选中的组合没有共同的交易日（窗口不重叠）');
  const series: Record<string, (number | null)[]> = {};
  const periodReturn: Record<string, number | null> = {};
  for (const { key, m } of maps) {
    const base = m.get(dates[0]) as number;
    series[key] = dates.map((d) => (m.get(d) as number) / base);
    periodReturn[key] = (m.get(dates[dates.length - 1]) as number) / base - 1;
  }
  return { dates, series, commonStart: dates[0], commonEnd: dates[dates.length - 1], periodReturn, reason: null };
}

/** run key（登记格式 {窗口}_{风格}_{退出}_n{N}_s{步长}_p{相位}_{资金}_{板块}）→ 字段；不符合格式返回 null */
export function parseRunKey(key: string): { window: string; style: string; exit: string; n: number; step: number; phase: number; aum: number; boards: string } | null {
  const m = /^(L|LE|W3|W6)_([A-Z]{2,8})_(X\d{1,2})_n(\d+)_s(\d+)_p(\d+)_(\d+)_([a-z+]+)$/.exec(key || '');
  if (!m) return null;
  return { window: m[1], style: m[2], exit: m[3], n: Number(m[4]), step: Number(m[5]), phase: Number(m[6]), aum: Number(m[7]), boards: m[8] };
}

/** 年化差等小数 → “±x.xxpp”（正数带 +，负数用 U+2212 “−”）；缺失或非有限数显示 “—” */
export const fmtPp = (v: unknown, digits = 2): string => {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—';
  const s = v > 0 ? '+' : v < 0 ? '−' : '';
  return `${s}${Math.abs(v * 100).toFixed(digits)}pp`;
};
