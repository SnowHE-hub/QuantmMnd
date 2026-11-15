import { useState } from 'react'
import { PageHead } from '../components/layout'
import { Bar } from '../components/status'

// 配对页。用电脑上生成的一次性配对码，把这台手机登记成一台设备。
// 配对码只在这一次请求里用，不落地，也不显示回来。密钥在手机的 Android Keystore 里生成，私钥拿不出来。
// 网关地址和它的证书是打包时写进安装包的，这里改不了。

export function Pairing({
  revoked,
  onPair,
}: {
  /** 这台设备刚被吊销 */
  revoked: boolean
  onPair: (code: string, name: string) => Promise<{ ok: true } | { ok: false; reason: string }>
}) {
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (busy) return
    setBusy(true)
    setError(null)
    const r = await onPair(code, name)
    setBusy(false)
    // 不管成不成，输入框里的配对码都清掉：它只能用一次。
    setCode('')
    if (!r.ok) setError(r.reason)
  }

  const clean = code.trim()

  return (
    <div data-testid="pairing">
      <PageHead title="配对这台手机" sub="只做一次。之后打开应用不用再配对" />
      {revoked ? (
        <Bar tone="strong" testId="revoked-bar">
          这台设备已被吊销。手机上的密钥、缓存和待发的记录已经全部清空。要继续用，在电脑上重新生成配对码。
        </Bar>
      ) : null}
      <div className="px-gutter py-3 text-[13px]">
        <ol className="list-decimal space-y-1 pl-5 text-sub">
          <li>在家里电脑的终端里运行配对命令，它会显示一串 32 位的配对码，10 分钟内可用，只能用一次。</li>
          <li>把配对码照着输入到下面。</li>
        </ol>
        <label className="mt-3 block text-caption text-sub" htmlFor="pair-code">
          配对码
        </label>
        <input
          id="pair-code"
          data-testid="pair-code"
          value={code}
          onChange={(e) => setCode(e.target.value)}
          autoCapitalize="none"
          autoCorrect="off"
          autoComplete="off"
          spellCheck={false}
          inputMode="text"
          maxLength={40}
          className="num mt-1 w-full rounded-btn border border-line bg-surface px-2.5 py-2 text-[13px]"
        />
        <div className="mt-0.5 text-caption text-sub">已输入 {clean.length} / 32 位</div>
        <label className="mt-3 block text-caption text-sub" htmlFor="pair-name">
          给这台手机起个名字（可不填，只用来在电脑上认出它）
        </label>
        <input
          id="pair-name"
          data-testid="pair-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          maxLength={40}
          className="mt-1 w-full rounded-btn border border-line bg-surface px-2.5 py-2 text-[13px]"
        />
        <button
          type="button"
          data-testid="pair-submit"
          disabled={busy || clean.length === 0}
          onClick={() => void submit()}
          className="mt-3 w-full rounded-btn border border-accent bg-accent py-2 text-[13px] text-on-accent disabled:opacity-45"
        >
          {busy ? '正在配对' : '配对'}
        </button>
        {error ? (
          <p className="mt-2 text-[13px] text-amber" data-testid="pair-error" role="alert">
            没有配对成功：{error}
          </p>
        ) : null}
        <p className="mt-3 text-caption text-sub">配对码不会保存在手机上。这台手机的密钥在系统的密钥库里生成，拿不出来；手机丢了，在电脑上吊销这台设备即可。</p>
      </div>
    </div>
  )
}
