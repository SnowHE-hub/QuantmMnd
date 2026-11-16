import { Component, type ReactNode } from 'react'
import { errorSpec } from './status'
import { Banner } from './ui'

// 页面渲染出错时不白屏：换成一条错误横幅，写明这一页没有显示。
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
        <div data-testid="page-crashed" data-page={this.props.name}>
          <Banner spec={errorSpec('failed', '这一页的内容出了错，没有显示', '不是你的操作造成的。其他页面不受影响；重新打开应用后再看。')} />
        </div>
      )
    }
    return this.props.children
  }
}
