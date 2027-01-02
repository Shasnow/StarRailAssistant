# 从 package.py 生成的完整 ZIP 构建单文件安装器。构建过程不修改源码。
[CmdletBinding()]
param(
    [string]$Version,
    [string]$Archive,
    [string]$OutputDirectory = (Join-Path $PSScriptRoot 'output')
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$expected = 'v' + (Get-Content (Join-Path $root 'package.json') -Raw | ConvertFrom-Json).version
if (!$Version) { $Version = $expected }
if ($Version -cne $expected) { throw "版本不一致：$Version / $expected" }
if (!$Archive) { $Archive = Join-Path $root "StarRailAssistant_$Version.zip" }
$archivePath = (Resolve-Path -LiteralPath $Archive).Path
$destination = [IO.Directory]::CreateDirectory($OutputDirectory).FullName
$setup = Join-Path $destination "StarRailAssistant_${Version}_Setup.exe"
$packed = Join-Path $destination ([IO.Path]::GetRandomFileName())
$previous = $env:SRA_PAYLOAD
$env:SRA_PAYLOAD = $packed
Push-Location (Join-Path $PSScriptRoot 'installer')
try {
    # 构建期间禁止改写压缩包，保证编译进程序的摘要与追加的数据一致
    $payload = [IO.File]::OpenRead($archivePath)
    try {
        $zip = [IO.Compression.ZipArchive]::new($payload, [IO.Compression.ZipArchiveMode]::Read, $true)
        try {
            foreach ($name in 'SRA.exe','SRA-cli.exe','manifest.md5.json','LICENSE','SRACore/util/const.py') {
                if (!$zip.GetEntry($name)) { throw "完整安装包缺少 $name" }
            }
            $reader = [IO.StreamReader]::new($zip.GetEntry('SRACore/util/const.py').Open())
            try {
                if ($reader.ReadToEnd() -notmatch '(?m)^VERSION\s*=\s*"([^"]+)"' -or "v$($Matches[1])" -cne $Version) {
                    throw '压缩包版本与项目版本不一致'
                }
            } finally { $reader.Dispose() }
        } finally { $zip.Dispose() }
        $uninstall = cargo build --manifest-path ../uninstall/Cargo.toml --release --locked --target-dir target --message-format=json-render-diagnostics
        if ($LASTEXITCODE) { throw '卸载器构建失败' }
        $uninstallExe = $uninstall | ForEach-Object { $_ | ConvertFrom-Json } |
            Where-Object { $_.target.name -eq 'uninstall' -and $_.executable } |
            Select-Object -Last 1 -ExpandProperty executable
        if (!$uninstallExe) { throw '未找到卸载器程序' }
        python (Join-Path $PSScriptRoot 'pack_payload.py') $archivePath $uninstallExe $packed
        if ($LASTEXITCODE) { throw 'LZMA2 固实压缩失败' }
        $solid = [IO.File]::OpenRead($packed)
        $artifacts = cargo build --release --locked --message-format=json-render-diagnostics
        if ($LASTEXITCODE) { throw 'Cargo 构建失败' }
        $stub = $artifacts | ForEach-Object { $_ | ConvertFrom-Json } |
            Where-Object { $_.target.name -eq 'installer' -and $_.executable } |
            Select-Object -Last 1 -ExpandProperty executable
        if (!$stub) { throw '未找到安装器程序' }
        $tmp = Join-Path $destination ([IO.Path]::GetRandomFileName())
        try {
            [IO.File]::Copy($stub,$tmp)
            $out = [IO.File]::Open($tmp,[IO.FileMode]::Append)
            try { $solid.CopyTo($out) } finally { $out.Dispose() }
            Move-Item -LiteralPath $tmp -Destination $setup -Force
        } finally { if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) } }
    } finally { $payload.Dispose() }
} finally {
    Pop-Location
    $env:SRA_PAYLOAD = $previous
    if ($solid) { $solid.Dispose() }
    if ([IO.File]::Exists($packed)) { [IO.File]::Delete($packed) }
}
Get-Item -LiteralPath $setup

