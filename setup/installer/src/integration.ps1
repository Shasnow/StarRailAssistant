# 参数通过环境变量传递，目录不拼入脚本或命令行
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$root = $env:SRA_DEST
$app = 'SOFTWARE\StarRailAssistant'
# 旧 Inno Setup 实际生成的键名在 _is1 前有两个右花括号，升级必须复用
$arp = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{BD92BD8E-ACAC-403C-A609-DF8C3ABF8AD9}}_is1'
$environment = 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
$machine = [Microsoft.Win32.Registry]::LocalMachine
$desktop = Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'StarRailAssistant.lnk'
$menu = Join-Path ([Environment]::GetFolderPath('CommonPrograms')) 'StarRailAssistant.lnk'
$exe = Join-Path $root 'SRA.exe'
$uninstaller = Join-Path $root 'SRA-uninstall.exe'
$changes = [Collections.ArrayList]::new()
$links = [Collections.ArrayList]::new()
$created = [Collections.ArrayList]::new()

function Set-InstallerValue($sub, $name, $value, $kind = 'String') {
    $existing = $machine.OpenSubKey($sub)
    if ($null -eq $existing) { [void]$created.Add($sub) }
    else { $existing.Dispose() }
    $key = $machine.CreateSubKey($sub)
    try {
        $old = $key.GetValue($name, $null, 'DoNotExpandEnvironmentNames')
        $type = if ($null -ne $old) { $key.GetValueKind($name) }
        [void]$changes.Add(@($sub,$name,$old,$type))
        if ($null -eq $value) { $key.DeleteValue($name,$false) }
        else { $key.SetValue($name,$value,$kind) }
    } finally { $key.Dispose() }
}

function Add-InstallerShortcut($file) {
    if ([IO.File]::Exists($file)) { return }
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($file)
    $link.TargetPath = $exe
    $link.WorkingDirectory = $root
    $link.Save()
    [void]$links.Add($file)
}

function Update-InstallerPath($remove) {
    $key = $machine.OpenSubKey($environment)
    $path = $key.GetValue('Path','','DoNotExpandEnvironmentNames')
    $kind = $key.GetValueKind('Path')
    $key.Dispose()
    $parts = $path.Split(';')
    if ($remove) {
        $next = ($parts | Where-Object { $_ -ne $root }) -join ';'
    } elseif ($parts -notcontains $root) {
        $next = $path.TrimEnd(';') + ';' + $root
        Set-InstallerValue $app 'AddedPath' 1 DWord
    } else { return }
    Set-InstallerValue $environment 'Path' $next $kind
}

$removedLinks = @{}
try {
if ($env:SRA_ACTION -eq 'remove') {
    $key = $machine.OpenSubKey($app)
    if ($key.GetValue('InstallLocation') -ne $root) { throw 'Invalid installation directory' }
    if ($key.GetValue('AddedPath',0)) { Update-InstallerPath $true }
    $key.Dispose()
    foreach ($file in $desktop,$menu) {
        if ([IO.File]::Exists($file) -and (New-Object -ComObject WScript.Shell).CreateShortcut($file).TargetPath -eq $exe) {
            $removedLinks[$file] = [IO.File]::ReadAllBytes($file)
            [IO.File]::Delete($file)
        }
    }
    # 通过原有变更记录保存旧值，注销中途失败时可恢复。
    foreach ($sub in $arp,$app) {
        $key = $machine.OpenSubKey($sub)
        if ($null -eq $key) { continue }
        $names = $key.GetValueNames()
        $key.Dispose()
        foreach ($name in $names) { Set-InstallerValue $sub $name $null }
        $machine.DeleteSubKey($sub,$false)
    }
    return
}
    $old = $machine.OpenSubKey($arp)
    if ($null -ne $old) {
        $tasks = $old.GetValue('Inno Setup: Selected Tasks','').Split(',')
        $old.Dispose()
        if ($env:SRA_UPGRADE -eq 'true' -and $tasks -contains 'addtopath') {
            Set-InstallerValue $app 'AddedPath' 1 DWord
        }
    }
    Set-InstallerValue $app InstallLocation $root
    Set-InstallerValue $app Version $env:SRA_VERSION
    Set-InstallerValue $arp DisplayName StarRailAssistant
    Set-InstallerValue $arp DisplayVersion $env:SRA_VERSION
    Set-InstallerValue $arp Publisher Shasnow
    Set-InstallerValue $arp URLInfoAbout 'https://starrailassistant.top/'
    Set-InstallerValue $arp InstallLocation $root
    Set-InstallerValue $arp DisplayIcon $exe
    Set-InstallerValue $arp UninstallString ('"' + $uninstaller + '" --uninstall')
    Set-InstallerValue $arp QuietUninstallString ('"' + $uninstaller + '" --uninstall /VERYSILENT /SUPPRESSMSGBOXES /NORESTART')
    Set-InstallerValue $arp ModifyPath ('"' + $uninstaller + '" --modify')
    Set-InstallerValue $arp NoModify $null
    Set-InstallerValue $arp NoRepair 1 DWord
    if ($env:SRA_UPGRADE -ne 'true') {
        Add-InstallerShortcut $menu
        if ($env:SRA_DESKTOP -eq 'true') { Add-InstallerShortcut $desktop }
        if ($env:SRA_PATH -eq 'true') { Update-InstallerPath $false }
    }
} catch {
    foreach ($file in $links) { [IO.File]::Delete($file) }
    $changes.Reverse()
    foreach ($c in $changes) {
        $key = $machine.CreateSubKey($c[0])
        if ($null -eq $c[2]) { $key.DeleteValue($c[1],$false) }
        else { $key.SetValue($c[1],$c[2],$c[3]) }
        $key.Dispose()
    }
    foreach ($file in $removedLinks.Keys) { [IO.File]::WriteAllBytes($file,$removedLinks[$file]) }
    foreach ($sub in $created) {
        $key = $machine.OpenSubKey($sub)
        if ($null -ne $key) {
            $empty = !$key.ValueCount -and !$key.SubKeyCount
            $key.Dispose()
            if ($empty) { $machine.DeleteSubKey($sub,$false) }
        }
    }
    throw
}

