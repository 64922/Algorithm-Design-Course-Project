param(
    [switch]$SkipE2E
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$script:CheckResults = @()
$script:CheckSkipped = @()
$script:CheckFailed = $false

function Run-NativeCheck {
    param(
        [string]$Name,
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$WorkingDirectory
    )
    Write-Host ''
    Write-Host "==> $Name"
    $code = 1
    Push-Location $WorkingDirectory
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $FilePath @Arguments
        $code = $LASTEXITCODE
    }
    catch {
        Write-Host "执行异常：$($_.Exception.Message)"
        $code = 1
    }
    finally {
        $ErrorActionPreference = $previous
        Pop-Location
    }
    if ($code -eq 0) {
        $script:CheckResults += [pscustomobject]@{ Name = $Name; Status = '通过' }
    }
    else {
        $script:CheckResults += [pscustomobject]@{ Name = $Name; Status = "失败（退出码 $code）" }
        $script:CheckFailed = $true
    }
}

function Add-SkippedCheck {
    param([string]$Name, [string]$Reason)
    $script:CheckSkipped += "$Name（$Reason）"
}

$python = $null
try {
    $python = Resolve-RailMindPython
    Assert-RailMindPythonVersion -Python $python
}
catch {
    Write-Host "后端环境不可用：$($_.Exception.Message)" -ForegroundColor Red
    $python = $null
}

if ($python) {
    $backendDir = Join-Path $root 'backend'
    Run-NativeCheck -Name 'Ruff 静态检查' -FilePath $python -Arguments @('-m', 'ruff', 'check', 'app', 'tests') -WorkingDirectory $backendDir
    Run-NativeCheck -Name 'mypy 类型检查' -FilePath $python -Arguments @('-m', 'mypy', 'app') -WorkingDirectory $backendDir
    Run-NativeCheck -Name 'pytest 与 HTTPX 接口测试' -FilePath $python -Arguments @('-m', 'pytest') -WorkingDirectory $backendDir
    $ruffConfig = Join-Path $backendDir 'pyproject.toml'
    Run-NativeCheck -Name 'Ruff 静态检查（experiments）' -FilePath $python -Arguments @('-m', 'ruff', 'check', '--config', $ruffConfig, 'experiments/nlp', 'experiments/railway', 'experiments/planning', 'experiments/retrieval') -WorkingDirectory $root
    Run-NativeCheck -Name 'pytest NLP 离线实验' -FilePath $python -Arguments @('-m', 'pytest', 'experiments/nlp/tests', '-q') -WorkingDirectory $root
    Run-NativeCheck -Name 'pytest 铁路数据源验证' -FilePath $python -Arguments @('-m', 'pytest', 'experiments/railway/tests', '-q') -WorkingDirectory $root
    Run-NativeCheck -Name 'pytest 规划搜索离线实验' -FilePath $python -Arguments @('-m', 'pytest', 'experiments/planning/tests', '-q') -WorkingDirectory $root
    Run-NativeCheck -Name 'pytest RAG 检索评测实验' -FilePath $python -Arguments @('-m', 'pytest', 'experiments/retrieval/tests', '-q') -WorkingDirectory $root
}
else {
    foreach ($name in @('Ruff 静态检查', 'mypy 类型检查', 'pytest 与 HTTPX 接口测试', 'Ruff 静态检查（experiments）', 'pytest NLP 离线实验', 'pytest 铁路数据源验证', 'pytest 规划搜索离线实验', 'pytest RAG 检索评测实验')) {
        $script:CheckResults += [pscustomobject]@{ Name = $name; Status = '未执行（环境不可用）' }
    }
    $script:CheckFailed = $true
}

$npm = $null
try {
    $npm = Resolve-RailMindNpm
}
catch {
    Write-Host "前端工具不可用：$($_.Exception.Message)" -ForegroundColor Red
    $npm = $null
}

$buildPassed = $false
if ($npm) {
    $frontendDir = Join-Path $root 'frontend'
    $packageJson = Get-Content -LiteralPath (Join-Path $frontendDir 'package.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $scriptNames = @($packageJson.scripts.PSObject.Properties.Name)

    if ($scriptNames -contains 'lint') {
        Run-NativeCheck -Name 'ESLint 静态检查' -FilePath $npm -Arguments @('run', 'lint') -WorkingDirectory $frontendDir
    }
    else {
        $script:CheckResults += [pscustomobject]@{ Name = 'ESLint 静态检查'; Status = '失败（package.json 缺少 lint 脚本）' }
        $script:CheckFailed = $true
    }

    Run-NativeCheck -Name 'TypeScript 类型检查' -FilePath $npm -Arguments @('exec', '--', 'tsc', '--noEmit') -WorkingDirectory $frontendDir

    if ($scriptNames -contains 'test') {
        Run-NativeCheck -Name 'Vitest 单元测试' -FilePath $npm -Arguments @('test') -WorkingDirectory $frontendDir
    }
    else {
        $script:CheckResults += [pscustomobject]@{ Name = 'Vitest 单元测试'; Status = '失败（package.json 缺少 test 脚本）' }
        $script:CheckFailed = $true
    }

    $buildIndex = $script:CheckResults.Count
    Run-NativeCheck -Name 'Vite 生产构建' -FilePath $npm -Arguments @('run', 'build') -WorkingDirectory $frontendDir
    $buildResult = $script:CheckResults[$buildIndex]
    if ($buildResult.Status -eq '通过') {
        $buildPassed = $true
    }
}
else {
    foreach ($name in @('ESLint 静态检查', 'TypeScript 类型检查', 'Vitest 单元测试', 'Vite 生产构建')) {
        $script:CheckResults += [pscustomobject]@{ Name = $name; Status = '未执行（环境不可用）' }
    }
    $script:CheckFailed = $true
}

$visualChecks = @(
    @{ Name = 'Playwright 首页与端到端（preview.py）'; Script = 'frontend/tests/preview.py' },
    @{ Name = 'Playwright 对话回归（chat.py）'; Script = 'frontend/tests/chat.py' },
    @{ Name = 'Playwright 规划工作台（planner.py）'; Script = 'frontend/tests/planner.py' },
    @{ Name = 'Playwright 方案对比（comparison.py）'; Script = 'frontend/tests/comparison.py' },
    @{ Name = 'Playwright 我的行程（trips.py）'; Script = 'frontend/tests/trips.py' },
    @{ Name = 'Playwright 订单、知识与实验室（studio.py）'; Script = 'frontend/tests/studio.py' },
    @{ Name = 'Playwright 会话持久化与历史管理（conversations.py）'; Script = 'frontend/tests/conversations.py' },
    @{ Name = 'Playwright DeepSeek 流式对话（streaming.py）'; Script = 'frontend/tests/streaming.py' },
    @{ Name = 'Playwright 官方铁路知识库（knowledge.py）'; Script = 'frontend/tests/knowledge.py' },
    @{ Name = 'Playwright 本地语音输入（voice.py）'; Script = 'frontend/tests/voice.py' },
    @{ Name = 'Playwright 分支与断线恢复（branch_recovery.py）'; Script = 'frontend/tests/branch_recovery.py' },
    @{ Name = 'Playwright 知识问答与可信引用（knowledge_qa.py）'; Script = 'frontend/tests/knowledge_qa.py' },
    @{ Name = 'Playwright 分支审查回归（w07_review_fixes.py）'; Script = 'frontend/tests/w07_review_fixes.py' },
    @{ Name = 'Playwright 正式行程画布（w08_plan_canvas.py）'; Script = 'frontend/tests/w08_plan_canvas.py' },
    @{ Name = 'Playwright 方案对比与组合采用（w09_compare.py）'; Script = 'frontend/tests/w09_compare.py' },
    @{ Name = 'Playwright 插问知识保留画布（w09_knowledge_canvas.py）'; Script = 'frontend/tests/w09_knowledge_canvas.py' },
    @{ Name = 'Playwright 订单中心购票与查询（w10_orders.py）'; Script = 'frontend/tests/w10_orders.py' },
    @{ Name = 'Playwright 我的行程持久化管理（w10_trips.py）'; Script = 'frontend/tests/w10_trips.py' },
    @{ Name = 'Playwright 算法实验室真实数据（w11_lab.py）'; Script = 'frontend/tests/w11_lab.py' },
    @{ Name = 'Playwright 订单中心模拟退票（w11_refund.py）'; Script = 'frontend/tests/w11_refund.py' },
    @{ Name = 'Playwright 订单中心模拟改签（w12_change.py）'; Script = 'frontend/tests/w12_change.py' },
    @{ Name = 'Playwright 旅行足迹（w13_footprints.py）'; Script = 'frontend/tests/w13_footprints.py' },
    @{ Name = 'Playwright 全系统完整旅程（w14_journey.py）'; Script = 'frontend/tests/w14_journey.py' }
)

if ($SkipE2E) {
    foreach ($check in $visualChecks) {
        Add-SkippedCheck -Name $check.Name -Reason '-SkipE2E'
    }
    $script:CheckFailed = $true
}
elseif (-not $python) {
    foreach ($check in $visualChecks) {
        $script:CheckResults += [pscustomobject]@{ Name = $check.Name; Status = '未执行（环境不可用）' }
    }
    $script:CheckFailed = $true
}
elseif (-not $buildPassed) {
    foreach ($check in $visualChecks) {
        Add-SkippedCheck -Name $check.Name -Reason '前端构建未通过'
    }
}
else {
    foreach ($check in $visualChecks) {
        Run-NativeCheck -Name $check.Name -FilePath $python -Arguments @($check.Script) -WorkingDirectory $root
    }
}

Write-Host ''
Write-Host '===== 检查汇总 ====='
foreach ($result in $script:CheckResults) {
    Write-Host "[$($result.Status)] $($result.Name)"
}
foreach ($item in $script:CheckSkipped) {
    Write-Host "[未执行] $item"
}

if ($script:CheckFailed) {
    Write-Host '检查结果：存在失败或未完成的必需项' -ForegroundColor Red
    exit 1
}
Write-Host '检查结果：全部已执行检查通过'
exit 0
