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
// 清单记着每个文件的哈希和字节数，每个文件的响应头里还有一份哈希。任何一处对不上、缺失，
// 或者索引里列着的树、清单里列着的文件取不到，都整份拒收，手机上原来那份不动。
// 电脑交出比手机上现有的更旧的一份（回滚）同样拒收。
// 全部核对通过才交出新的一份，不会半新半旧。
// 文件的原始字节原样保存（合法的 UTF-8 文本，解码成字符串后再编码回去逐字节相同），不重新序列化。

export class SyncError extends Error {
  constructor(
    public readonly kind: 'missing' | 'hash' | 'shape' | 'http' | 'rollback',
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
  /** 索引里没有、所以没有去取的树 */
  skipped: string[]
}

/** 手机上现有的那一份。给了就用来挡回滚：服务器交出更旧的一份时拒收 */
export interface CurrentSnapshot {
  data_date: string
  generation: string
}

export async function syncSnapshot(client: GwClient, current?: CurrentSnapshot | null): Promise<SyncResult> {
  const head = await client.json<SyncLatest>('GET', '/m/v1/sync/latest', undefined, vSyncLatest)
  const latest = head.data?.latest ?? null
  if (latest === null) throw new SyncError('missing', head.reason ?? '家里的电脑上还没有任何快照')
  // 回滚保护：数据日更早，或者同一天里更早的一代，都不接受。代的编号是导出时刻，可以直接比。
  if (current && (latest.data_date < current.data_date || (latest.data_date === current.data_date && latest.generation < current.generation))) {
    throw new SyncError('rollback', `电脑交出的快照（${latest.data_date}）比手机上现有的（${current.data_date}）还旧，拒收`)
  }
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
    // 索引里没有的树：这一代里本来就没有，不去取。
    if (!want) {
      skipped.push(tree)
      continue
    }
    // 索引里列着的树必须取到。取不到（包括 403、404）就整份拒收，不交出一份缺树的快照。
    let manBytes: Uint8Array
    try {
      manBytes = (await client.request('GET', `${base}/${tree}/manifest.json`)).bytes
    } catch (e) {
      if (e instanceof GatewayError && (e.httpStatus === 403 || e.httpStatus === 404) && e.code !== 'revoked') {
        throw new SyncError('missing', `索引里列着 ${tree} 这棵树，它的清单却取不到（${e.httpStatus}），整份拒收`)
      }
      throw e
    }
    if ((await sha256Hex(manBytes)) !== want.manifest_sha256) throw new SyncError('hash', `${tree} 的清单哈希和索引里记的不一样，拒收`)
    const man = parse(manBytes, `${tree} 的清单`)
    const me = vManifest(man, 'manifest')
    if (me) throw new SyncError('shape', `${tree} 的清单结构不对，拒收（${me}）`)
    for (const f of (man as { files: { path: string; sha256: string; bytes: number }[] }).files) {
      if (!FILE_RE.test(f.path)) throw new SyncError('shape', `${tree} 的清单里有不认识的文件名，拒收`)
      let r
      try {
        r = await client.request('GET', `${base}/${tree}/${f.path}`)
      } catch (e) {
        if (e instanceof GatewayError && (e.httpStatus === 403 || e.httpStatus === 404) && e.code !== 'revoked') {
          throw new SyncError('missing', `清单里列着 ${tree}/${f.path}，却取不到（${e.httpStatus}），整份拒收`)
        }
        throw e
      }
      if (r.bytes.length !== f.bytes) throw new SyncError('hash', `${tree}/${f.path} 的字节数和清单对不上，拒收`)
      const got = await sha256Hex(r.bytes)
      if (got !== f.sha256) throw new SyncError('hash', `${tree}/${f.path} 的哈希和清单对不上，拒收`)
      // 网关每个文件都带 X-QM-Sha256。缺了或者对不上都拒收。
      const hdr = r.headers['x-qm-sha256']
      if (hdr !== f.sha256) throw new SyncError('hash', `${tree}/${f.path} 的响应头哈希${hdr === undefined ? '缺失' : '和清单对不上'}，拒收`)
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
