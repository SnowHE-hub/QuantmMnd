<#
.SYNOPSIS
  生成手机 App 正式发布用的 keystore（装机清单 A1）。由站长本人在自己的 Windows 上运行。

.DESCRIPTION
  调本机 JDK 17 的 keytool，交互式生成 PKCS12 keystore（RSA 4096，SHA256withRSA），别名默认 qmm，
  与客户端构建（android/app/build.gradle：QM_KEYSTORE、QM_KEY_ALIAS 缺省 qmm、KeyStore.getDefaultType() 即 PKCS12）对齐。

  在普通的 PowerShell 控制台窗口里运行：不要用 ISE，不要重定向输出，不要开 Start-Transcript（否则口令会显示在屏幕上，导出证书也会失败）。
  脚本发现输出或输入被重定向、或者不是控制台宿主时，拒绝生成。

  口令：由 keytool 自己在控制台交互读取。本脚本不接收、不打印、不保存任何口令，也不把口令传给 keytool 的命令行参数。
  PKCS12 的密钥口令和 keystore 口令是同一个，keytool 只问 keystore 口令（输两遍）。导出公钥证书时还会再问一遍。

  路径：由参数给出，必须在任何 git 仓库之外；已存在的文件不覆盖。

  生成之后：把公钥证书导出到 keystore 旁边（<keystore>.cert.pem，只有公钥），打印它的 SHA-256 指纹
  （与 keytool -list -v、apksigner verify --print-certs 显示的指纹是同一个值，装机清单 B3 用），并提醒离线备份。

.PARAMETER KeystorePath
  要生成的 keystore 文件路径，例如 D:\qm_keys\qmm-release.p12。上级目录要已存在；文件不能已存在。

.PARAMETER Alias
  密钥别名，缺省 qmm（与构建的 QM_KEY_ALIAS 缺省值一致）。

.PARAMETER DName
  证书主题，缺省 "CN=QuantMind Mobile, O=Personal"。不要写真实姓名、住址。

.PARAMETER ValidityDays
  证书有效天数，缺省 10000（约 27 年）。keystore 的证书过期或丢失，已装的应用只能卸载重装。

.PARAMETER JavaHome
  JDK 目录，缺省取 JAVA_HOME；没有时用 PATH 上的 keytool。

.PARAMETER CheckOnly
  只做检查（路径、仓库、keytool 版本），不生成任何东西。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\gen_keystore.ps1 -KeystorePath D:\qm_keys\qmm-release.p12
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$KeystorePath,
    [string]$Alias = 'qmm',
    [string]$DName = 'CN=QuantMind Mobile, O=Personal',
    [int]$ValidityDays = 10000,
    [string]$JavaHome = $env:JAVA_HOME,
    [switch]$CheckOnly
)
Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

function Stop-WithError([string]$Message) {
    Write-Host "gen_keystore.ps1：$Message" -ForegroundColor Red
    exit 2
}

# 往上找 .git（目录或文件都算，工作树的 .git 是文件）；再问一次 git（有的话）。在仓库里就返回仓库根
function Get-GitRepoRoot([string]$Dir) {
    $d = New-Object System.IO.DirectoryInfo($Dir)
    while ($null -ne $d) {
        if (Test-Path -LiteralPath (Join-Path $d.FullName '.git')) { return $d.FullName }
        $d = $d.Parent
    }
    $git = Get-Command git -ErrorAction SilentlyContinue
    if ($git) {
        $old = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $top = & $git.Source -C $Dir rev-parse --show-toplevel 2>$null
        $code = $LASTEXITCODE
        $ErrorActionPreference = $old
        if ($code -eq 0 -and $top) { return [string]$top }
    }
    return $null
}

# ---- 参数
if ($Alias -notmatch '^[a-z0-9_-]{1,32}$') { Stop-WithError "别名只能是小写字母、数字、下划线、连字符：$Alias" }
if ($ValidityDays -lt 365 -or $ValidityDays -gt 36500) { Stop-WithError "有效天数要在 365 到 36500 之间：$ValidityDays" }
if ($DName -notmatch '^CN=') { Stop-WithError "DName 要以 CN= 开头：$DName" }

$full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($KeystorePath)
$parent = Split-Path -Parent $full
if (-not $parent -or -not (Test-Path -LiteralPath $parent -PathType Container)) { Stop-WithError "上级目录不存在：$parent（先自己建好）" }
if (Test-Path -LiteralPath $full) { Stop-WithError "$full 已经存在。不覆盖：换一个文件名，或先把旧的离线备份后自己挪走。" }
$repo = Get-GitRepoRoot $parent
if ($repo) { Stop-WithError "这个位置在 git 仓库里（$repo）。keystore 只能放在任何仓库之外。" }
if ($full -match '\\(OneDrive|Dropbox|Google Drive|iCloudDrive)( - [^\\]+)?\\') {
    Write-Host "注意：$full 在云同步目录里，keystore 会被上传。建议换到不同步的本地目录，备份用离线介质。" -ForegroundColor Yellow
}

# ---- keytool 和 JDK 版本
$keytool = $null
if ($JavaHome) {
    $p = Join-Path $JavaHome 'bin\keytool.exe'
    if (Test-Path -LiteralPath $p) { $keytool = $p }
}
if (-not $keytool) {
    $c = Get-Command keytool -ErrorAction SilentlyContinue
    if ($c) { $keytool = $c.Source }
}
if (-not $keytool) { Stop-WithError '找不到 keytool。装 JDK 17，并设 JAVA_HOME，或用 -JavaHome 指定。' }
$java = Join-Path (Split-Path -Parent $keytool) 'java.exe'
if (-not (Test-Path -LiteralPath $java)) { Stop-WithError "keytool 旁边没有 java.exe：$keytool" }
$old = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$verText = (& $java -version 2>&1 | ForEach-Object { "$_" }) -join "`n"
$ErrorActionPreference = $old
if ($verText -notmatch 'version "(\d+)') { Stop-WithError "读不出 JDK 版本：$verText" }
if ([int]$Matches[1] -lt 17) { Stop-WithError "JDK 版本是 $($Matches[1])，要 17 或更新。" }

Write-Host "keystore：$full"
Write-Host "别名：$Alias；PKCS12；RSA 4096；SHA256withRSA；有效 $ValidityDays 天"
Write-Host "keytool：$keytool（JDK $($Matches[1])）"
if ($CheckOnly) {
    Write-Host '检查通过（-CheckOnly：没有生成任何东西）。' -ForegroundColor Green
    exit 0
}

# 只在普通控制台里生成：输出或输入被重定向时，Java 拿不到控制台，keytool 改从标准输入读口令，输入会显示在屏幕上（Judge 安装脚本复核）。
# ISE、编辑器的内嵌终端不是 ConsoleHost。Start-Transcript 查不出来，README 里写明不要开
if ([Console]::IsOutputRedirected -or [Console]::IsInputRedirected -or [Console]::IsErrorRedirected -or $Host.Name -ne 'ConsoleHost') {
    Stop-WithError '请在普通的 PowerShell 控制台窗口里运行：不要用 ISE 或编辑器终端，不要重定向输出（> 、| Tee-Object），不要开 Start-Transcript。没有生成任何东西。'
}

# ---- 生成。口令由 keytool 自己问（输两遍），不经过本脚本
Write-Host ''
Write-Host '接下来 keytool 会问 keystore 口令（输两遍）。口令只有你知道：不写在任何文件里，不截图，不贴进任何对话。' -ForegroundColor Cyan
& $keytool -genkeypair -keystore $full -storetype PKCS12 -alias $Alias -keyalg RSA -keysize 4096 -sigalg SHA256withRSA `
    -validity $ValidityDays -dname $DName
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $full)) { Stop-WithError "keytool 没有生成 keystore（退出码 $LASTEXITCODE）。" }

# 只让自己能读写（去掉继承的权限）
$old = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& icacls $full /inheritance:r /grant:r "$($env:USERDOMAIN)\$($env:USERNAME):(F)" > $null 2>&1
if ($LASTEXITCODE -ne 0) { Write-Host "注意：没能收紧 $full 的权限（icacls 退出码 $LASTEXITCODE），请自己检查只有你能读。" -ForegroundColor Yellow }
$ErrorActionPreference = $old

# ---- 导出公钥证书，算指纹（口令同样由 keytool 自己问）
$certPath = "$full.cert.pem"
Write-Host ''
Write-Host '导出公钥证书，keytool 会再问一次 keystore 口令。' -ForegroundColor Cyan
& $keytool -exportcert -rfc -keystore $full -storetype PKCS12 -alias $Alias -file $certPath
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $certPath)) {
    Stop-WithError "导出公钥证书失败（退出码 $LASTEXITCODE）。keystore 已生成：$full；之后可以用 keytool -list -v -keystore `"$full`" 查看指纹。"
}
$pem = Get-Content -LiteralPath $certPath -Raw
if ($pem -match 'PRIVATE KEY') { Stop-WithError "导出的文件里有私钥（不应发生）：$certPath" }
$b64 = ($pem -replace '-----(BEGIN|END) CERTIFICATE-----', '') -replace '\s', ''
$der = [Convert]::FromBase64String($b64)
$sha = [System.Security.Cryptography.SHA256]::Create()
$fp = ($sha.ComputeHash($der) | ForEach-Object { $_.ToString('X2') }) -join ':'

Write-Host ''
Write-Host '生成好了。' -ForegroundColor Green
Write-Host "  keystore：$full"
Write-Host "  别名：$Alias"
Write-Host "  公钥证书：$certPath（只有公钥，可以留着做 B3 的比对）"
Write-Host "  签名证书的 SHA-256 指纹：$fp"
Write-Host ''
Write-Host '现在就做（装机清单 A1、A3）：' -ForegroundColor Yellow
Write-Host '  1. 把 keystore 离线备份：不要把明文放云盘；按 D14 放两份 U 盘，另在单独的 crypt 远端放一份加密副本（见 docs/v2/sensitive_crypt_backup.md 第 12 节）。记下文件位置和备份位置。keystore 丢了，已装的应用只能卸载重装。'
Write-Host '  2. 口令只记在你自己的密码管理器或纸上，不写进任何文件、仓库、对话。'
Write-Host '  3. 记下上面的指纹：B3 里 apksigner verify --print-certs 显示的签名证书指纹必须与它相同。'
