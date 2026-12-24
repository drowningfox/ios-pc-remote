[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$pyExe = Join-Path $root ".venv\Scripts\python.exe"
$pywExe = Join-Path $root ".venv\Scripts\pythonw.exe"
$serverPy = Join-Path $root "server.py"
$cfgFile = Join-Path $root "config.json"

if (-not (Test-Path $pywExe)) {
    Write-Host "请先运行一次 start.bat 安装依赖后再配置开机自启。" -ForegroundColor Red
    exit 1
}

# Read configured port (default 9520)
$port = 9520
if (Test-Path $cfgFile) {
    try {
        $cfg = Get-Content $cfgFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfg.port) { $port = [int]$cfg.port }
    } catch {}
}

# Resolve real pythonw.exe binary (venv pythonw.exe is a launcher that spawns sys.base_prefix\pythonw.exe)
$realPyw = $null
if (Test-Path $pyExe) {
    $baseDir = (& $pyExe -c "import sys; print(sys.base_prefix)" 2>$null)
    if ($LASTEXITCODE -eq 0 -and $baseDir) {
        $cand = Join-Path $baseDir.Trim() "pythonw.exe"
        if (Test-Path $cand) { $realPyw = $cand }
    }
}
if (-not $realPyw) { $realPyw = $pywExe }

# 1. Register Windows logon scheduled task (runs hidden, survives battery/72h)
$action = New-ScheduledTaskAction -Execute $pywExe -Argument "`"$serverPy`"" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "PCRemoteLAN" -Action $action -Trigger $trigger -Settings $settings -Description "PC Remote LAN local web controller (port $port)" -Force | Out-Null
Write-Host "已配置开机自启任务: PCRemoteLAN" -ForegroundColor Green

# 2. Clean auto-generated Private inbound Block rules for pythonw.exe and bind Private Allow rule to pythonw.exe
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin) {
    $targets = @($realPyw.ToLowerInvariant(), $pywExe.ToLowerInvariant()) | Select-Object -Unique
    $blocked = Get-NetFirewallRule -Direction Inbound -Action Block -Enabled True -ErrorAction SilentlyContinue | Where-Object {
        $_.Profile.ToString() -match "Private|Any"
    }
    $removedCount = 0
    foreach ($br in $blocked) {
        $app = $br | Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue
        if ($app -and $app.Program -and ($targets -contains $app.Program.ToLowerInvariant())) {
            Remove-NetFirewallRule -Name $br.Name -ErrorAction SilentlyContinue
            $removedCount++
        }
    }
    if ($removedCount -gt 0) {
        Write-Host "已自动清理 $removedCount 条 Windows 防火墙针对 pythonw.exe 的专用网络拦截规则。" -ForegroundColor Cyan
    }

    $ruleName = "PC Remote LAN TCP $port"
    if (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue) {
        Set-NetFirewallRule -DisplayName $ruleName -Program $realPyw -Protocol TCP -LocalPort $port -Profile Private -Enabled True -Action Allow | Out-Null
        Write-Host "已更新防火墙放行规则 (绑定 pythonw.exe): $ruleName" -ForegroundColor Green
    } else {
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort $port -Program $realPyw -Profile Private | Out-Null
        Write-Host "已放行 Windows 防火墙专用网络端口 (绑定 pythonw.exe): TCP $port" -ForegroundColor Green
    }
} else {
    Write-Host "当前非管理员权限，已跳过防火墙放行。如手机无法连接，请右键以管理员身份再运行一次 setup-autostart.bat。" -ForegroundColor Yellow
}

Start-ScheduledTask -TaskName "PCRemoteLAN" -ErrorAction SilentlyContinue
Write-Host "完成。" -ForegroundColor Green
