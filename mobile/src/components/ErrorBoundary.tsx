import { Component, type ReactNode } from 'react'
import { ErrorState } from './status'

// 页面渲染出错时不白屏：换成失败态，写明这一页没有显示。
// 不把错误内容和堆栈放到屏幕上，也不上报到任何地方。
export class ErrorBoundary extends Component<{ name: string; children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true }
  }

  componentDidCatch(): void {
    // 有意留空：没有任何上报。
  }

  render(): ReactNode {
    if (this.state.failed) {
      return (
        <div data-testid="page-crashed">
          <div className="border-b border-line px-[14px] pb-2.5 pt-[14px]">
            <h3 className="m-0 text-base font-semibold">{this.props.name}</h3>
          </div>
          <ErrorState kind="failed" reason="这一页的内容出了错，没有显示">
            <p className="my-0.5 text-xs text-sub">不是你的操作造成的。其他页面不受影响；重新打开应用后再看。</p>
          </ErrorState>
        </div>
      )
    }
    return this.props.children
  }
}
