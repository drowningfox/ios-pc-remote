[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$t = Get-ScheduledTask -TaskName "PCRemoteLAN" -ErrorAction SilentlyContinue
if ($t) {
    Unregister-ScheduledTask -TaskName "PCRemoteLAN" -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "已移除开机自启任务: PCRemoteLAN" -ForegroundColor Green
} else {
    Write-Host "未找到开机自启任务 PCRemoteLAN。"
}

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin) {
    . (Join-Path $PSScriptRoot "firewall.ps1")
    try {
        if (Sync-PCRemoteLanFirewallRule -InstallRoot (Split-Path -Parent $PSScriptRoot) -Remove) {
            Write-Host "已移除本安装目录创建的防火墙放行规则。" -ForegroundColor Green
        } else {
            Write-Host "未找到本安装目录管理的防火墙规则。旧版和同名规则均保留。"
        }
    } catch {
        Write-Warning "未能移除本安装目录的防火墙规则。请检查规则归属和系统权限。$($_.Exception.Message)"
    }
} else {
    Write-Host "当前非管理员权限，未移除防火墙规则。" -ForegroundColor Yellow
}

& (Join-Path $PSScriptRoot "stop.ps1")
