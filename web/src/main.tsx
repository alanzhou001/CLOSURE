import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { contractVersion } from './contract.generated'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <main lang="zh-CN">
      <h1>CLOSURE</h1>
      <p>客户端契约 {contractVersion}</p>
      <p>工作台尚未接通，未发起业务请求。</p>
    </main>
  </StrictMode>,
)
