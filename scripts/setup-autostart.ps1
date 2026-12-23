[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$pywExe = Join-Path $root ".venv\Scripts\pythonw.exe"
$serverPy = Join-Path $root "server.py"

if (-not (Test-Path $pywExe)) {
    Write-Host "请先运行一次 start.bat 安装依赖后再配置开机自启。" -ForegroundColor Red
    exit 1
}

# 1. Register Windows logon scheduled task (runs hidden, survives battery/72h)
$action = New-ScheduledTaskAction -Execute $pywExe -Argument "`"$serverPy`"" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "PCRemoteLAN" -Action $action -Trigger $trigger -Settings $settings -Description "PC Remote LAN local web controller (port 9520)" -Force | Out-Null
Write-Host "已配置开机自启任务: PCRemoteLAN" -ForegroundColor Green

# 2. Allow Private-network-only inbound TCP 9520 in Windows Firewall (if admin)
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin) {
    $ruleName = "PC Remote LAN TCP 9520"
    if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort 9520 -Profile Private | Out-Null
        Write-Host "已放行 Windows 防火墙专用网络端口: TCP 9520" -ForegroundColor Green
    } else {
        Write-Host "防火墙规则已存在: $ruleName" -ForegroundColor Green
    }
} else {
    Write-Host "当前非管理员权限，已跳过防火墙放行。如手机无法连接，请右键以管理员身份再运行一次 setup-autostart.bat。" -ForegroundColor Yellow
}

Start-ScheduledTask -TaskName "PCRemoteLAN" -ErrorAction SilentlyContinue
Write-Host "完成。" -ForegroundColor Green
