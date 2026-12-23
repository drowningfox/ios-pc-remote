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
    $rule = Get-NetFirewallRule -DisplayName "PC Remote LAN TCP 9520" -ErrorAction SilentlyContinue
    if ($rule) {
        Remove-NetFirewallRule -DisplayName "PC Remote LAN TCP 9520" -ErrorAction SilentlyContinue
        Write-Host "已移除防火墙规则: PC Remote LAN TCP 9520" -ForegroundColor Green
    }
}

& (Join-Path $PSScriptRoot "stop.ps1")
