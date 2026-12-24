[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$venvDir = Join-Path $root ".venv"
$pyExe = Join-Path $venvDir "Scripts\python.exe"
$pywExe = Join-Path $venvDir "Scripts\pythonw.exe"
$serverPy = Join-Path $root "server.py"
$reqFile = Join-Path $root "requirements.txt"

function Find-SystemPython {
    # Prefer Python 3.11 / 3.12 / 3.10 via py launcher for guaranteed prebuilt wheels, then fall back to python
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @("-3.11", "-3.12", "-3.10", "-3")) {
            $out = & py $v -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path $out.Trim())) {
                return $out.Trim()
            }
        }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

if (-not (Test-Path $pyExe)) {
    $sysPy = Find-SystemPython
    if (-not $sysPy) {
        Write-Host "未检测到 Python，请先安装 Python 3.10 及以上版本 (https://www.python.org/downloads/)，安装时勾选 Add Python to PATH。" -ForegroundColor Red
        exit 1
    }
    Write-Host "首次运行，正在创建虚拟环境并安装依赖 (大约 30 到 60 秒)..." -ForegroundColor Cyan
    & $sysPy -m venv $venvDir
    & $pyExe -m pip install --upgrade pip -q
    & $pyExe -m pip install -r $reqFile
    if ($LASTEXITCODE -ne 0) { throw "依赖安装失败。" }
} else {
    # Existing virtual environments predate the TLS bootstrap.
    & $pyExe -c "import importlib.metadata as m,sys; sys.exit(0 if any(d.name.lower()=='cryptography' and int(d.version.split('.')[0])>=42 for d in m.distributions()) else 1)"
    if ($LASTEXITCODE -ne 0) {
        & $pyExe -m pip install "cryptography>=42"
        if ($LASTEXITCODE -ne 0) { throw "无法安装 HTTPS 证书组件。" }
    }
}

$port = 9520
$cfg = Join-Path $root "config.json"
if (Test-Path -LiteralPath $cfg) {
    $port = [int](Get-Content -LiteralPath $cfg -Raw -Encoding UTF8 | ConvertFrom-Json).port
}
if (-not (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) {
    $runner = if (Test-Path $pywExe) { $pywExe } else { $pyExe }
    Start-Process -FilePath $runner -ArgumentList "`"$serverPy`"" -WorkingDirectory $root -WindowStyle Hidden
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) { break }
    }
}

# Verify HTTPS against this installation's public certificate before pairing.
& $pyExe $serverPy --pair
if ($LASTEXITCODE -ne 0) { throw "无法生成配对码。请确认服务已更新并重启。" }
$qrPath = Join-Path $root "login-qr.png"
Write-Host "一次性配对二维码已保存到 $qrPath" -ForegroundColor Green
Write-Host "仅在手机信任本机证书后扫码。重新运行 start.bat 可刷新二维码。"
Invoke-Item -LiteralPath $qrPath
