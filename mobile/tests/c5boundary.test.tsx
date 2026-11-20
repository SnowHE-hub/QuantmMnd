import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

// C5 的新页面都在错误边界里：页面渲染时出了意料之外的错，只这一块显示失败，不白屏，标签还能切。
// 这里让三个新页面渲染时直接抛错（只在这个文件里替换）。

vi.mock('../src/pages/Scoreboard', () => ({
  Scoreboard: () => {
    throw new Error('记分牌渲染出错（测试替身）')
  },
}))
vi.mock('../src/pages/Reconcile', () => ({
  Reconcile: () => {
    throw new Error('对账渲染出错（测试替身）')
  },
}))
vi.mock('../src/pages/StockDetail', () => ({
  StockDetail: () => {
    throw new Error('个股详情渲染出错（测试替身）')
  },
}))

import App from '../src/App'
import { APP_TIMEOUT } from './timeouts'

const tab = (name: string) => fireEvent.click(within(screen.getByRole('navigation')).getByText(name))

describe('新页面在错误边界里', () => {
  it('记分牌、对账、个股详情渲染出错：显示失败，不白屏，换标签照常', { timeout: APP_TIMEOUT }, () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    render(<App />)
    tab('记分')
    expect(document.body.textContent).toContain('记分')
    expect(screen.getByRole('navigation')).toBeTruthy()
    expect(screen.getByTestId('page-crashed').textContent).toContain('这一页的内容出了错')
    tab('记录')
    fireEvent.click(screen.getByTestId('sub-reconcile'))
    expect(screen.getByTestId('page-crashed').textContent).toContain('这一页的内容出了错')
    tab('今日')
    fireEvent.click(screen.getByTestId('sub-candidates'))
    fireEvent.click(screen.getAllByTestId('candidate')[0])
    expect(screen.getByTestId('page-crashed').textContent).toContain('这一页的内容出了错')
    tab('我')
    expect(screen.getByTestId('me')).toBeTruthy()
    err.mockRestore()
  })
})
