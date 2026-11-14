import type { SyncState } from '../contract/types'
import { anyValue } from '../contract/validate'
import { DocView, PageHead } from '../components/layout'
import { Bar } from '../components/status'
import { load, type Bundle, type Clock } from '../data/snapshot'

// 复盘（产品方案 5.4；后端 B5 的 research/review.json）。
// 后端现在恒给 missing：复盘是桌面接口收到请求时现算的，磁盘上没有它的产物。页面如实显示原因，不编内容、不给 0。
// 以后后端真的导出了内容，这一页先只说"有内容但这一版还没有画"，不去猜它的结构。

export function Review({ bundle, clock, sync, localZone }: { bundle: Bundle; clock: Clock; sync: SyncState; localZone?: string }) {
  const doc = load<unknown>(bundle, clock, 'research', 'review.json', anyValue)
  return (
    <div data-testid="review" data-view={doc.view.kind}>
      <PageHead title="复盘" sub="昨日建议的事后对错、信号命中、市场回顾" />
      <DocView doc={doc} sync={sync} localZone={localZone}>
        {() => <Bar tone="fix">电脑导出了复盘内容，但这一版手机还没有画它。</Bar>}
      </DocView>
    </div>
  )
}
