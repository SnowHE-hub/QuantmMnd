// S2 的守卫（规格 8.6）：isSensitive 的函数体与基线（69040af）逐字相同。
// 换行先统一成 LF 再截取：在 core.autocrlf=true 的检出里源码是 CRLF，先找 '\n}\n' 会找不到函数结尾（Judge P2-2）。
export const IS_SENSITIVE_BASE = `export function isSensitive(tab: Tab, ledgerSub: 'paper' | 'holdings', todayHasPersonal: boolean, decSub: 'log' | 'reconcile' = 'log'): boolean {
  switch (tab) {
    case 'today':
      return todayHasPersonal
    case 'ledger':
      return ledgerSub === 'holdings'
    case 'decisions':
      // 系统承诺对账只有系统自己的运行情况，没有个人内容；决策日志是个人的
      return decSub !== 'reconcile'
    case 'judge':
    case 'me':
    case 'probe':
      return false
    default:
      return true
  }
}`
export function cutFn(src: string, head: string): string {
  const lf = src.replace(/\r\n/g, '\n')
  const a = lf.indexOf(head)
  if (a < 0) return ''
  return lf.slice(a, lf.indexOf('\n}\n', a) + 2)
}
