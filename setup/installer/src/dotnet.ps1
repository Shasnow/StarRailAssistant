$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$data = Invoke-RestMethod -Uri 'https://builds.dotnet.microsoft.com/dotnet/release-metadata/10.0/releases.json' -TimeoutSec 30
$version = $data.'latest-runtime'
if ($version -notmatch '^10\.0\.\d+$') { throw 'Invalid .NET version' }
$runtime = $data.releases.runtime | Where-Object version -eq $version | Select-Object -First 1
$file = $runtime.files | Where-Object { $_.rid -eq 'win-x64' -and $_.url -like '*.exe' } | Select-Object -First 1
$url = "https://builds.dotnet.microsoft.com/dotnet/Runtime/$version/dotnet-runtime-$version-win-x64.exe"
if ($file.url -ne $url -or $file.hash -notmatch '^[0-9a-f]{128}$') { throw 'Invalid .NET metadata' }
$path = $env:SRA_RUNTIME
Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $path -TimeoutSec 300
if ((Get-FileHash -LiteralPath $path -Algorithm SHA512).Hash -ne $file.hash) { throw 'Invalid .NET SHA-512' }
$sig = Get-AuthenticodeSignature -LiteralPath $path
if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch '^CN=(\.NET|Microsoft Corporation), O=Microsoft Corporation,') { throw 'Invalid Microsoft signature' }
$process = Start-Process -FilePath $path -Verb RunAs -ArgumentList '/install /quiet /norestart' -PassThru -Wait
if ($process.ExitCode -notin 0,3010) { throw "Runtime setup failed ($($process.ExitCode))" }
