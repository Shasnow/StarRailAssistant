# 仅对独立的 HKCU 临时子键和测试目录运行，不操作真实系统 PATH、桌面或应用记录。
$ErrorActionPreference = 'Stop'
$source = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../src/integration.ps1') -Raw -Encoding UTF8
$body = $source.Substring($source.IndexOf('$exe = Join-Path'))
if ($body.Contains('[Microsoft.Win32.Registry]') -or $body.Contains('GetFolderPath')) { throw 'Unexpected global resource' }
$integration = [scriptblock]::Create($body)
$id = 'SRA-Installer-Test-' + [guid]::NewGuid().ToString('N')
$machine = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($id)
$root = (New-Item -ItemType Directory (Join-Path $env:TEMP $id)).FullName
$app = 'App'
$arp = 'Uninstall'
$environment = 'Environment'
$desktop = Join-Path $root 'desktop.lnk'
$menu = Join-Path $root 'menu.lnk'
try {
    $key = $machine.CreateSubKey($environment)
    $key.SetValue('Path','%SystemRoot%\System32','ExpandString')
    $key.Dispose()
    $env:SRA_VERSION = 'v1.0.0'
    $env:SRA_DESKTOP = 'true'
    $env:SRA_PATH = 'true'
    $env:SRA_UPGRADE = 'false'
    $env:SRA_ACTION = 'install'
    & $integration
    if (![IO.File]::Exists($desktop) -or ![IO.File]::Exists($menu)) { throw 'Missing shortcuts' }
    $machine.OpenSubKey($arp,$true).SetValue('NoModify',1,'DWord')
    $env:SRA_UPGRADE = 'true'
    $env:SRA_VERSION = 'v2.0.0-beta.1'
    & $integration
    if ($machine.OpenSubKey($arp).GetValue('DisplayVersion') -ne $env:SRA_VERSION) { throw 'Version' }
    $modify = '"' + (Join-Path $root 'SRA-uninstall.exe') + '" --modify'
    if ($machine.OpenSubKey($arp).GetValue('ModifyPath') -ne $modify -or $machine.OpenSubKey($arp).GetValue('NoModify')) { throw 'Modify' }
    $quiet = '"' + (Join-Path $root 'SRA-uninstall.exe') + '" --uninstall /VERYSILENT /SUPPRESSMSGBOXES /NORESTART'
    if ($machine.OpenSubKey($arp).GetValue('QuietUninstallString') -ne $quiet) { throw 'Quiet uninstall' }
    if ($machine.OpenSubKey($environment).GetValue('Path','','DoNotExpandEnvironmentNames') -ne ('%SystemRoot%\System32;' + $root)) { throw 'PATH' }
    $env:SRA_ACTION = 'remove'
    # 用子键模拟无法注销应用的情况，确认文件关联和环境变量恢复。
    $machine.CreateSubKey("$app\Block").Dispose()
    $failed = $false
    try { & $integration } catch { $failed = $true }
    if (!$failed -or !$machine.OpenSubKey($arp) -or ![IO.File]::Exists($menu)) { throw 'Rollback failed' }
    if ($machine.OpenSubKey($environment).GetValue('Path','','DoNotExpandEnvironmentNames') -ne ('%SystemRoot%\System32;' + $root)) { throw 'PATH rollback' }
    $machine.DeleteSubKey("$app\Block")
    & $integration
    if ([IO.File]::Exists($desktop) -or [IO.File]::Exists($menu)) { throw 'Shortcut cleanup' }
    if ($machine.OpenSubKey($environment).GetValue('Path','','DoNotExpandEnvironmentNames') -ne '%SystemRoot%\System32') { throw 'PATH cleanup' }
    if ($machine.OpenSubKey($app) -or $machine.OpenSubKey($arp)) { throw 'Registry cleanup' }
    'Integration OK'
} finally {
    $machine.Dispose()
    [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree($id)
    [IO.File]::Delete($desktop)
    [IO.File]::Delete($menu)
    [IO.Directory]::Delete($root)
}
