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
}

# Start server if port 9520 is not already listening
$busy = Get-NetTCPConnection -LocalPort 9520 -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    Write-Host "PC Remote LAN 已在后台运行 (端口 9520)。" -ForegroundColor Green
} else {
    $runner = if (Test-Path $pywExe) { $pywExe } else { $pyExe }
    Start-Process -FilePath $runner -ArgumentList "`"$serverPy`"" -WorkingDirectory $root -WindowStyle Hidden
    Start-Sleep -Seconds 2
    $check = Get-NetTCPConnection -LocalPort 9520 -State Listen -ErrorAction SilentlyContinue
    if (-not $check) {
        Write-Host "后台启动失败，请查看 logs\server.log。" -ForegroundColor Red
        exit 1
    }
    Write-Host "PC Remote LAN 已在后台启动 (端口 9520)。" -ForegroundColor Green
}

# Detect best LAN IPv4 address (exclude loopback, virtual VPN/WSL/Docker/APIPA adapters)
$lanIp = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object {
        $_.InterfaceAlias -notmatch "Loopback|WSL|vEthernet|Mihomo|Clash|Tailscale|ZeroTier|Hyper-V|VMware|VirtualBox|Bluetooth" -and
        $_.IPAddress -notlike "169.254.*" -and
        $_.IPAddress -notlike "127.*" -and
        $_.IPAddress -notlike "198.18.*"
    } |
    Sort-Object { if ($_.InterfaceAlias -match "WLAN|Wi-Fi|以太网|Ethernet") { 0 } else { 1 } } |
    Select-Object -First 1 -ExpandProperty IPAddress)

if (-not $lanIp) { $lanIp = "127.0.0.1" }
$lanUrl = "http://${lanIp}:9520"
Write-Host ""
Write-Host "手机浏览器访问地址: $lanUrl" -ForegroundColor Yellow

$tokFile = Join-Path $root "access-token.txt"
if (Test-Path $tokFile) {
    $tok = (Get-Content $tokFile -Encoding UTF8 | Select-Object -Skip 1 -First 1)
    if ($tok) {
        $tok = $tok.Trim()
        $fullUrl = "${lanUrl}/?token=${tok}"
        $qrPath = Join-Path $root "login-qr.png"
        & $pyExe -c "import qrcode; qrcode.make(r'$fullUrl').save(r'$qrPath')"
        Write-Host "已生成扫码登录二维码: $qrPath (请勿发给他人)" -ForegroundColor Cyan
        Write-Host "正在自动打开二维码图片，用手机相机扫一下即可直接连接..." -ForegroundColor Green
        Start-Process $qrPath
    }
}
Write-Host ""
Write-Host "提示: 如果手机连同一 Wi-Fi 但打不开，请右键以管理员身份运行 setup-autostart.bat 放行专用网络 9520 端口。" -ForegroundColor Gray
