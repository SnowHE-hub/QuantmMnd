// D29：设备脚本只在模拟器上跑。三道门，任何一道不过就打印原因、退出码 2，不往下做任何事（不装、不启动、不改设置）：
//   1. 序列号以 emulator- 开头；
//   2. 这台设备已经连上（adb devices 里是 device）；
//   3. 系统属性 ro.kernel.qemu 或 ro.boot.qemu 有一个是 1（真机上两个都不是）。
// 另有两个小工具：确认装的是哪一种测试包（示例测试包只装模拟器，给 check_secure 用；其余脚本用联网测试包）。
import { execFileSync } from 'node:child_process'
import { basename } from 'node:path'

function refuse(msg) {
  console.error(msg)
  process.exit(2)
}

/** 三道门都过了才返回；不过就退出 */
export function assertEmulator(adbPath, serial) {
  if (!serial || !serial.startsWith('emulator-')) refuse('要用 --serial 指明一台模拟器（序列号以 emulator- 开头）。设备脚本不对真机运行。')
  let devices = ''
  try {
    devices = execFileSync(adbPath, ['devices']).toString()
  } catch (e) {
    refuse(`adb 用不了：${e && e.message ? e.message : e}`)
  }
  if (!new RegExp(`^${serial}\\s+device\\b`, 'm').test(devices)) refuse(`${serial} 没有连接。`)
  const prop = (name) => {
    try {
      return execFileSync(adbPath, ['-s', serial, 'shell', 'getprop', name], { env: { ...process.env, MSYS_NO_PATHCONV: '1' } })
        .toString()
        .trim()
    } catch {
      return ''
    }
  }
  const kernel = prop('ro.kernel.qemu')
  const boot = prop('ro.boot.qemu')
  if (kernel !== '1' && boot !== '1') refuse(`${serial} 不是模拟器（ro.kernel.qemu=${kernel || '空'}，ro.boot.qemu=${boot || '空'}）。设备脚本不对真机运行。`)
  return { kernel, boot }
}

/** 示例测试包的文件名必须带 example；联网测试包的文件名不许带 */
export function assertApkKind(apk, kind) {
  if (!apk) return
  const name = basename(apk).toLowerCase()
  if (kind === 'example' && !name.includes('example')) refuse(`这个脚本要用示例测试包（文件名带 example，由 scripts/device/build_example_apk.mjs 生成），给的是 ${basename(apk)}。`)
  if (kind === 'live' && name.includes('example')) refuse(`这个脚本要用联网测试包，给的是示例测试包 ${basename(apk)}。`)
}

/** 装错了测试包：脚本抛出它，收尾（finally）之后以退出码 2 结束 */
export class WrongPackage extends Error {}
