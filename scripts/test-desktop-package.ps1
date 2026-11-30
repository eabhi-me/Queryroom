param(
    [string] $Archive = (Join-Path $PSScriptRoot '..\dist\Queryroom-Windows-x64.zip'),
    [switch] $WithWindow
)

$ErrorActionPreference = 'Stop'
$temporary = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).Path
$scratch = Join-Path $temporary ('queryroom-package-test-' + [Guid]::NewGuid().ToString('N'))
$profile = Join-Path $scratch 'profile'
$process = $null

function Get-LoopbackPort {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $listener.Start()
    try { return $listener.LocalEndpoint.Port } finally { $listener.Stop() }
}

function Show-Diagnostic {
    $diagnostic = Join-Path $profile 'startup-error.txt'
    if (Test-Path -LiteralPath $diagnostic) { Get-Content -LiteralPath $diagnostic }
}

function Assert-LocalWorkspace {
    $port = Get-LoopbackPort
    $script:process = Start-Process -FilePath $exe -WindowStyle Hidden -PassThru -ArgumentList @(
        '--headless', '--port', $port, '--data-dir', ('"' + $profile + '"')
    )
    try {
        $origin = "http://127.0.0.1:$port"
        $healthy = $false
        for ($attempt = 0; $attempt -lt 40 -and -not $process.HasExited; $attempt++) {
            try {
                $health = Invoke-RestMethod -Uri "$origin/api/health" -TimeoutSec 2
                if ($health.status -eq 'ok') { $healthy = $true; break }
            } catch { Start-Sleep -Milliseconds 350 }
        }
        if (-not $healthy) { Show-Diagnostic; throw 'The packaged API did not start.' }
        if (-not (Test-Path -LiteralPath (Join-Path $profile 'workspace.sqlite3'))) {
            throw 'The packaged app did not create a SQLite workspace.'
        }
        $line = (Get-Content -LiteralPath (Join-Path $profile '.env')) -match '^BOOTSTRAP_PASSWORD=' |
            Select-Object -First 1
        if (-not $line) { throw 'The packaged app did not initialize a local administrator.' }
        $login = @{
            Uri = "$origin/api/session"
            Method = 'Post'
            ContentType = 'application/json'
            Body = @{ username = 'admin'; password = $line.Substring('BOOTSTRAP_PASSWORD='.Length) } | ConvertTo-Json
            Headers = @{ 'X-Workspace-Request' = 'web' }
        }
        $user = Invoke-RestMethod @login
        if ($user.desktop_storage -ne 'local') { throw 'The packaged app did not select SQLite by default.' }
    } finally {
        if (-not $process.HasExited) { Stop-Process -Id $process.Id; $null = $process.WaitForExit(5000) }
    }
}

try {
    Expand-Archive -LiteralPath $Archive -DestinationPath $scratch
    $exe = Join-Path $scratch 'Queryroom\Queryroom.exe'
    Assert-LocalWorkspace
    Write-Output 'Fresh Windows profile started in SQLite with no database setup.'

    $config = Join-Path $profile '.env'
    $unavailable = Get-LoopbackPort
    (Get-Content -LiteralPath $config) | Where-Object { $_ -notmatch '^(QUERYROOM_WORKSPACE|DATABASE_URL|REDIS_URL)=' } |
        Set-Content -LiteralPath $config -Encoding utf8NoBOM
    Add-Content -LiteralPath $config -Value @(
        "DATABASE_URL=postgresql+psycopg://old:old@127.0.0.1:$($unavailable)/workspace",
        "REDIS_URL=redis://127.0.0.1:$unavailable/0"
    )
    $settingsHash = (Get-FileHash -LiteralPath $config).Hash
    Assert-LocalWorkspace
    if ($settingsHash -ne (Get-FileHash -LiteralPath $config).Hash) { throw 'Startup changed the saved settings.' }
    Write-Output 'An older profile with a saved PostgreSQL URL and unavailable Redis still opened SQLite.'

    if ($WithWindow) {
        $process = Start-Process -FilePath $exe -WindowStyle Hidden -PassThru -ArgumentList @(
            '--check-desktop', '--port', (Get-LoopbackPort), '--data-dir', ('"' + $profile + '"')
        )
        if (-not $process.WaitForExit(52000) -or $process.ExitCode -ne 0) {
            Show-Diagnostic
            throw 'The desktop window did not render the signed-in workspace.'
        }
        Write-Output 'The packaged Windows desktop window rendered and signed in to SQLite.'
    }
} finally {
    if ($process -and -not $process.HasExited) { Stop-Process -Id $process.Id -ErrorAction SilentlyContinue }
    $actual = (Resolve-Path -LiteralPath $scratch -ErrorAction SilentlyContinue).Path
    if ($actual -and (Split-Path -Parent $actual) -eq $temporary -and (Split-Path -Leaf $actual) -like 'queryroom-package-test-*') {
        Remove-Item -LiteralPath $actual -Recurse -Force -ErrorAction Continue
    }
}
