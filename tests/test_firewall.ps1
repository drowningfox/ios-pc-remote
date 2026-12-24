# Run with powershell.exe -NoProfile -File tests\test_firewall.ps1
# All NetSecurity calls use in-memory stubs. No installation or elevation needed.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Assert-RuleTest($Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Get-NetFirewallRule {
    [CmdletBinding()]
    param($PolicyStore, $Name)
    Assert-RuleTest ($PolicyStore -eq 'PersistentStore' -and $Name -match '^PCRemoteLAN-[0-9A-F]{64}$') 'Unsafe rule lookup'
    if ($script:readError) { throw 'Read failed' }
    $script:store | Where-Object { $_.Name -eq $Name }
}

function New-NetFirewallRule {
    [CmdletBinding()]
    param($PolicyStore, $Name, $Group, $DisplayName, $Direction, $Action, $Profile, $Enabled, $Protocol, $LocalPort, $Program)
    Assert-RuleTest ($PolicyStore -eq 'PersistentStore' -and $Name -notin $script:store.Name) 'Unexpected rule creation'
    $script:store += [pscustomobject]@{
        Name = $Name; Group = $Group; DisplayName = $DisplayName; Program = $Program
        Direction = $Direction; Action = $Action; Profile = $Profile; Enabled = $Enabled
        Protocol = $Protocol; LocalPort = $LocalPort
    }
    $script:writes += 'new'
}

function Set-NetFirewallRule {
    [CmdletBinding()]
    param($InputObject, $NewDisplayName, $Enabled, $Protocol, $LocalPort, $Program)
    $InputObject.DisplayName = $NewDisplayName
    $InputObject.Program = $Program
    $InputObject.LocalPort = $LocalPort
    $script:writes += 'set'
}

function Remove-NetFirewallRule {
    [CmdletBinding()]
    param($InputObject)
    $script:store = @($script:store | Where-Object { -not [object]::ReferenceEquals($_, $InputObject) })
    $script:writes += 'remove'
}

. (Join-Path $PSScriptRoot '..\scripts\firewall.ps1')
$program = 'C:\Test\pythonw.exe'
$first = 'C:\Test\A'
$second = 'C:\Test\B'
$script:readError = $false
$script:writes = @()
$script:store = @(
    [pscustomobject]@{Name = 'blocked'; Action = 'Block'; Program = $program; DisplayName = 'PC Remote LAN TCP 9520'}
    [pscustomobject]@{Name = 'legacy'; Action = 'Allow'; Program = $program; DisplayName = 'PC Remote LAN TCP 9520'}
)
$original = ConvertTo-Json -InputObject $script:store -Compress
Sync-PCRemoteLanFirewallRule -InstallRoot $first -Program $program -Port 9520
$owned = $script:store[2]
Assert-RuleTest ($owned.Action -eq 'Allow' -and $owned.Profile -eq 'Private' -and $owned.Direction -eq 'Inbound') 'Incorrect rule scope'
Assert-RuleTest ($owned.Program -eq $program -and $owned.Protocol -eq 'TCP' -and $owned.LocalPort -eq 9520) 'Incorrect binding'
Sync-PCRemoteLanFirewallRule -InstallRoot 'c:\test\a\' -Program $program -Port 9530
Assert-RuleTest ($owned.LocalPort -eq 9530 -and $owned.DisplayName -eq 'PC Remote LAN TCP 9530') 'Reinstall failed'
Sync-PCRemoteLanFirewallRule -InstallRoot $second -Program $program -Port 9530
Assert-RuleTest ($script:store.Count -eq 4) 'Different directories must own different rules'
Assert-RuleTest (Sync-PCRemoteLanFirewallRule -InstallRoot $second -Remove) 'Expected one removal'
Assert-RuleTest (-not (Sync-PCRemoteLanFirewallRule -InstallRoot $second -Remove)) 'Repeated removal must be a no-op'
Assert-RuleTest ($script:store.Count -eq 3 -and $script:store[2] -eq $owned) 'Removed a different installation'

foreach ($field in 'Group', 'Direction', 'Action', 'Profile', 'ReadError') {
    $bad = @{Group = 'Unrelated'; Direction = 'Outbound'; Action = 'Block'; Profile = 'Any'}
    if ($field -eq 'ReadError') {
        $script:readError = $true
    } else {
        $saved = $owned.$field
        $owned.$field = $bad[$field]
    }
    foreach ($params in @(@{Remove = $true}, @{Program = $program; Port = 9520})) {
        $rejected = $false
        try {
            Sync-PCRemoteLanFirewallRule -InstallRoot $first @params
        } catch {
            if ($_.Exception.Message -notmatch 'Cannot verify ownership|Read failed') { throw }
            $rejected = $true
        }
        Assert-RuleTest $rejected "Unsafe operation accepted for $field"
    }
    if ($field -ne 'ReadError') { $owned.$field = $saved }
}
$script:readError = $false
Assert-RuleTest (Sync-PCRemoteLanFirewallRule -InstallRoot $first -Remove) 'Managed rule left behind'
Assert-RuleTest (($script:writes -join ',') -eq 'new,set,new,remove,remove') 'Unexpected side effects'
Assert-RuleTest ((ConvertTo-Json -InputObject $script:store -Compress) -eq $original) 'Unrelated rule changed'
Write-Output 'Firewall mock tests passed.'
