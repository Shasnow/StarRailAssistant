[CmdletBinding()]
param([string]$DataRoot = (Join-Path $env:APPDATA 'SRA\currency_wars_plus_s2'))
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$root = (Resolve-Path -LiteralPath $DataRoot).Path.TrimEnd('\')
$prefix = $root + '\'
function Test-OwnedFile($file) {
    if (!$file.FullName.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { return $false }
    $current = $file
    while ($current -and $current.FullName -ne $root) {
        if ($current.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
        $current = if ($current -is [IO.FileInfo]) { $current.Directory } else { $current.Parent }
    }
    return $null -ne $current
}
$files = @(foreach ($folder in @('diagnostics', 'logs')) {
    $path = Join-Path $root $folder
    if (Test-Path -LiteralPath $path) {
        Get-ChildItem -LiteralPath $path -File -Recurse | Where-Object {
            $_.Extension -in @('.png','.json','.jsonl','.log','.txt') -and (Test-OwnedFile $_)
        }
    }
})
$output = Join-Path $root 'support'
New-Item -ItemType Directory -Path $output -Force | Out-Null
$archivePath = Join-Path $output ('currency-wars-diagnostics-' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8) + '.zip')
$archive = [IO.Compression.ZipFile]::Open($archivePath, [IO.Compression.ZipArchiveMode]::Create)
$selected = [Collections.Generic.List[string]]::new()
$total = 0L
try {
    foreach ($file in ($files | Sort-Object LastWriteTimeUtc -Descending)) {
        if ($selected.Count -ge 48) { break }
        if ($file.Length -gt 24MB - $total) { continue }
        $relative = $file.FullName.Substring($prefix.Length).Replace('\','/')
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive,$file.FullName,$relative,[IO.Compression.CompressionLevel]::Optimal) | Out-Null
        $selected.Add($relative)
        $total += $file.Length
    }
    $entry = $archive.CreateEntry('manifest.json')
    $writer = [IO.StreamWriter]::new($entry.Open(),[Text.UTF8Encoding]::new($false))
    try { $writer.Write((@{version=1;files=@($selected);uncompressed_bytes=$total;max_files=48;max_bytes=24MB;excludes=@('host settings','credentials','game saves')} | ConvertTo-Json -Depth 4)) }
    finally { $writer.Dispose() }
} finally { $archive.Dispose() }
Write-Output $archivePath
