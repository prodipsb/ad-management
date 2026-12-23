#requires -Version 5.1
<#
.SYNOPSIS
  Checks a Windows lab host before the AD worker is trusted with anything, and (only when asked) proves the
  worker's exact AD calls against a THROWAWAY OU.

.DESCRIPTION
  Default run is READ-ONLY: module, DC reachability, OUs/groups from the worker config, Security-log access.
  -ProveWrites additionally creates ONE inetOrgPerson in -TestOu with New-ADObject (the same call the worker makes),
  sets a random password, enables it, adds it to -TestGroup, verifies the objectClass chain, disables it, and
  deletes it again. The random password is never displayed or stored.

  NEVER point -TestOu at a production OU. Use a lab domain or an OU created for this test.
  This script was syntax-checked only; it has not been run against a domain by its author.

.EXAMPLE
  .\Lab-Preflight.ps1 -ConfigPath C:\ProgramData\AdWorker\config.psd1
  .\Lab-Preflight.ps1 -ConfigPath ... -ProveWrites -TestOu 'OU=WorkerTest,DC=lab,DC=local' -TestGroup 'CN=WorkerTestGroup,OU=Groups,DC=lab,DC=local'
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ConfigPath,
    [switch]$ProveWrites,
    [string]$TestOu,
    [string]$TestGroup
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path (Split-Path $PSScriptRoot -Parent) 'AdWorker.psm1') -Force
$script:fail = 0
function Result($ok, $name, $detail = '') {
    if ($ok) { Write-Host ("[ OK ] {0} {1}" -f $name, $detail) -ForegroundColor Green }
    else { $script:fail++; Write-Host ("[FAIL] {0} {1}" -f $name, $detail) -ForegroundColor Red }
}

Write-Host "PowerShell $($PSVersionTable.PSVersion) as $([Security.Principal.WindowsIdentity]::GetCurrent().Name)"
Result ($PSVersionTable.PSVersion.Major -eq 5) 'Windows PowerShell 5.1 (the supported host)' "(found $($PSVersionTable.PSVersion))"
Result ((Get-Module -ListAvailable ActiveDirectory) -ne $null) 'ActiveDirectory module installed'
Import-Module ActiveDirectory
$cfg = Get-WorkerConfig -Path $ConfigPath
Result $true 'Config loads and validates'
$srv = @{}; if ($cfg.Server) { $srv.Server = $cfg.Server }

try { $d = Get-ADDomain @srv; Result $true 'Domain controller reachable' "($($d.DNSRoot), $($d.DomainMode))" }
catch { Result $false 'Domain controller reachable' $_.Exception.Message }

foreach ($ou in @($cfg.AllowedOuRoots)) {
    try { [void](Get-ADObject -Identity $ou @srv); Result $true 'AllowedOuRoots exists' $ou } catch { Result $false 'AllowedOuRoots exists' $ou }
}
foreach ($g in @($cfg.AllowedGroupRoots)) {
    try { [void](Get-ADObject -Identity $g @srv); Result $true 'AllowedGroupRoots exists' $g } catch { Result $false 'AllowedGroupRoots exists' $g }
}
$cls = (Get-ADObject -SearchBase (Get-ADRootDSE @srv).schemaNamingContext -LDAPFilter '(&(objectClass=classSchema)(lDAPDisplayName=inetOrgPerson))' @srv)
Result ($null -ne $cls) 'Schema has the inetOrgPerson class'

# Worker tokens are never needed here. Backend reachability only needs a TLS handshake.
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $r = Invoke-WebRequest -Uri ($cfg.ServerUrl.TrimEnd('/') + '/api/health') -UseBasicParsing -TimeoutSec 15
    Result ($r.StatusCode -eq 200) 'Backend /api/health over HTTPS (certificate trusted)'
} catch { Result $false 'Backend /api/health over HTTPS' $_.Exception.Message }
try { [void](Get-WorkerToken $cfg); Result $true 'Token file readable by this account' } catch { Result $false 'Token file readable by this account' $_.Exception.Message }

if ($cfg.CollectEvents) {
    foreach ($src in @($(if ($cfg.EventSources) { $cfg.EventSources } else { $env:COMPUTERNAME }))) {
        try {
            $p = @{ FilterHashtable = @{ LogName = 'Security'; Id = 4740, 4625, 4720, 4728; StartTime = (Get-Date).AddDays(-7) }; MaxEvents = 5; ErrorAction = 'Stop' }
            if ($src -ne $env:COMPUTERNAME) { $p.ComputerName = $src }
            $ev = @(Get-WinEvent @p)
            Result $true "Can read the Security log on $src" "($($ev.Count) sample events)"
            foreach ($e in $ev | Select-Object -First 2) {
                $n = ConvertFrom-SecurityEventXml $e.ToXml()
                Result ($null -ne $n) "Event $($e.Id) record $($e.RecordId) parses" ($(if ($n) { "target='$($n.target)' actor='$($n.actor)' group='$($n.group)' ip='$($n.source_ip)'" } else { '(dropped: computer account or unsupported)' }))
            }
        } catch {
            if ($_.FullyQualifiedErrorId -like '*NoMatchingEventsFound*') { Result $true "Can read the Security log on $src" '(no matching events in 7 days)' }
            else { Result $false "Can read the Security log on $src (needs Event Log Readers)" $_.Exception.Message }
        }
    }
}

if ($ProveWrites) {
    if (-not $TestOu -or -not $TestGroup) { throw '-ProveWrites needs -TestOu and -TestGroup.' }
    if (-not (Test-DnUnder $TestOu @($cfg.AllowedOuRoots))) { throw "-TestOu must be inside AllowedOuRoots, otherwise the worker could not use it either." }
    Write-Host "`nAbout to create and delete ONE throwaway inetOrgPerson in: $TestOu" -ForegroundColor Yellow
    if ((Read-Host 'Type YES to continue') -ne 'YES') { throw 'Cancelled.' }
    $sam = ('{0}pf{1}' -f $cfg.RequiredSamPrefix, (Get-Random -Maximum 99999))
    if ($sam.Length -gt 20) { $sam = $sam.Substring(0, 20) }
    $dn = $null
    try {
        $attrs = @{ sAMAccountName = $sam; userPrincipalName = "$sam@$((Get-ADDomain @srv).DNSRoot)"; displayName = 'Worker Preflight'
                    givenName = 'Worker'; sn = 'Preflight'; userAccountControl = 514 }
        $o = New-ADObject -Name "Worker Preflight $sam" -Type inetOrgPerson -Path $TestOu -OtherAttributes $attrs -PassThru @srv
        $dn = [string]$o.DistinguishedName
        Result $true 'New-ADObject -Type inetOrgPerson (created disabled, UAC 514)' $dn
        $pw = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 24 | ForEach-Object { [char]$_ }); $pw += 'a1!Zx'
        Set-ADAccountPassword -Identity $dn -Reset -NewPassword (ConvertTo-SecureString $pw -AsPlainText -Force) @srv; Remove-Variable pw
        Result $true 'Set-ADAccountPassword -Reset on the inetOrgPerson object'
        Set-ADUser -Identity $dn -ChangePasswordAtLogon $true @srv
        Result $true 'Set-ADUser -ChangePasswordAtLogon $true'
        Enable-ADAccount -Identity $dn @srv
        Result ((Get-ADUser -Identity $dn @srv).Enabled) 'Enable-ADAccount'
        Add-ADGroupMember -Identity $TestGroup -Members $dn @srv
        Result ((Get-ADUser -Identity $dn -Properties memberOf @srv).memberOf -contains $TestGroup) 'Add-ADGroupMember'
        $u = Get-ADUser -Identity ([guid](Get-ADObject -Identity $dn -Properties objectGUID @srv).objectGUID) -Properties adminCount @srv
        Result ($null -ne $u) 'Get-ADUser -Identity <guid> finds an inetOrgPerson' '(the worker addresses accounts this way)'
        $raw = Get-AdsiEntry -Dn $dn -Server $cfg.Server
        $ins = ConvertTo-Inspection $raw $dn
        Result ($ins.object_classes -contains 'inetOrgPerson' -and $ins.object_classes -contains 'user') 'objectClass chain includes user + inetOrgPerson' ($ins.object_classes -join ',')
        Result ($ins.sam_account_type -eq 805306368) 'sAMAccountType = 805306368'
        Result ($ins.object_category -like 'CN=Person,*') 'objectCategory is CN=Person' $ins.object_category
        Result ($ins.sid -like 'S-1-5-21-*') 'objectSid present' $ins.sid
        Result ($ins.pwd_last_set -eq 0) 'pwdLastSet = 0 (change at next logon)'
        Disable-ADAccount -Identity $dn @srv
        Result (-not (Get-ADUser -Identity $dn @srv).Enabled) 'Disable-ADAccount'
        Remove-ADGroupMember -Identity $TestGroup -Members $dn -Confirm:$false @srv
        Result (-not ((Get-ADUser -Identity $dn -Properties memberOf @srv).memberOf -contains $TestGroup)) 'Remove-ADGroupMember'
    } catch { Result $false 'Write proof aborted' $_.Exception.Message }
    finally {
        if ($dn) {
            try { Remove-ADObject -Identity $dn -Confirm:$false @srv; Result $true 'Remove-ADObject (rollback permission) - test account deleted' }
            catch { Result $false "COULD NOT DELETE THE TEST ACCOUNT. Remove it by hand: $dn" $_.Exception.Message }
        }
    }
}
Write-Host ''
if ($script:fail) { Write-Host "$script:fail check(s) failed." -ForegroundColor Red; exit 1 } else { Write-Host 'All checks passed.' -ForegroundColor Green }
