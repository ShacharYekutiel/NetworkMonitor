<#
.SYNOPSIS
    NetworkMonitor - read-only check of the access a monitoring account has on THIS Windows server.

.DESCRIPTION
    THIS SCRIPT CHANGES NOTHING. It only reads: Get-* cmdlets, CIM / WMI reads and one read-only
    WMI method (__SystemSecurity.GetSecurityDescriptor, which returns the namespace's access list).
    It does not create, change or delete anything, does not start or stop services, does not write
    the registry, the firewall, WinRM or cluster settings, and connects to no other computer.
    A static test in the NetworkMonitor repository (backend/tests/test_windows_read_access_script.py)
    fails the build if a writing command ever appears in this file.

    It checks, on the server it runs on:
      1. the WinRM service and an HTTPS listener on port 5986 with a valid certificate
         (unencrypted traffic and Basic authentication reported);
      2. the Windows Firewall rule(s) for TCP 5986 and their remote-address scope;
      3. the account's membership of Remote Management Users, Performance Monitor Users and
         Event Log Readers - and that it is NOT in a privileged group (Administrators, operators,
         Hyper-V Administrators);
      4. WMI namespace security (Enable Account + Remote Enable) on root\cimv2, root\default and,
         when present, root\MSCluster;
      5. on a failover cluster node: Get-ClusterAccess - read-only for the account, never full.

    Output: one table (PASS / WARN / FAIL with a short detail) and an exit code:
      0 = every check passed, 1 = warnings only, 2 = at least one failure, 3 = the script could not run.
    No password or other secret is read or printed.

    Run it in Windows PowerShell 5.1 or PowerShell 7 as an administrator of this server (reading the
    WinRM configuration, local groups and namespace security needs it). Guide:
    docs/setup/windows-read-access.md (Hebrew: windows-read-access.he.md).

.PARAMETER Account
    The monitoring account, as DOMAIN\name (or name@domain.example).

.PARAMETER NetworkMonitorAddress
    Optional: the NetworkMonitor server's IP address. When given, the firewall check passes only if the
    5986 rule is limited to it (or a range containing it is reported as a warning).

.EXAMPLE
    .\Test-NetmonReadAccess.ps1 -Account EXAMPLE\svc-netmon-read -NetworkMonitorAddress 10.0.0.15
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Account,
    [string]$NetworkMonitorAddress = ''
)

$ErrorActionPreference = 'Stop'
$results = [System.Collections.Generic.List[object]]::new()

function NoteCheck {
    param([string]$Check, [ValidateSet('PASS', 'WARN', 'FAIL')][string]$Result, [string]$Detail)
    # a local list in memory only; nothing outside this script is touched
    $results.Add([pscustomobject]@{ Check = $Check; Result = $Result; Detail = $Detail })
}

# --- the account's SID (a local name lookup; no change) ---------------------------------------------
try {
    $accountSid = ([System.Security.Principal.NTAccount]$Account).Translate(
        [System.Security.Principal.SecurityIdentifier]).Value
} catch {
    Write-Output "Cannot resolve the account '$Account' on this server: $($_.Exception.Message)"
    exit 3
}

$computer = Get-CimInstance -ClassName Win32_ComputerSystem
$isDomainController = $computer.DomainRole -ge 4

# --- 1. WinRM service, listener, certificate -------------------------------------------------------
try {
    $svc = Get-Service -Name WinRM
    if ($svc.Status -eq 'Running') { NoteCheck 'WinRM service' 'PASS' 'running' }
    else { NoteCheck 'WinRM service' 'FAIL' "state: $($svc.Status)" }
} catch { NoteCheck 'WinRM service' 'FAIL' 'service not found' }

try {
    $listeners = @(Get-WSManInstance -ResourceURI winrm/config/listener -Enumerate)
    $https = @($listeners | Where-Object { $_.Transport -eq 'HTTPS' })
    if ($https.Count -eq 0) {
        NoteCheck 'WinRM HTTPS listener' 'FAIL' 'no HTTPS listener (port 5986)'
    } else {
        foreach ($l in $https) {
            $port = [int]$l.Port
            if ($port -eq 5986) { NoteCheck 'WinRM HTTPS listener' 'PASS' "address $($l.Address), port 5986" }
            else { NoteCheck 'WinRM HTTPS listener' 'WARN' "port $port (NetworkMonitor uses 5986 unless the credential says otherwise)" }
            $thumb = ($l.CertificateThumbprint -replace '\s', '')
            if (-not $thumb) { NoteCheck 'Listener certificate' 'FAIL' 'no certificate thumbprint on the listener'; continue }
            $certPath = "Cert:\LocalMachine\My\$thumb"
            if (-not (Test-Path -Path $certPath)) {
                NoteCheck 'Listener certificate' 'FAIL' "certificate $thumb not found in LocalMachine\My"; continue
            }
            $cert = Get-Item -Path $certPath
            $days = [int]($cert.NotAfter - (Get-Date)).TotalDays
            $names = @($cert.DnsNameList | ForEach-Object { $_.Unicode })
            $fqdn = "$($computer.DNSHostName).$($computer.Domain)".ToLowerInvariant()
            $nameOk = $names | Where-Object { $_.ToLowerInvariant() -eq $fqdn }
            if ($days -lt 0) { NoteCheck 'Listener certificate' 'FAIL' "expired $(-$days) days ago" }
            elseif (-not $nameOk) { NoteCheck 'Listener certificate' 'WARN' "does not name $fqdn (names: $($names -join ', '))" }
            elseif ($days -lt 30) { NoteCheck 'Listener certificate' 'WARN' "expires in $days days" }
            else { NoteCheck 'Listener certificate' 'PASS' "names $fqdn, valid $days more days, issuer: $($cert.Issuer)" }
        }
    }
    if (@($listeners | Where-Object { $_.Transport -eq 'HTTP' }).Count -gt 0) {
        NoteCheck 'WinRM HTTP listener' 'WARN' 'an HTTP (5985) listener exists; NetworkMonitor uses HTTPS by default'
    }
} catch { NoteCheck 'WinRM listeners' 'FAIL' "cannot read the WinRM configuration: $($_.Exception.Message)" }

try {
    $svcConf = Get-WSManInstance -ResourceURI winrm/config/service
    if ($svcConf.AllowUnencrypted -eq 'true') { NoteCheck 'WinRM AllowUnencrypted' 'FAIL' 'unencrypted traffic is allowed' }
    else { NoteCheck 'WinRM AllowUnencrypted' 'PASS' 'false' }
    $auth = Get-WSManInstance -ResourceURI winrm/config/service/auth
    if ($auth.Basic -eq 'true') { NoteCheck 'WinRM Basic authentication' 'WARN' 'enabled (needed only for local accounts over HTTPS)' }
    else { NoteCheck 'WinRM Basic authentication' 'PASS' 'disabled' }
    if ($auth.Kerberos -ne 'true') { NoteCheck 'WinRM Kerberos authentication' 'FAIL' 'disabled' }
    else { NoteCheck 'WinRM Kerberos authentication' 'PASS' 'enabled' }
} catch { NoteCheck 'WinRM service settings' 'WARN' "cannot read: $($_.Exception.Message)" }

# --- 2. Firewall scope for 5986 ----------------------------------------------------------------------
try {
    $filters = @(Get-NetFirewallPortFilter -Protocol TCP | Where-Object { @($_.LocalPort) -contains '5986' })
    $rules = @($filters | Get-NetFirewallRule | Where-Object { $_.Enabled -eq 'True' -and $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' })
    if ($rules.Count -eq 0) {
        NoteCheck 'Firewall TCP 5986' 'FAIL' 'no enabled inbound allow rule for TCP 5986'
    } else {
        foreach ($r in $rules) {
            $remote = @(($r | Get-NetFirewallAddressFilter).RemoteAddress)
            if ($remote -contains 'Any') {
                NoteCheck "Firewall rule '$($r.DisplayName)'" 'WARN' 'open to any address; limit it to the NetworkMonitor server'
            } elseif ($NetworkMonitorAddress -and ($remote -contains $NetworkMonitorAddress)) {
                NoteCheck "Firewall rule '$($r.DisplayName)'" 'PASS' "limited to: $($remote -join ', ')"
            } elseif ($NetworkMonitorAddress) {
                NoteCheck "Firewall rule '$($r.DisplayName)'" 'WARN' "limited to $($remote -join ', ') - check that it includes $NetworkMonitorAddress"
            } else {
                NoteCheck "Firewall rule '$($r.DisplayName)'" 'PASS' "limited to: $($remote -join ', ')"
            }
        }
    }
} catch { NoteCheck 'Firewall TCP 5986' 'WARN' "cannot read the firewall rules: $($_.Exception.Message)" }

# --- 3. Group memberships (direct; nested domain groups are reported, not expanded) ------------------
$needed = [ordered]@{
    'S-1-5-32-580' = 'Remote Management Users'
    'S-1-5-32-558' = 'Performance Monitor Users'
    'S-1-5-32-573' = 'Event Log Readers'
}
$privileged = [ordered]@{
    'S-1-5-32-544' = 'Administrators'
    'S-1-5-32-549' = 'Server Operators'
    'S-1-5-32-551' = 'Backup Operators'
    'S-1-5-32-550' = 'Print Operators'
    'S-1-5-32-548' = 'Account Operators'
    'S-1-5-32-578' = 'Hyper-V Administrators'
}
$memberGroupSids = [System.Collections.Generic.List[string]]::new()

function GetDirectMembers([string]$groupSid) {
    if ($isDomainController) {
        if (-not (Get-Module -ListAvailable -Name ActiveDirectory)) { return $null }
        return @(Get-ADGroupMember -Identity $groupSid | ForEach-Object { $_.SID.Value })
    }
    return @(Get-LocalGroupMember -SID $groupSid | ForEach-Object { $_.SID.Value })
}

foreach ($sid in $needed.Keys) {
    try {
        $members = GetDirectMembers $sid
        if ($null -eq $members) { NoteCheck "Member of $($needed[$sid])" 'WARN' 'domain controller without the ActiveDirectory module: check Builtin groups in ADUC'; continue }
        if ($members -contains $accountSid) { NoteCheck "Member of $($needed[$sid])" 'PASS' 'direct member'; $memberGroupSids.Add($sid) }
        else { NoteCheck "Member of $($needed[$sid])" 'WARN' 'not a direct member (membership through a domain group is not checked here; the NetworkMonitor connection test will tell)' }
    } catch { NoteCheck "Member of $($needed[$sid])" 'WARN' "cannot read the group: $($_.Exception.Message)" }
}
foreach ($sid in $privileged.Keys) {
    try {
        $members = GetDirectMembers $sid
        if ($null -eq $members) { continue }
        if ($members -contains $accountSid) { NoteCheck "Not in $($privileged[$sid])" 'FAIL' 'the account is a direct member: it can change this server' }
        else { NoteCheck "Not in $($privileged[$sid])" 'PASS' 'not a direct member' }
    } catch { NoteCheck "Not in $($privileged[$sid])" 'WARN' "cannot read the group: $($_.Exception.Message)" }
}

# --- 4. WMI namespace security ------------------------------------------------------------------------
$WBEM_ENABLE = 0x1; $WBEM_REMOTE_ACCESS = 0x20
$WRITE_BITS = 0x4 -bor 0x8 -bor 0x10 -bor 0x40000 -bor 0x80000   # full / partial / provider write, WRITE_DAC, WRITE_OWNER
$namespaces = @('root/cimv2', 'root/default')
try {
    if (Get-CimInstance -Namespace root -ClassName __NAMESPACE -Filter "Name='MSCluster'") { $namespaces += 'root/MSCluster' }
} catch { }
$trusteeSids = @($accountSid) + @($memberGroupSids)
foreach ($ns in $namespaces) {
    try {
        # read-only: returns the namespace's security descriptor; nothing is set
        $sd = (Invoke-CimMethod -Namespace $ns -ClassName __SystemSecurity -MethodName GetSecurityDescriptor).Descriptor
        $aces = @($sd.DACL | Where-Object { $trusteeSids -contains $_.Trustee.SIDString -and $_.AceType -eq 0 })
        $mask = 0; foreach ($a in $aces) { $mask = $mask -bor [int]$a.AccessMask }
        if (($mask -band $WRITE_BITS) -ne 0) {
            NoteCheck "WMI $ns" 'FAIL' ('write rights granted (mask 0x{0:X}): read only is enough' -f $mask)
        } elseif ((($mask -band $WBEM_ENABLE) -ne 0) -and (($mask -band $WBEM_REMOTE_ACCESS) -ne 0)) {
            NoteCheck "WMI $ns" 'PASS' 'Enable Account + Remote Enable'
        } else {
            NoteCheck "WMI $ns" 'FAIL' 'Enable Account and Remote Enable are not both granted to the account (or its groups above)'
        }
    } catch { NoteCheck "WMI $ns" 'WARN' "cannot read the namespace security: $($_.Exception.Message)" }
}

# --- 5. Failover cluster access ------------------------------------------------------------------------
if ($namespaces -contains 'root/MSCluster') {
    if (Get-Module -ListAvailable -Name FailoverClusters) {
        try {
            Import-Module FailoverClusters
            $entries = @(Get-ClusterAccess | Where-Object {
                    try { ([System.Security.Principal.NTAccount]$_.IdentityReference).Translate([System.Security.Principal.SecurityIdentifier]).Value -eq $accountSid }
                    catch { $false } })
            if ($entries.Count -eq 0) { NoteCheck 'Cluster access' 'WARN' 'no entry for the account (access through a group is not checked here)' }
            elseif (@($entries | Where-Object { "$($_.ClusterRights)" -eq 'Full' }).Count -gt 0) { NoteCheck 'Cluster access' 'FAIL' 'FULL cluster access: read-only is enough' }
            else { NoteCheck 'Cluster access' 'PASS' 'read-only' }
        } catch { NoteCheck 'Cluster access' 'WARN' "cannot read: $($_.Exception.Message)" }
    } else {
        NoteCheck 'Cluster access' 'WARN' 'FailoverClusters module not available on this node'
    }
}

# --- report -----------------------------------------------------------------------------------------
$results | Format-Table -AutoSize -Wrap | Out-String -Width 200 | Write-Output
$fails = @($results | Where-Object { $_.Result -eq 'FAIL' }).Count
$warns = @($results | Where-Object { $_.Result -eq 'WARN' }).Count
Write-Output ("Summary: {0} PASS, {1} WARN, {2} FAIL. Nothing was changed on this server." -f ($results.Count - $fails - $warns), $warns, $fails)
if ($fails -gt 0) { exit 2 }
if ($warns -gt 0) { exit 1 }
exit 0
