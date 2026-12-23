[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$root = Split-Path -Parent $PSScriptRoot
$serverPy = Join-Path $root "server.py"
$stopped = 0

Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match "^pythonw?\.exe$" -and $_.CommandLine -and $_.CommandLine -like "*$serverPy*"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    Write-Host "已停止: $($_.Name) (PID $($_.ProcessId))"
    $stopped++
}

if ($stopped -eq 0) {
    Write-Host "当前没有正在运行的 PC Remote LAN 服务。"
}
