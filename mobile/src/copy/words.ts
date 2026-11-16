// 《产品与页面方案 v2》4.2 节的固定声明。出现在候选页、个股详情、记分牌顶部；今日页不放。
export const FIXED_STATEMENT =
  '本系统目前没有任何前瞻证据表明它能带来超额收益。首个判定看点是 2027-03-04，届时大概率仍是证据不足。'

export const APP_VERSION = '0.1.0'

// 本地提醒的文案。到点时由原生的闹钟接收器发出，那边的三句写在 QmAlarmLogic.java 里，必须与这里逐字相同
// （tests/reminders.test.ts 会核对）。不带代码、价格、金额。
// C11（用户原话"推送只推需要行动的事"）：提醒只在今天有待决定的项时发，文案里写条数（%d）；本地通知不经过任何服务器。
// 死人开关仍是固定的一句，不带数字。
export const NOTIFY_TITLE = 'QuantMind'
export const REMINDER_TEXT = '今天有 %d 条待决定，请打开查看'
/** 提醒通知的正文：把条数填进去 */
export const reminderText = (n: number) => REMINDER_TEXT.replace('%d', String(n))
export const DEADMAN_TEXT = '到现在还没有同步到今天的数据，系统可能缺席。请打开查看'
// C11.1（主控对 Judge C11 S-6 的裁定）：通知设为 VISIBILITY_PRIVATE，锁屏上只显示公开版本，不带条数
export const PUBLIC_TEXT = '有待决定事项'

// 设置页"关于和声明"里的固定说明。
export const ABOUT_LINES = [
  '这个应用只读家里电脑生成的内容，并把你的决定记进账本。它不下单，不连接任何券商。',
  '页面上的内容是研究记录，不构成投资建议。',
  '没有统计分析、广告或崩溃上报的组件。使用计数只记在这台手机上。',
  '内容和待提交的记录加密后保存在这台手机上，内容 24 小时后自动清掉；持仓金额也一样。手机丢了，在电脑上吊销这台设备。',
]
