param(
    [switch]$SkipFrontend,
    [switch]$SkipInstall
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

try {
    $python = Resolve-RailMindPython
    Assert-RailMindPythonVersion -Python $python

    if (-not $SkipInstall) {
        Write-Host '安装锁定 Python 依赖...'
        & $python -m pip install --disable-pip-version-check -r (Join-Path $root 'backend\requirements.txt')
        if ($LASTEXITCODE -ne 0) {
            throw 'Python 依赖安装失败'
        }
    }

    Push-Location (Join-Path $root 'backend')
    try {
        & $python -m app.database.migrate
        if ($LASTEXITCODE -ne 0) {
            throw '数据库迁移失败'
        }
        & $python -m app.railway.seed
        if ($LASTEXITCODE -ne 0) {
            throw '模拟铁路数据初始化失败'
        }
        & $python -m app.trips.seed
        if ($LASTEXITCODE -ne 0) {
            throw '模拟乘车人初始化失败'
        }
        & $python -m app.rag.import_knowledge
        if ($LASTEXITCODE -ne 0) {
            throw '铁路知识导入失败'
        }
        & $python -m app.core.startup
        if ($LASTEXITCODE -ne 0) {
            throw '启动检查未通过'
        }
    }
    finally {
        Pop-Location
    }

    if (-not $SkipFrontend) {
        $npm = Resolve-RailMindNpm
        Push-Location (Join-Path $root 'frontend')
        try {
            & $npm ci
            if ($LASTEXITCODE -ne 0) {
                throw '前端依赖安装失败'
            }
            & $npm run build
            if ($LASTEXITCODE -ne 0) {
                throw '前端生产构建失败'
            }
        }
        finally {
            Pop-Location
        }
    }

    Write-Host 'RailMind 初始化完成。运行 scripts\start.ps1 启动本地服务。'
    exit 0
}
catch {
    Write-Host "初始化失败：$($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
