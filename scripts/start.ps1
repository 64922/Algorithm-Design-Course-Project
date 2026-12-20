param(
    [ValidateSet('prod', 'dev')]
    [string]$Mode = 'prod',
    [switch]$NoBrowser,
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$probeScript = Join-Path $PSScriptRoot 'health_probe.py'

try {
    $python = Resolve-RailMindPython
    Assert-RailMindPythonVersion -Python $python

    $port = 8000
    $frontendDist = Join-Path $root 'frontend\dist'
    Push-Location (Join-Path $root 'backend')
    try {
        & $python -m app.core.startup
        if ($LASTEXITCODE -ne 0) {
            throw '启动检查未通过，请先修复上述问题'
        }
        $configText = @(& $python -c "from app.core.config import Settings; s = Settings(); print(s.port); print(s.frontend_dist)")
        if ($LASTEXITCODE -ne 0 -or $configText.Count -lt 2) {
            throw '读取配置失败'
        }
        $port = [int]$configText[-2]
        $frontendDist = [string]$configText[-1]
    }
    finally {
        Pop-Location
    }

    if ($Mode -eq 'prod') {
        $indexPath = Join-Path $frontendDist 'index.html'
        if (-not (Test-Path -LiteralPath $indexPath -PathType Leaf)) {
            throw '未找到前端生产构建，请运行 scripts\setup.ps1 或 cd frontend 后执行 npm run build'
        }
    }
    if ($Mode -eq 'dev') {
        if (-not (Test-Path -LiteralPath (Join-Path $root 'frontend\node_modules'))) {
            throw '未找到前端依赖，请运行 scripts\setup.ps1 或 cd frontend 后执行 npm ci'
        }
    }

    if ($CheckOnly) {
        Write-Host "启动检查通过（$Mode）"
        exit 0
    }

    $backendUrl = "http://127.0.0.1:$port"
    $backend = Start-Process -FilePath $python `
        -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', "$port", '--workers', '1') `
        -WorkingDirectory (Join-Path $root 'backend') -PassThru -NoNewWindow
    $vite = $null
    try {
        & $python $probeScript "$backendUrl/api/health" --timeout 30
        if ($LASTEXITCODE -ne 0) {
            throw '后端健康检查失败'
        }
        $url = $backendUrl
        if ($Mode -eq 'dev') {
            $npm = Resolve-RailMindNpm
            $vite = Start-Process -FilePath $npm -ArgumentList @('run', 'dev') `
                -WorkingDirectory (Join-Path $root 'frontend') -PassThru -NoNewWindow
            $url = 'http://127.0.0.1:5173'
            & $python $probeScript "$url/api/health" --timeout 30
            if ($LASTEXITCODE -ne 0) {
                throw '开发服务器代理健康检查失败'
            }
        }
        Write-Host "RailMind 已启动：$url（单 Worker，仅监听 127.0.0.1）"
        if (-not $NoBrowser) {
            Start-Process $url
        }
        while (-not $backend.HasExited) {
            if ($vite -and $vite.HasExited) {
                break
            }
            Start-Sleep -Milliseconds 500
            $backend.Refresh()
            if ($vite) {
                $vite.Refresh()
            }
        }
        if ($backend.HasExited -and $backend.ExitCode -ne 0) {
            throw "后端进程已退出（退出码 $($backend.ExitCode)）"
        }
        if ($vite -and $vite.HasExited -and $vite.ExitCode -ne 0) {
            throw "前端开发服务器已退出（退出码 $($vite.ExitCode)）"
        }
    }
    finally {
        foreach ($process in @($vite, $backend)) {
            if ($process) {
                $process.Refresh()
                if (-not $process.HasExited) {
                    & taskkill.exe /PID $process.Id /T /F | Out-Null
                }
            }
        }
    }
    exit 0
}
catch {
    Write-Host "启动失败：$($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
