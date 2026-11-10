import { EmptyState, Bar } from '../components/status'
import { useSecureScreen } from '../native/privacyScreen'

// 账本标签下的"我的持仓"。页面内容排在后面的阶段做，这里先把禁止截图接上：
// 只要这一页在屏幕上，系统就拒绝截图和录屏，最近任务里也不显示内容。
// v1 只做比例版，页面上没有任何金额位置（主控裁决 D3）。
export function Holdings() {
  useSecureScreen(true)
  return (
    <div data-testid="holdings">
      <div className="border-b border-line px-[14px] pb-2.5 pt-[14px]">
        <h3 className="m-0 text-base font-semibold">我的持仓</h3>
        <div className="mt-0.5 text-[12.5px] text-sub">只读 · 比例版 · 这一页禁止截图和录屏</div>
      </div>
      <Bar tone="fix">这一页还没有接数据。</Bar>
      <EmptyState
        title="这里现在没有内容"
        lead="不是系统出了问题，原因是："
        reasons={['持仓页排在后面的阶段做', '持仓的录入和修改只在电脑上做，手机上没有入口', '手机上只会有代码、动作和比例，没有金额']}
      />
    </div>
  )
}
