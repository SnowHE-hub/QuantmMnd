import type { Latest, SyncLatest } from '../contract/types'
import { vIndex, vManifest, vSyncLatest } from '../contract/validate'
import { GatewayError } from '../data/gateway'
import type { Bundle } from '../data/snapshot'
import type { GwClient } from './client'
import { sha256Hex } from './sign'

// 同步一份快照（docs/v2/mobile_gateway.md 第 2 节）。
//
//   1. GET /m/v1/sync/latest                              入口：最新的数据日和代
//   2. GET /m/v1/sync/g/<数据日>/<代>/index.json           索引（只有站长有）
//   3. GET /m/v1/sync/g/<数据日>/<代>/<树>/manifest.json   每棵树的清单
//   4. GET /m/v1/sync/g/<数据日>/<代>/<树>/<文件>          逐个取文件
//
// 用户树在路径里写 me，没有用户参数。
// 全程固定在同一代上。哈希链逐级核对：latest 记着 index 的哈希，index 记着每份清单的哈希，
// 清单记着每个文件的哈希和字节数。任何一处对不上，整份拒收，手机上原来那份不动。
// 全部核对通过才交出新的一份，不会半新半旧。
// 文件的原始字节原样保存（合法的 UTF-8 文本，解码成字符串后再编码回去逐字节相同），不重新序列化。

export class SyncError extends Error {
  constructor(
    public readonly kind: 'missing' | 'hash' | 'shape' | 'http',
    message: string,
  ) {
    super(message)
  }
}

const DEC = new TextDecoder('utf-8', { fatal: true })
const TREES = ['judge', 'research', 'ops', 'me'] as const
const FILE_RE = /^[a-z0-9_]{1,40}\.json$/

function text(bytes: Uint8Array, what: string): string {
  try {
    return DEC.decode(bytes)
  } catch {
    throw new SyncError('shape', `${what} 不是合法的 UTF-8，拒收`)
  }
}

function parse(bytes: Uint8Array, what: string): unknown {
  try {
    return JSON.parse(text(bytes, what))
  } catch (e) {
    if (e instanceof SyncError) throw e
    throw new SyncError('shape', `${what} 不是合法的 JSON，拒收`)
  }
}

export interface SyncResult {
  bundle: Bundle
  latest: Latest
  /** 取了几个文件 */
  nFiles: number
  /** 没有权限或不存在而跳过的树 */
  skipped: string[]
}

export async function syncSnapshot(client: GwClient): Promise<SyncResult> {
  const head = await client.json<SyncLatest>('GET', '/m/v1/sync/latest', undefined, vSyncLatest)
  const latest = head.data?.latest ?? null
  if (latest === null) throw new SyncError('missing', head.reason ?? '家里的电脑上还没有任何快照')
  const base = `/m/v1/sync/g/${latest.data_date}/${latest.generation}`

  // 索引：哈希要对得上入口里记的那个。
  const idxBytes = (await client.request('GET', `${base}/index.json`)).bytes
  if ((await sha256Hex(idxBytes)) !== latest.index_sha256) throw new SyncError('hash', '索引的哈希和入口里记的不一样，拒收')
  const idx = parse(idxBytes, '索引')
  const ie = vIndex(idx, 'index')
  if (ie) throw new SyncError('shape', `索引的结构不对，拒收（${ie}）`)
  const trees = (idx as { trees: Record<string, { manifest_sha256: string }> }).trees

  const files: Record<string, string> = {}
  const skipped: string[] = []
  let n = 0
  for (const tree of TREES) {
    // 用户树在索引里的键带着用户编号（users/<uid>）；路径里一律写 me。
    const key = tree === 'me' ? Object.keys(trees).find((k) => k.startsWith('users/')) : tree
    const want = key ? trees[key] : undefined
    let manBytes: Uint8Array
    try {
      manBytes = (await client.request('GET', `${base}/${tree}/manifest.json`)).bytes
    } catch (e) {
      // 这棵树没有向这台设备开放，或者不存在：跳过，其余照常。别的错误不吞。
      if (e instanceof GatewayError && (e.httpStatus === 403 || e.httpStatus === 404) && e.code !== 'revoked') {
        skipped.push(tree)
        continue
      }
      throw e
    }
    if (!want) throw new SyncError('hash', `索引里没有 ${tree} 这棵树，却取到了它的清单，拒收`)
    if ((await sha256Hex(manBytes)) !== want.manifest_sha256) throw new SyncError('hash', `${tree} 的清单哈希和索引里记的不一样，拒收`)
    const man = parse(manBytes, `${tree} 的清单`)
    const me = vManifest(man, 'manifest')
    if (me) throw new SyncError('shape', `${tree} 的清单结构不对，拒收（${me}）`)
    for (const f of (man as { files: { path: string; sha256: string; bytes: number }[] }).files) {
      if (!FILE_RE.test(f.path)) throw new SyncError('shape', `${tree} 的清单里有不认识的文件名，拒收`)
      const r = await client.request('GET', `${base}/${tree}/${f.path}`)
      const got = await sha256Hex(r.bytes)
      if (got !== f.sha256 || r.bytes.length !== f.bytes) throw new SyncError('hash', `${tree}/${f.path} 的内容和清单对不上，拒收`)
      const hdr = r.headers['x-qm-sha256']
      if (hdr !== undefined && hdr !== got) throw new SyncError('hash', `${tree}/${f.path} 的响应头哈希和内容对不上，拒收`)
      files[`${latest.path}/${tree}/${f.path}`] = text(r.bytes, `${tree}/${f.path}`)
      n += 1
    }
  }
  return {
    bundle: { latestRaw: JSON.stringify(latest), files, serverNow: head.data?.now ?? null },
    latest,
    nFiles: n,
    skipped,
  }
}
