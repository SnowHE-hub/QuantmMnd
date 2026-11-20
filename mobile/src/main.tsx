import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { installBackButton } from './app/backbutton'
import './styles/index.css'

// 安卓系统返回键（D28）：原生环境里接到 backstack；浏览器里什么都不做
installBackButton()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
