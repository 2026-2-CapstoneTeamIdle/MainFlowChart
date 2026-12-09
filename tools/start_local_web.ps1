$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $repoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw 'Windows Python 가상환경이 없습니다. 먼저 uv sync --locked를 실행하세요.'
}

$bridgeHealthy = $false
try {
    $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8769/health' -TimeoutSec 2
    $bridgeHealthy = $health.service -eq 'mainflow-folder-bridge' -and $health.version -eq '6' -and $health.workspace -eq (Join-Path $repoRoot 'workspace')
    if (-not $bridgeHealthy -and $health.service -eq 'mainflow-folder-bridge' -and $health.workspace -eq (Join-Path $repoRoot 'workspace')) {
        $listener = Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort 8769 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($listener) {
            Stop-Process -Id $listener.OwningProcess -Force
            Start-Sleep -Seconds 1
        }
    }
} catch {
    $bridgeHealthy = $false
}
if (-not $bridgeHealthy) {
    Start-Process -FilePath $pythonPath -ArgumentList @((Join-Path $repoRoot 'CI\CD\LocalWeb\host_folder_bridge.py')) -WorkingDirectory $repoRoot -WindowStyle Hidden | Out-Null
    Start-Sleep -Seconds 1
    $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8769/health' -TimeoutSec 2
    if ($health.service -ne 'mainflow-folder-bridge' -or $health.version -ne '6' -or $health.workspace -ne (Join-Path $repoRoot 'workspace')) {
        throw 'Windows 파일 탐색기 브리지를 시작하지 못했습니다.'
    }
}

Push-Location $repoRoot
try {
    $composeArgs = @()
    $envFile = Join-Path $repoRoot '.env'
    if (Test-Path -LiteralPath $envFile -PathType Leaf) {
        $composeArgs += @('--env-file', $envFile)
    }
    docker compose @composeArgs -f 'CI/CD/LocalWeb/compose.yaml' up --build -d
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose 빌드에 실패했습니다. 종료 코드: $LASTEXITCODE"
    }
} finally {
    Pop-Location
}
