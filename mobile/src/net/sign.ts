// 设备签名。写法照后端网关（docs/v2/mobile_gateway.md 第 3 节），要逐字节一致：
//
//   被签名的串是六行，用换行（\n）连起来，结尾没有换行，UTF-8：
//     QM1
//     方法（大写）
//     路径（原样，不带查询串）
//     时间戳（秒，十进制）
//     随机数（十六进制，16 到 64 位）
//     请求体的 sha256（小写十六进制；没有请求体就是空串的 sha256）
//
//   密钥是 P-256。签名是 ECDSA-SHA256 的 r‖s（各 32 字节，共 64 字节），base64。
//   公钥是未压缩点（65 字节，WebCrypto 的 raw 导出），base64。
//
// 时间戳只用来防重放，不是记录时刻；记录时刻只由服务器写。

const ENC = new TextEncoder()

export function hex(bytes: Uint8Array): string {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

export function b64(bytes: Uint8Array): string {
  let s = ''
  for (const b of bytes) s += String.fromCharCode(b)
  return btoa(s)
}

export function b64decode(s: string): Uint8Array {
  const bin = atob(s)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}

export async function sha256Hex(bytes: Uint8Array): Promise<string> {
  return hex(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes as BufferSource)))
}

/** 被签名的串 */
export function canonical(method: string, target: string, ts: string, nonce: string, bodySha256: string): string {
  return ['QM1', method.toUpperCase(), target, ts, nonce, bodySha256].join('\n')
}

export function newNonce(): string {
  const a = new Uint8Array(12)
  crypto.getRandomValues(a)
  return hex(a)
}

/** 一台已配对的设备。私钥生成时就设成不可导出，页面脚本拿不到它的原文 */
export interface DeviceIdentity {
  deviceId: string
  privateKey: CryptoKey
}

const ALG = { name: 'ECDSA', namedCurve: 'P-256' } as const

export async function generateKeyPair(): Promise<{ privateKey: CryptoKey; publicKeyB64: string }> {
  const kp = await crypto.subtle.generateKey(ALG, false, ['sign', 'verify'])
  const raw = new Uint8Array(await crypto.subtle.exportKey('raw', kp.publicKey))
  return { privateKey: kp.privateKey, publicKeyB64: b64(raw) }
}

/** 四个请求头：设备、时间戳、随机数、签名 */
export async function signedHeaders(
  id: DeviceIdentity,
  method: string,
  target: string,
  body: Uint8Array,
  now: Date,
  nonce: string = newNonce(),
): Promise<Record<string, string>> {
  const ts = String(Math.floor(now.getTime() / 1000))
  const msg = ENC.encode(canonical(method, target, ts, nonce, await sha256Hex(body)))
  const sig = new Uint8Array(await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, id.privateKey, msg as BufferSource))
  return { 'X-QM-Device': id.deviceId, 'X-QM-Ts': ts, 'X-QM-Nonce': nonce, 'X-QM-Sig': b64(sig) }
}

/** 验一个签名。只给测试里的固定向量用：手机自己不验签 */
export async function verifySignature(publicKeyB64: string, signatureB64: string, message: string): Promise<boolean> {
  const key = await crypto.subtle.importKey('raw', b64decode(publicKeyB64) as BufferSource, ALG, false, ['verify'])
  return crypto.subtle.verify({ name: 'ECDSA', hash: 'SHA-256' }, key, b64decode(signatureB64) as BufferSource, ENC.encode(message) as BufferSource)
}
