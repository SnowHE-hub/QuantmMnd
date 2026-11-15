// 动作代号的中文写法（C11.1，Judge C11 的 B-2）。
// 后端的研究卡片、个股详情、大脑标记里，action 是英文代号（buy、sell、caution……），
// 后端自己拼标题时用的是同一张表（integration df2ff1b，quantmind/v2/mobile_export/build.py 的 ACTION_CN）。
// 手机按结构化字段自己拼"名称（代码.后缀） · 动作"，所以要有同一张表；表里没有的代号原样显示，不猜。

export const ACTION_CN: Record<string, string> = {
  buy: '买入',
  sell: '卖出',
  avoid_new_buy: '回避新买入',
  review_holding: '复核持仓',
  caution: '留意风险',
  candidate: '候选',
}

/** 动作代号的中文；没有代号是 null，不认识的代号原样返回 */
export function actionText(code: string | null | undefined): string | null {
  if (code === null || code === undefined || code === '') return null
  return Object.prototype.hasOwnProperty.call(ACTION_CN, code) ? ACTION_CN[code] : code
}

const TICKER = /^[0-9]{6}\.(SH|SZ|BJ)$/
/** 后端 df2ff1b 拼的决策日志标题："代码 名称 · 动作"（build.py 第 794 行）。只在拿不到结构化字段时用来补缺 */
const BACKEND_TITLE = /^([0-9]{6}\.(?:SH|SZ|BJ)) (.+) · (.*)$/

/** 决策日志一条记录里能拿到的结构化字段（后端以后可能直接给 ticker、name、action） */
export interface DecisionLike {
  item_id: string
  title: string
  ticker?: string | null
  name?: string | null
  action?: string | null
}

/**
 * 决策日志里一条记录的写法："名称（代码.后缀） · 动作"（主控裁决 D9；Judge C11 的 B-2）。
 * 依次取：记录自己带的 ticker、name、action → 条目编号（<日>:<段>:<代码>:<动作>）里的代码和动作，
 * 名称从同步下来的个股目录（research/stocks.json）查 → 后端拼好的标题（"代码 名称 · 动作"）里补缺。
 * 一样代码都拿不到时，原样显示后端的标题。
 */
export function decisionTitle(it: DecisionLike, nameOf: (ticker: string) => string | null = () => null): string {
  const parts = it.item_id.split(':')
  const k = parts.findIndex((x) => TICKER.test(x))
  const idTicker = k >= 0 ? parts[k] : null
  const idAction = k >= 0 && k + 1 < parts.length ? parts.slice(k + 1).join(':') : null
  const m = BACKEND_TITLE.exec(it.title)
  const ticker = (it.ticker && TICKER.test(it.ticker) ? it.ticker : null) ?? idTicker ?? (m ? m[1] : null)
  if (ticker === null) return it.title
  const name = it.name || nameOf(ticker) || (m && m[1] === ticker ? m[2] : null)
  const act = actionText(it.action) ?? actionText(idAction) ?? (m && m[3] ? m[3] : null) ?? '没有写明动作'
  return `${name ? `${name}（${ticker}）` : ticker} · ${act}`
}
