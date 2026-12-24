[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
& (Join-Path $PSScriptRoot "ensure-dependencies.ps1")
$pyExe = Join-Path $root ".venv\Scripts\python.exe"
$pywExe = Join-Path $root ".venv\Scripts\pythonw.exe"
$serverPy = Join-Path $root "server.py"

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
