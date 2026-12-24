# Each installation owns one persistent rule, independent of its current port.
function Sync-PCRemoteLanFirewallRule {
    [CmdletBinding(DefaultParameterSetName = 'Install')]
    param(
        [Parameter(Mandatory = $true)]
        [string]$InstallRoot,
        [Parameter(Mandatory = $true, ParameterSetName = 'Install')]
        [string]$Program,
        [Parameter(Mandatory = $true, ParameterSetName = 'Install')]
        [ValidateRange(1, 65535)]
        [int]$Port,
        [Parameter(Mandatory = $true, ParameterSetName = 'Remove')]
        [switch]$Remove
    )

    $path = [IO.Path]::GetFullPath($InstallRoot).TrimEnd('\').ToUpperInvariant()
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $digest = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($path))
        $name = 'PCRemoteLAN-' + [BitConverter]::ToString($digest).Replace('-', '')
    } finally {
        $sha.Dispose()
    }
    $group = 'PCRemoteLAN.Managed'

    # Display names are not unique. Never adopt legacy rules or search by program.
    try {
        $rules = @(Get-NetFirewallRule -PolicyStore PersistentStore -Name $name -ErrorAction Stop)
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound_*,Get-NetFirewallRule') {
            throw
        }
        $rules = @()
    }

    if ($rules.Count -gt 0) {
        $rule = $rules[0]
        if ($rules.Count -ne 1 -or $rule.Name -ne $name -or $rule.Group -ne $group -or
            $rule.Direction -ne 'Inbound' -or $rule.Action -ne 'Allow' -or $rule.Profile -ne 'Private') {
            throw 'Cannot verify ownership of the PC Remote LAN firewall rule.'
        }
    }

    if ($Remove) {
        if ($rules.Count -eq 0) { return $false }
        Remove-NetFirewallRule -InputObject $rule -ErrorAction Stop
        return $true
    }

    $display = "PC Remote LAN TCP $Port"
    if ($rules.Count -eq 0) {
        New-NetFirewallRule -PolicyStore PersistentStore -Name $name -Group $group -DisplayName $display `
            -Direction Inbound -Action Allow -Profile Private -Enabled True -Protocol TCP `
            -LocalPort $Port -Program $Program -ErrorAction Stop | Out-Null
    } else {
        Set-NetFirewallRule -InputObject $rule -NewDisplayName $display -Enabled True `
            -Protocol TCP -LocalPort $Port -Program $Program -ErrorAction Stop | Out-Null
    }
}
