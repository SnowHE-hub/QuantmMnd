<#
装机验证脚本。用 adb 从一台设备上读四项信息，默认全部只读：

  1. 系统 WebView 的包名和版本（国行没有谷歌服务，com.android.webview、com.google.android.webview 和厂商包都查）
  2. 生物识别等级：指纹传感器是否为 Class 3（BIOMETRIC_STRONG）
  3. 私有 CA 在原生网络通道下能否用（需要测试应用；见 -InstallProbe）
  4. 后台任务能否过夜执行（需要测试应用；见 -ReadOvernight）

用法：
  powershell -ExecutionPolicy Bypass -File probe_device.ps1 -Serial <设备序列号> [-InstallProbe <测试 APK>] [-RunProbe] [-ReadOvernight] [-AllowPhysical] [-Out <报告.json>]

规矩：
  - 必须用 -Serial 指明设备。不给就只列出 adb devices -l 然后退出。
  - 默认只对模拟器（序列号以 emulator- 开头）动手。对真机要另加 -AllowPhysical，这一步要站长同意之后才做。
  - 不带 -InstallProbe / -RunProbe 时，脚本只执行读取类命令（getprop、dumpsys、pm list、cmd），不安装、不写入、不改设置。
  - -InstallProbe 只安装包名为 app.qmm.probe.dev 的测试应用；别的包名拒绝安装。
  - 脚本不读取设备上任何其他应用的数据。
#>
param(
    [string]$Serial,
    [string]$InstallProbe,
    [switch]$RunProbe,
    [switch]$ReadOvernight,
    [switch]$AllowPhysical,
    [string]$Out,
    [string]$Adb = "D:\Android\Sdk\platform-tools\adb.exe"
)

$ErrorActionPreference = 'Stop'
$ProbePackage = 'app.qmm.probe.dev'

# 报错写到标准错误后由调用处给出各自的退出码（Write-Error 在 Stop 模式下会直接终止，退出码一律是 1）。
function Fail([string]$msg) { [Console]::Error.WriteLine($msg) }

if (-not (Test-Path $Adb)) { Fail "找不到 adb：$Adb"; exit 2 }

function Adb-Raw([string[]]$a) {
    $r = & $Adb @a 2>$null
    if ($null -eq $r) { return '' }
    return (($r | ForEach-Object { "$_" }) -join "`n")
}
function Sh([string]$cmd) { return (Adb-Raw @('-s', $Serial, 'shell', $cmd)).Trim() }

$devices = Adb-Raw @('devices', '-l')
if (-not $Serial) {
    Write-Output $devices
    Write-Output ''
    Write-Output '没有给 -Serial。上面是当前连接的设备；选一个再跑。'
    exit 0
}
if ($devices -notmatch [regex]::Escape($Serial) + '\s+device') {
    Write-Output $devices
    Fail "设备 $Serial 没有连接，或者还没有授权 USB 调试。"
    exit 2
}
# D29：序列号以 emulator- 开头、并且 ro.kernel.qemu 或 ro.boot.qemu 为 1，才算模拟器（只看序列号可能被冒充）
$qemuKernel = Sh 'getprop ro.kernel.qemu'
$qemuBoot = Sh 'getprop ro.boot.qemu'
$isEmulator = ($Serial -like 'emulator-*') -and ($qemuKernel -eq '1' -or $qemuBoot -eq '1')
if (-not $isEmulator -and -not $AllowPhysical) {
    Fail "$Serial 是真机。对真机运行要加 -AllowPhysical，并且先得到站长同意。"
    exit 3
}

$report = [ordered]@{
    probe_script_version = 1
    serial_kind = $(if ($isEmulator) { 'emulator' } else { 'physical' })
    read_at = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
}

# ---- 设备 ----
$report.device = [ordered]@{
    manufacturer = Sh 'getprop ro.product.manufacturer'
    model = Sh 'getprop ro.product.model'
    android_release = Sh 'getprop ro.build.version.release'
    sdk = Sh 'getprop ro.build.version.sdk'
    security_patch = Sh 'getprop ro.build.version.security_patch'
    miui_version = Sh 'getprop ro.miui.ui.version.name'
    hyperos_version = Sh 'getprop ro.mi.os.version.name'
    has_gms = [bool]((Sh 'pm list packages com.google.android.gms') -match 'com\.google\.android\.gms$')
}

# ---- 1. 系统 WebView ----
$wvDump = Sh 'dumpsys webviewupdate'
$current = $null; $currentVersion = $null
if ($wvDump -match 'Current WebView package \(name, version\): \(([^,]+), ([^)]+)\)') {
    $current = $Matches[1]; $currentVersion = $Matches[2]
}
$candidates = @()
foreach ($line in ((Sh 'pm list packages') -split "`n")) {
    $p = $line.Trim() -replace '^package:', ''
    if ($p -match 'webview|^com\.android\.chrome$|^com\.google\.android\.trichromelibrary') {
        $ver = ''
        $d = Sh "dumpsys package $p"
        if ($d -match 'versionName=(\S+)') { $ver = $Matches[1] }
        $candidates += [ordered]@{ package = $p; versionName = $ver }
    }
}
$major = $null
if ($currentVersion -match '^(\d+)\.') { $major = [int]$Matches[1] }
$report.webview = [ordered]@{
    current_package = $current
    current_version = $currentVersion
    chromium_major = $major
    installed_candidates = $candidates
    note = '应用的打包目标是 Chrome 87。主版本低于 87 就不够。'
    meets_build_target = $(if ($null -ne $major) { $major -ge 87 } else { $null })
}

# ---- 2. 生物识别 ----
$bio = Sh 'dumpsys biometric'
$sensors = @()
foreach ($m in [regex]::Matches($bio, '(?im)^.*\bID\s*\(?(\d+)\)?.*?(?:oemStrength|Strength)[:=]\s*(\d+).*$')) {
    $sensors += [ordered]@{ line = $m.Value.Trim() }
}
$strengthLines = @(($bio -split "`n") | Where-Object { $_ -match '(?i)strength|modality|sensorId' } | Select-Object -First 30 | ForEach-Object { $_.Trim() })
$features = Sh 'pm list features'
$report.biometric = [ordered]@{
    feature_fingerprint = [bool]($features -match 'android\.hardware\.fingerprint')
    feature_face = [bool]($features -match 'android\.hardware\.biometrics\.face')
    # 安卓的约定：strength 15 = Class 3（BIOMETRIC_STRONG），255 = Class 2（WEAK），4095 = Class 1（CONVENIENCE）
    dumpsys_strength_lines = $strengthLines
    has_strong_sensor_in_dumpsys = [bool]($bio -match '(?i)strength[:=]\s*15\b')
    note = '最终以测试应用里 BiometricManager.canAuthenticate(BIOMETRIC_STRONG) 的返回为准，见 app_probe.biometric.strong。SUCCESS 表示可用；ERROR_NONE_ENROLLED 表示硬件够格但还没录指纹。'
}

# ---- 3、4. 测试应用 ----
if ($InstallProbe) {
    if (-not (Test-Path $InstallProbe)) { Fail "找不到测试 APK：$InstallProbe"; exit 2 }
    $aapt = Get-ChildItem 'D:\Android\Sdk\build-tools' -Directory | Sort-Object Name -Descending | Select-Object -First 1
    $badging = & (Join-Path $aapt.FullName 'aapt2.exe') dump badging $InstallProbe 2>$null | Select-String "^package: name='([^']+)'"
    $pkg = $badging.Matches[0].Groups[1].Value
    if ($pkg -ne $ProbePackage) { Fail "APK 的包名是 $pkg，不是 $ProbePackage，拒绝安装。"; exit 3 }
    $r = Adb-Raw @('-s', $Serial, 'install', '-r', $InstallProbe)
    $report.install = [ordered]@{ package = $pkg; result = ($r -split "`n" | Select-Object -Last 1) }
}

$installed = (Sh "pm list packages $ProbePackage") -match [regex]::Escape($ProbePackage)
$report.probe_app_installed = [bool]$installed

if ($RunProbe) {
    if (-not $installed) { Fail '测试应用没有安装，先用 -InstallProbe。'; exit 2 }
    Adb-Raw @('-s', $Serial, 'logcat', '-c') | Out-Null
    Sh "am force-stop $ProbePackage" | Out-Null
    Sh "am start -n $ProbePackage/app.qmm.client.MainActivity" | Out-Null
    $json = $null
    for ($i = 0; $i -lt 30 -and -not $json; $i++) {
        Start-Sleep -Seconds 2
        $log = Adb-Raw @('-s', $Serial, 'logcat', '-d', '-s', 'QMPROBE:I')
        $lines = @(($log -split "`n") | Where-Object { $_ -match 'QMPROBE\s*:\s' } | ForEach-Object { ($_ -replace '^.*?QMPROBE\s*:\s', '') })
        $joined = ($lines -join '')
        if ($joined -match 'RESULT (\{.*\})') {
            try { $json = $Matches[1] | ConvertFrom-Json } catch { $json = $null }
        }
    }
    if ($json) {
        $report.app_probe = $json
        $report.private_ca = [ordered]@{
            pass_native = $json.private_ca.pass_native
            pass_capacitor_http = $json.private_ca.pass_capacitor_http
            note = '通过的条件有两条：受信任 CA 签发的端点连得上；另一张 CA 签发的端点被拒。'
        }
    } else {
        $report.app_probe = '60 秒内没有从系统日志里读到结果'
    }
    # 顺带确认测试应用自己的备份和截图设置
    $pkgDump = Sh "dumpsys package $ProbePackage"
    $report.probe_app_flags = [ordered]@{
        allow_backup_flag_present = [bool]($pkgDump -match 'ALLOW_BACKUP')
    }
}

if ($ReadOvernight) {
    if (-not $installed) { Fail '测试应用没有安装。'; exit 2 }
    # 调试版应用允许 run-as 读它自己的私有目录；只读这一个文件。
    $lines = Sh "run-as $ProbePackage cat files/overnight_probe.log"
    $ticks = @(($lines -split "`n") | Where-Object { $_ -match '\S' })
    $times = @()
    foreach ($t in $ticks) {
        if ($t -match '^(\S+)\s+tick') { try { $times += [datetimeoffset]::ParseExact($Matches[1], "yyyy-MM-dd'T'HH:mm:sszzz", $null) } catch {} }
    }
    $gaps = @()
    for ($i = 1; $i -lt $times.Count; $i++) { $gaps += [math]::Round(($times[$i] - $times[$i - 1]).TotalMinutes, 1) }
    $report.overnight = [ordered]@{
        lines = $ticks.Count
        ticks = $times.Count
        first = $(if ($times.Count) { $times[0].ToString('o') } else { $null })
        last = $(if ($times.Count) { $times[-1].ToString('o') } else { $null })
        max_gap_min = $(if ($gaps.Count) { ($gaps | Measure-Object -Maximum).Maximum } else { $null })
        gaps_min = $gaps
        note = '间隔明显大于设定值，说明系统在那段时间没有叫醒应用。'
    }
}

$jsonOut = $report | ConvertTo-Json -Depth 8
if ($Out) {
    [System.IO.File]::WriteAllText($Out, $jsonOut, (New-Object System.Text.UTF8Encoding($false)))
    Write-Output "已写入 $Out"
}
Write-Output $jsonOut
