Set-StrictMode -Version Latest

try {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
}
catch {
}
$env:PYTHONIOENCODING = 'utf-8'

function Resolve-RailMindPython {
    $candidates = @()
    if ($env:RAILMIND_PYTHON) {
        $candidates += $env:RAILMIND_PYTHON
    }
    if ($env:CONDA_PREFIX -and (Split-Path -Leaf $env:CONDA_PREFIX) -eq 'railmind') {
        $candidates += (Join-Path $env:CONDA_PREFIX 'python.exe')
    }
    $conda = Get-Command conda -ErrorAction SilentlyContinue
    if ($conda -and $conda.Source) {
        $condaDir = Split-Path -Parent $conda.Source
        if ((Split-Path -Leaf $condaDir) -eq 'bin') {
            $condaRoot = Split-Path -Parent (Split-Path -Parent $condaDir)
        }
        else {
            $condaRoot = Split-Path -Parent $condaDir
        }
        $candidates += (Join-Path $condaRoot 'envs\railmind\python.exe')
    }
    $candidates += @(
        (Join-Path $env:USERPROFILE 'anaconda3\envs\railmind\python.exe'),
        (Join-Path $env:USERPROFILE 'miniconda3\envs\railmind\python.exe'),
        (Join-Path $env:USERPROFILE 'miniforge3\envs\railmind\python.exe'),
        'C:\ProgramData\anaconda3\envs\railmind\python.exe',
        'C:\ProgramData\miniconda3\envs\railmind\python.exe'
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw '未找到 railmind 独立 Conda 环境，请先执行 conda env create -f environment.yml'
}

function Resolve-RailMindNpm {
    foreach ($name in @('npm.cmd', 'npm')) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command -and $command.Source) {
            return $command.Source
        }
    }
    throw '未找到 npm，请安装 Node.js 后重试'
}

function Assert-RailMindPythonVersion {
    param([string]$Python)
    & $Python -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 11) else 1)"
    if ($LASTEXITCODE -ne 0) {
        throw 'railmind 环境需要 Python 3.11，请按 environment.yml 重建环境'
    }
}
