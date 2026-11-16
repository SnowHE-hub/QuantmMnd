// 显示层的文字替换（设计第二轮，规格 4.14.3；主控对 Q3 的裁定）。
// 后端写出来的文字里有开发口吻；后端按规格 4.15 改完之前，客户端在"显示"这一步做替换。
// 只作用于显示：进摘要、进账本、进请求的字符串一个字都不经过这里（这个文件只被页面组件引用）。
// 表里没有的句子原样显示。后端改完之后，这张表删掉。

/** 规格 4.14.3 的表：后端文字里的片段 → 显示成什么 */
export const DISPLAY_REPLACE: [RegExp, string][] = [
  [/（由字段拼出）/g, ''],
  [/四维合成分靠前/g, '四项评分合起来排在前面'],
  [/等权占位，未经验证/g, '未经验证'],
  // 规格 4.14.1 个股详情几行：后端的句子整句换掉
  [/产生盘前名单的模型，前瞻判定还没有结论；档位和看点见记分牌/g, '选出这份名单的模型尚未通过前瞻检验。'],
  [/[“"]无法核查[”"]不算未命中/g, '"无法核查"不等于没有问题'],
  [/可用子项不足一半（覆盖率低于 50%），这一维不给分/g, '可用的子项不到一半。'],
  // 决策日志"所见"一栏
  [/看到了当前冻结版/g, '记录时看到的是当时的版本'],
  [/没有看到(显示)?回执/g, '没能确认看到的版本'],
]

/** 不显示的状态标签（规格 4.14.3 后两行）：定稿是常态，不说；陈旧由横幅说，同一件事只说一遍 */
export function hiddenLabel(label: string): boolean {
  return label === '实时冻结' || /^陈旧(（截至 \d{4}-\d{2}-\d{2}）)?$/.test(label)
}

/**
 * 用词的替换（规格 4.14.1"全局"几行）：手机自己别的模块（不许改的那几个文件）和后端写的句子里，
 * 这几个词换成用户的话。只换词，不改句子的意思。
 */
const WORDS: [RegExp, string][] = [
  [/已记为 late，不进主指标/g, '结果可见后记的，不计入主指标'],
  [/现在记录会标为 late，不进主指标/g, '现在记的不计入主指标'],
  [/\blate\b/g, '结果可见后'],
  [/冻结/g, '定稿'],
  [/产物/g, '数据'],
  [/补建/g, '事后补的'],
  [/死人开关时刻/g, '"没收到数据时提醒我"的时间'],
  [/显示回执/g, '"已看到"的确认'],
  [/回执/g, '确认'],
  [/电脑没有写原因/g, '原因未知'],
  [/还没有/g, '暂时没有'],
]

/** 一段要显示出来的文字：先过 4.14.3 的表，再换用词。null、空串原样返回 */
export function shown(text: string): string
export function shown(text: string | null | undefined): string | null
export function shown(text: string | null | undefined): string | null {
  if (text === null || text === undefined) return null
  let s = text
  for (const [re, to] of DISPLAY_REPLACE) s = s.replace(re, to)
  for (const [re, to] of WORDS) s = s.replace(re, to)
  return s
}

/** 一组标签：去掉不显示的，其余过一遍 shown */
export function shownLabels(labels: string[]): string[] {
  return labels.filter((l) => !hiddenLabel(l)).map((l) => shown(l))
}

/** 证伪条件四个选项的显示文字（规格 4.14.1 记录弹层一行）。选项的 code 不变，只改显示 */
export const FALSIFY_TEXT: Record<string, string> = {
  below_ma20: '跌破 20 日均线',
  underperform_pool_20d: '20 日内落后于同池平均',
  downgrade_event: '出现降仓级事件',
  earnings_miss: '下季报低于预告',
}

/**
 * 个股详情子项的"内部名 → 中文名"对照表（主控对 Q4 的裁定）。
 * 后端还没有给特征名清单，这张表现在是空的：缺的项照原名显示，并在验收里记为一条未完成。
 */
export const FEATURE_NAME: Record<string, string> = {}

export function featureName(internal: string): string {
  return FEATURE_NAME[internal] ?? internal
}
