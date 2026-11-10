// 装机验证用的测试端点。两个 HTTPS 端口：
//   8443  证书由测试 CA 签发。测试应用信任这张 CA，应当连得上。
//   8444  证书由另一张 CA 签发。测试应用不信任它，握手应当失败。
// 只回一段固定的 JSON，不读任何文件之外的东西，不记请求内容。
//
// 用法：node scripts/probe/server.mjs <证书目录> [--lan]
//   默认只监听 127.0.0.1（模拟器经 10.0.2.2 访问）。真机验证时加 --lan 监听全部网卡。

import { createServer } from 'node:https'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const dir = process.argv[2]
if (!dir) {
  console.error('要给出证书目录（make_test_ca.sh 的输出目录）')
  process.exit(2)
}
const host = process.argv.includes('--lan') ? '0.0.0.0' : '127.0.0.1'
const body = JSON.stringify({ qm_probe: 'ok' })

function serve(port, cert, key, label) {
  const srv = createServer(
    { cert: readFileSync(join(dir, cert)), key: readFileSync(join(dir, key)), minVersion: 'TLSv1.2' },
    (req, res) => {
      res.writeHead(req.url === '/qm-probe' ? 200 : 404, {
        'content-type': 'application/json',
        'cache-control': 'no-store',
      })
      res.end(req.url === '/qm-probe' ? body : '{}')
      console.log(`${new Date().toISOString()} ${label} ${port} 应答 ${req.url === '/qm-probe' ? 200 : 404}`)
    },
  )
  srv.on('tlsClientError', (err) => {
    console.log(`${new Date().toISOString()} ${label} ${port} 握手失败（客户端拒绝或中断）：${err.code ?? err.message}`)
  })
  srv.listen(port, host, () => console.log(`${label} 监听 https://${host}:${port}/qm-probe`))
}

serve(8443, 'server.pem', 'server.key', '受信任CA')
serve(8444, 'other_server.pem', 'other_server.key', '另一张CA')
