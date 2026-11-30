param([string] $SupportUrl = '')

$ErrorActionPreference = 'Stop'

$repository = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$output = Join-Path $repository 'dist'
$work = Join-Path $repository 'build'
$stage = Join-Path $work ('desktop-package-' + [Guid]::NewGuid().ToString('N'))
$app = Join-Path $stage 'Queryroom'
$archive = Join-Path $output 'Queryroom-Windows-x64.zip'

if ([System.Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture -ne 'X64') {
    throw 'Build this x64 bundle from 64-bit PowerShell on Windows.'
}
foreach ($directory in @($output, $work)) {
    if ((Test-Path -LiteralPath $directory) -and
        ((Get-Item -LiteralPath $directory).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "The build directory must be a regular directory. Check $directory."
    }
}

Push-Location $repository
try {
    $null = New-Item -ItemType Directory -Path $output,$stage -Force
    npm ci --prefix frontend
    if ($LASTEXITCODE -ne 0) { throw 'Unable to install frontend dependencies.' }
    npm run build --prefix frontend
    if ($LASTEXITCODE -ne 0) { throw 'Unable to build the frontend.' }

    $env:UV_CACHE_DIR = Join-Path $repository '.uv-cache'
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $work 'pyinstaller-cache'
    $arguments = @(
        '--name', 'Queryroom',
        '--onedir', '--windowed', '--noconfirm',
        '--distpath', $stage,
        '--workpath', (Join-Path $work 'pyinstaller'),
        '--specpath', $work,
        '--paths', $repository,
        '--add-data', ((Join-Path $repository 'frontend/dist') + ':web'),
        '--add-data', ((Join-Path $repository 'migrations') + ':migrations'),
        '--collect-binaries', 'psycopg_binary',
        '--hidden-import', 'psycopg_binary.pq',
        '--hidden-import', 'psycopg_binary._psycopg',
        '--collect-data', 'webview',
        '--hidden-import', 'webview.platforms.winforms',
        '--hidden-import', 'webview.platforms.edgechromium',
        '--hidden-import', 'sqlalchemy.dialects.postgresql.psycopg',
        '--hidden-import', 'sqlalchemy.dialects.mysql.asyncmy',
        '--hidden-import', 'sqlalchemy.dialects.sqlite.aiosqlite',
        '--hidden-import', 'aiosqlite',
        '--hidden-import', 'sqlglot.dialects.postgres',
        '--hidden-import', 'sqlglot.dialects.mysql',
        '--hidden-import', 'uvicorn.protocols.http.h11_impl',
        '--hidden-import', 'uvicorn.lifespan.on',
        (Join-Path $repository 'scripts/desktop.py')
    )
    uv run --locked --python 3.12 --extra desktop --with 'pyinstaller==6.22.0' --with 'pywebview==6.1' pyinstaller @arguments
    if ($LASTEXITCODE -ne 0) { throw 'Unable to bundle the Windows desktop application.' }

    Copy-Item -LiteralPath 'WINDOWS_DESKTOP.md' -Destination $app
    Copy-Item -LiteralPath 'scripts/Start-Local.cmd' -Destination $app
    Copy-Item -LiteralPath 'scripts/Start-Browser.cmd' -Destination $app
    if ($SupportUrl) {
        $endpoint = $null
        if (-not [Uri]::TryCreate($SupportUrl, [UriKind]::Absolute, [ref]$endpoint) -or
            $endpoint.Scheme -ne 'https' -or $endpoint.UserInfo -or $endpoint.Query -or $endpoint.Fragment) {
            throw 'SupportUrl must be an HTTPS URL without credentials, query, or fragment.'
        }
        Set-Content -LiteralPath (Join-Path $app 'support-url.txt') -Value $endpoint.AbsoluteUri -Encoding utf8NoBOM
    }
    $installedBytes = (Get-ChildItem -LiteralPath $app -Recurse -File -Force | Measure-Object -Property Length -Sum).Sum
    $candidate = Join-Path $stage 'Queryroom-Windows-x64.zip'
    Compress-Archive -LiteralPath $app -DestinationPath $candidate
    Move-Item -LiteralPath $candidate -Destination $archive -Force
    $archiveBytes = (Get-Item -LiteralPath $archive).Length
    Write-Output ("{0} ({1:N1} MiB download, {2:N1} MiB extracted)" -f $archive, ($archiveBytes / 1MB), ($installedBytes / 1MB))
    $resolvedStage = (Resolve-Path -LiteralPath $stage).Path
    if ((Split-Path -Parent $resolvedStage) -eq (Resolve-Path -LiteralPath $work).Path -and
        (Split-Path -Leaf $resolvedStage) -like 'desktop-package-*') {
        Remove-Item -LiteralPath $resolvedStage -Recurse -Force -ErrorAction Continue
    }
} finally {
    Pop-Location
}
