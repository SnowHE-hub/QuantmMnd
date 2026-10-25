// 正式日报委托的“可执行性”标签（盘前作战室、工作台委托表、导出日报共用），语义与后端 quantmind/line_a/formal.py 一致：
// - ref_close 缺失（参考价 NaN / null）：股数无法估算；est_shares = 0 时这一笔不会下单，清仓卖单（sell_all）股数照常；
// - 有参考价、买单 est_shares = 0：按当前资金买不起一个最小申报单位，正式规则跳过、现金保留（formal.py 日报里的“买不起、跳过”）；
// - 有参考价、卖单 est_shares = 0：要减的金额不足一个申报单位，执行时按 below_one_lot 拒单，即不卖出。
// 不导入其他模块（离线单元测试直接用 Node 导入这个文件）。

export type ExecKind = 'ok' | 'unaffordable' | 'below_lot' | 'no_ref_skip' | 'no_ref';

export interface OrderLike {
  side: 'buy' | 'sell' | string;
  est_shares?: number | null;
  ref_close?: number | null;
}

const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

export const execKind = (o: OrderLike): ExecKind => {
  const zero = !finite(o.est_shares) || o.est_shares === 0;
  if (!finite(o.ref_close)) return zero ? 'no_ref_skip' : 'no_ref';
  if (zero) return o.side === 'sell' ? 'below_lot' : 'unaffordable';
  return 'ok';
};

export const EXEC_LABEL: Record<ExecKind, { text: string; title: string; warn: boolean }> = {
  ok: { text: '可执行', title: '下一交易日开盘按规则成交（以实际成交为准）', warn: false },
  unaffordable: { text: '买不起，跳过', title: '有参考价、est_shares = 0：按当前资金买不起一个最小申报单位，正式规则跳过、现金保留', warn: true },
  below_lot: { text: '不足一手，不卖出', title: '有参考价、卖单 est_shares = 0：要减的金额不足一个申报单位，执行时拒单（below_one_lot），不卖出', warn: true },
  no_ref_skip: { text: '无参考价，跳过', title: 'ref_close 缺失：没有参考价，无法估算股数（est_shares = 0、est_value 为空），这一笔不会下单', warn: true },
  no_ref: { text: '无参考价（金额无法估算）', title: 'ref_close 缺失：股数来自清仓卖单的持有股数，金额无法估算；开盘按规则卖出', warn: true },
};
