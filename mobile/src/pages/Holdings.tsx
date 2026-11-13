import { PageHead } from '../components/layout'
import { Bar, EmptyState } from '../components/status'
import type { SecureState } from '../native/privacyScreen'

// 账本标签下的"我的持仓"。页面内容排在后面的阶段做。
// 这一页属于个人层：禁止截图没有确认打开、或者没有通过指纹或锁屏密码确认时，什么内容都不画。
// v1 只做比例版，页面上没有任何金额位置（主控裁决 D3）。
export function Holdings({ secure }: { secure: SecureState }) {
  if (secure !== 'ok') {
    return (
      <div data-testid="holdings" data-view="hidden">
        <PageHead title="我的持仓" />
        <Bar tone="amber" testId="secure-hidden">
          {secure === 'pending' ? '正在确认可以显示个人内容。' : '这一页的内容没有显示，原因见上方。'}
        </Bar>
      </div>
    )
  }
  return (
    <div data-testid="holdings" data-view="shown">
      <PageHead title="我的持仓" sub="只读 · 比例版 · 这一页禁止截图和录屏" />
      <Bar tone="fix">这一页还没有接数据。</Bar>
      <EmptyState
        title="这里现在没有内容"
        lead="不是系统出了问题，原因是："
        reasons={['持仓页排在后面的阶段做', '持仓的录入和修改只在电脑上做，手机上没有入口', '手机上只会有代码、动作和比例，没有金额']}
      />
    </div>
  )
}
