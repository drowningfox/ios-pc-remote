# Keep all changes inside this installation's virtual environment.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root ".venv"
$python = Join-Path $venv "Scripts\python.exe"
$requirements = Join-Path $root "requirements.txt"

if (-not (Test-Path -LiteralPath $python)) {
    $probe = "import sys; print(sys.executable) if sys.version_info >= (3, 11) else sys.exit(1)"
    $systemPython = $null
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $systemPython = & py -3 -I -c $probe
    }
    if (-not $systemPython -and (Get-Command python -ErrorAction SilentlyContinue)) {
        $systemPython = & python -I -c $probe
    }
    if (-not $systemPython -or -not (Test-Path -LiteralPath $systemPython)) {
        throw "请先安装 Python 3.11 或更高版本，再重新启动。"
    }
    & $systemPython -I -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "无法创建项目虚拟环境。" }
}

& $python -I -B -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) and sys.prefix != sys.base_prefix else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "需要 Python 3.11 或更高版本。请停止服务并将旧 .venv 改名备份，再重新启动。"
}

# Ask pip to check the complete lock offline, including transitive dependencies.
$install = @("-I", "-B", "-m", "pip", "--disable-pip-version-check", "--no-input",
             "install", "--only-binary=:all:", "--require-hashes", "-r", $requirements)
$ErrorActionPreference = "Continue"
$report = & $python @install --isolated --dry-run --no-index --quiet --report - 2>$null
$needsInstall = $LASTEXITCODE -ne 0
$ErrorActionPreference = "Stop"
if (-not $needsInstall -and ($report | Out-String | ConvertFrom-Json).install.Count -eq 0) { return }

$server = Join-Path $root "server.py"
$running = Get-CimInstance -ClassName Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($server, [StringComparison]::OrdinalIgnoreCase) -ge 0 }
if ($running) { throw "需更新依赖。请先停止本目录的服务，再重新启动。" }

Write-Host "正在安装并校验本项目的依赖…" -ForegroundColor Cyan
& $python @install
if ($LASTEXITCODE -ne 0) { throw "依赖安装失败，服务未启动。" }
& $python -I -B -m pip --disable-pip-version-check check
if ($LASTEXITCODE -ne 0) { throw "依赖版本不兼容，服务未启动。" }
