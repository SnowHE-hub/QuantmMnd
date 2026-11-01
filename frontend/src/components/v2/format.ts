// V2 页面共用的格式化：缺数据一律显示 “—”，不做任何兜底数字。A 股配色：红涨绿跌。
export const DASH = '—';

export const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

/** 普通数字，固定小数位，千分位。 */
export const fmtNum = (v: unknown, digits = 2): string =>
  isNum(v) ? v.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits }) : DASH;

/** 整数（股数、只数），千分位。 */
export const fmtInt = (v: unknown): string => (isNum(v) ? Math.round(v).toLocaleString('zh-CN') : DASH);

/** 小数 → 百分比。signed：正数带 +，负数用 “−”（U+2212）。 */
export const fmtPct = (v: unknown, digits = 2, signed = true): string => {
  if (!isNum(v)) return DASH;
  const s = signed ? (v > 0 ? '+' : v < 0 ? '−' : '') : v < 0 ? '−' : '';
  return `${s}${Math.abs(v * 100).toFixed(digits)}%`;
};

/** 人民币金额。 */
export const fmtYuan = (v: unknown, digits = 0): string =>
  isNum(v) ? `${v < 0 ? '−' : ''}¥${Math.abs(v).toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })}` : DASH;

/** 资金档名称：按接口返回的 aum 生成（不写死“10 万 / 100 万 / 1000 万”）。 */
export const fmtAum = (aum: unknown): string => {
  if (!isNum(aum)) return DASH;
  if (aum >= 1e8) return `${(aum / 1e8).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} 亿元`;
  if (aum >= 1e4) return `${(aum / 1e4).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} 万元`;
  return `${aum.toLocaleString('zh-CN')} 元`;
};

/** 涨跌配色（红涨绿跌）；缺数据或为 0 用中性色。 */
export const toneCls = (v: unknown): string => (!isNum(v) || v === 0 ? 'text-slate-200' : v > 0 ? 'text-rose-400' : 'text-emerald-400');

/** 上涨家数占比的配色规则（盘前横幅与工作台晴雨表共用）：占比本身不是涨跌幅，按“是否过半”着色。 */
export const BREADTH_RULE = '过半上涨为红、过半下跌为绿、恰好一半为中性';
export const breadthTone = (upShare: unknown): string => (isNum(upShare) ? toneCls(upShare - 0.5) : toneCls(null));

/** 404 的说明文字：useApi 给的错误常是“404：Not Found”或“404 Not Found”，面板文案里已经写了“接口返回 404”，
 *  这里去掉重复的状态码和没有信息量的 Not Found，只留后端给的原因（U14，F4 Judge §8.5）。 */
export const notFoundDetail = (error: string | null | undefined): string => {
  const s = String(error ?? '').replace(/^404\s*[：:]?\s*/, '').trim();
  return /^(Not Found)?$/i.test(s) ? '' : s;
};

export const BOARD_CN: Record<string, string> = { MAIN: '主板', CHINEXT: '创业板', STAR: '科创板', BSE: '北交所' };

/** YYYY-MM-DD 加减 n 个自然日（按 UTC 算，不受本地时区影响）；输入不合法返回空串。用于由所选截面推出 K 线窗口。 */
export const shiftDays = (d: string, n: number): string => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(d || '')) return '';
  const t = new Date(`${d}T00:00:00Z`);
  if (Number.isNaN(t.getTime())) return '';
  t.setUTCDate(t.getUTCDate() + n);
  return t.toISOString().slice(0, 10);
};
