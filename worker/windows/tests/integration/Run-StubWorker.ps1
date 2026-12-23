# Protocol test only: runs the REAL worker module against a live backend, with the ActiveDirectory cmdlets
# replaced by an in-memory directory. It proves claim/result/secret hand-over, not behaviour on a real domain.
param([Parameter(Mandatory)][string]$ServerUrl, [string]$LogFile = '/tmp/worker.log')
$ErrorActionPreference = 'Stop'
$global:Dir = @{}          # dn -> object
$global:Pw = @{}           # dn -> sha256 of the password the worker set (never the password)
$global:Ou = 'OU=Agents,DC=lab,DC=test'
function Hash($s) { [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($s))).Replace('-', '').ToLower() }
function Get-ADObject { param($Identity, $LDAPFilter, $Server)
    if ($LDAPFilter) { $m = [regex]::Match($LDAPFilter, 'sAMAccountName=(.+)\)'); return $global:Dir.Values | Where-Object { $_.sAMAccountName -eq $m.Groups[1].Value } | Select-Object -First 1 }
    if ($Identity -eq $global:Ou) { return [pscustomobject]@{ DistinguishedName = $Identity } } }
function New-ADObject { param($Name, $Type, $Path, $OtherAttributes, [switch]$PassThru, $Server)
    $dn = "CN=$Name,$Path"
    $o = @{ DistinguishedName = $dn; Type = $Type; guid = [guid]::NewGuid(); enabled = $true; adminCount = 0; memberOf = @(); mustChange = $false }
    foreach ($k in $OtherAttributes.Keys) { $o[$k] = $OtherAttributes[$k] }
    $o.enabled = (($OtherAttributes.userAccountControl -band 2) -eq 0)
    $global:Dir[$dn] = [pscustomobject]$o
    [pscustomobject]@{ DistinguishedName = $dn } }
function Find($Identity) { if ($Identity -is [guid]) { $global:Dir.Values | Where-Object { $_.guid -eq $Identity } } else { $global:Dir[$Identity] } }
function Get-ADUser { param($Identity, $Properties, $Server) Find $Identity }
function Set-ADAccountPassword { param($Identity, [switch]$Reset, $NewPassword, $Server)
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($NewPassword))
    $global:Pw[(Find $Identity).DistinguishedName] = Hash $plain; Write-Host "STUBPWHASH $(Hash $plain)" }
function Set-ADUser { param($Identity, $ChangePasswordAtLogon, $Server) (Find $Identity).mustChange = [bool]$ChangePasswordAtLogon }
function Enable-ADAccount { param($Identity, $Server) (Find $Identity).enabled = $true }
function Disable-ADAccount { param($Identity, $Server) (Find $Identity).enabled = $false }
function Unlock-ADAccount { param($Identity, $Server) }
function Add-ADGroupMember { param($Identity, $Members, $Server) $u = Find $Members; $u.memberOf = @($u.memberOf) + $Identity }
function Remove-ADGroupMember { param($Identity, $Members, [switch]$Confirm, $Server) $u = Find $Members; $u.memberOf = @($u.memberOf | Where-Object { $_ -ne $Identity }) }
function Remove-ADObject { param($Identity, [switch]$Confirm, $Server) $global:Dir.Remove($Identity) }

# Stub Security log: honours the Id filter, so a request for ids the worker should never ask for would show up as events.
$global:WinEvents = @()
function Add-Ev($rid, $id, $minAgo, $data) {
    $t = (Get-Date).ToUniversalTime().AddMinutes(-$minAgo).ToString('yyyy-MM-ddTHH:mm:ss.fffffffZ')
    $d = ($data.GetEnumerator() | ForEach-Object { "<Data Name='$($_.Key)'>$($_.Value)</Data>" }) -join ''
    $xml = "<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><EventID>$id</EventID><EventRecordID>$rid</EventRecordID><TimeCreated SystemTime='$t'/></System><EventData>$d</EventData></Event>"
    $o = [pscustomobject]@{ RecordId = $rid; Id = $id; Xml = $xml }
    $o | Add-Member -MemberType ScriptMethod -Name ToXml -Value { $this.Xml } -Force
    $global:WinEvents += $o
}
Add-Ev 101 4740 6 @{ TargetUserName = 'bob'; TargetDomainName = 'WS-12' }
Add-Ev 102 4740 4 @{ TargetUserName = 'bob'; TargetDomainName = 'WS-12' }
Add-Ev 103 4740 1 @{ TargetUserName = 'bob'; TargetDomainName = 'WS-12' }
Add-Ev 104 4728 2 @{ TargetUserName = 'Domain Admins'; MemberName = 'CN=eve,OU=Agents,DC=lab,DC=test'; SubjectUserName = 'mallory' }
Add-Ev 105 4624 2 @{ TargetUserName = 'bob' }
Add-Ev 106 4767 1 @{ TargetUserName = 'bob'; SubjectUserName = 'helpdesk' }
function Get-WinEvent { param($FilterHashtable, $ComputerName, $ErrorAction)
    $global:AskedIds = $FilterHashtable.Id
    $r = @($global:WinEvents | Where-Object { $_.Id -in $FilterHashtable.Id })
    if (-not $r) { throw [System.Exception]'No events were found that match the specified selection criteria.' }
    $r }

Import-Module (Join-Path $PSScriptRoot '..' '..' 'AdWorker.psm1') -Force
$m = Get-Module AdWorker
& $m { function script:Get-AdsiEntry { param($Dn, $Server)
    $o = $global:Dir[$Dn]
    @{ objectclass = @('top', 'person', 'organizationalPerson', 'user', $o.Type); objectcategory = @('CN=Person,CN=Schema,CN=Configuration,DC=lab,DC=test')
       samaccounttype = @([int64]805306368); useraccountcontrol = @($(if ($o.enabled) { 512 } else { 514 })); pwdlastset = @([int64]0)
       objectsid = @(, [byte[]](1, 2, 0, 0, 0, 0, 0, 5, 21, 0, 0, 0, 9, 0, 0, 0)); objectguid = @(, $o.guid.ToByteArray())
       userprincipalname = @($o.userPrincipalName); memberof = @($o.memberOf) } } }

$cfg = @{ ServerUrl = $ServerUrl; AllowInsecureHttp = $true; AllowedOuRoots = @($global:Ou); AllowedGroupRoots = @('OU=Groups,DC=lab,DC=test')
          AllowedObjectClasses = @('inetOrgPerson'); RequiredSamPrefix = 'genex.'; MaxSamLength = 20; Server = ''
          PrivilegedGroups = @('domain admins'); PollTimeoutSec = 35; HeartbeatSec = 30; LogFile = $LogFile; TokenFile = ''; CollectEvents = $true; EventSources = @('dc-stub'); EventPollSec = 20; EventBatchSize = 200; EventLookbackMinutes = 30 }
Start-AdWorker -Cfg $cfg
