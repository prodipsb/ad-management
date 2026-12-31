#requires -Version 5.1
<#
  AD Control Center - Windows worker.

  Pulls jobs from the backend over HTTPS and performs the Active Directory writes with the ActiveDirectory module.
  Accounts are created with New-ADObject -Type inetOrgPerson. Compatible with Windows PowerShell 5.1.

  Defence in depth: the worker enforces its OWN allow-list (operations, object class, OUs, groups, naming) from the
  local config file, so a compromised backend cannot make it touch anything outside that scope.
  Passwords are never written to the log or to disk; they exist in memory only while a job runs.
#>

# No strict mode on purpose: job payloads are hashtables whose optional keys are legitimately absent.

$script:WorkerVersion = '1.0.0'
$script:Log = $null

# Groups whose membership is never changed, wherever they live (mirrors the backend's PRIVILEGED_GROUPS).
$script:DefaultPrivilegedGroups = @(
    'domain admins', 'enterprise admins', 'schema admins', 'administrators', 'account operators',
    'server operators', 'backup operators', 'print operators', 'replicator', 'group policy creator owners',
    'dnsadmins', 'key admins', 'enterprise key admins', 'cert publishers', 'domain controllers',
    'read-only domain controllers', 'protected users')

$script:AllowedOps = @('create_user', 'set_enabled', 'unlock', 'reset_password', 'add_to_group', 'remove_from_group',
                         'create_group', 'update_group', 'delete_group')
$script:GuidRegex = '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$'

# ------------------------------------------------------------------------------------------------ logging
function Initialize-WorkerLog {
    param([string]$Path)
    $script:Log = $Path
    if ($Path) {
        $dir = Split-Path -Parent $Path
        if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    }
}

function Write-WorkerLog {
    # Callers pass operation names, job ids and account names only. Never payloads, never passwords.
    param([string]$Message, [string]$Level = 'INFO')
    $line = '{0} {1} {2}' -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'), $Level, $Message
    if ($script:Log) {
        try {
            if ((Test-Path $script:Log) -and (Get-Item $script:Log).Length -gt 5MB) {
                Move-Item -Path $script:Log -Destination ($script:Log + '.1') -Force
            }
            Add-Content -Path $script:Log -Value $line -Encoding UTF8
        } catch { }
    }
    if ($Level -eq 'ERROR') { Write-Error $line -ErrorAction Continue } else { Write-Host $line }
}

# ------------------------------------------------------------------------------------------------ pure helpers
function ConvertTo-Hashtable {
    # Windows PowerShell 5.1 has no ConvertFrom-Json -AsHashtable.
    param($InputObject)
    if ($null -eq $InputObject) { return $null }
    if ($InputObject -is [System.Management.Automation.PSCustomObject]) {
        $h = @{}
        foreach ($p in $InputObject.PSObject.Properties) { $h[$p.Name] = ConvertTo-Hashtable $p.Value }
        return $h
    }
    if ($InputObject -is [System.Collections.IDictionary]) {
        $h = @{}
        foreach ($k in $InputObject.Keys) { $h[$k] = ConvertTo-Hashtable $InputObject[$k] }
        return $h
    }
    if ($InputObject -is [string]) { return $InputObject }
    if ($InputObject -is [System.Collections.IEnumerable]) {
        return , @($InputObject | ForEach-Object { ConvertTo-Hashtable $_ })
    }
    return $InputObject
}

function ConvertTo-LdapFilterValue {
    # RFC 4515 escaping, so a name can never change the meaning of a filter.
    param([string]$Value)
    $sb = New-Object System.Text.StringBuilder
    foreach ($c in $Value.ToCharArray()) {
        switch ($c) {
            '\' { [void]$sb.Append('\5c') }
            '*' { [void]$sb.Append('\2a') }
            '(' { [void]$sb.Append('\28') }
            ')' { [void]$sb.Append('\29') }
            ([char]0) { [void]$sb.Append('\00') }
            default { [void]$sb.Append($c) }
        }
    }
    $sb.ToString()
}

function Get-DnParent {
    param([string]$Dn)
    $i = 0
    while ($i -lt $Dn.Length) {
        if ($Dn[$i] -eq '\') { $i += 2; continue }
        if ($Dn[$i] -eq ',') { return $Dn.Substring($i + 1) }
        $i++
    }
    ''
}

function Test-DnUnder {
    # True when $Dn equals or sits below one of $Roots (case-insensitive, whitespace around commas ignored).
    param([string]$Dn, [string[]]$Roots)
    if (-not $Dn -or -not $Roots) { return $false }
    $d = ($Dn -replace '\s*,\s*', ',').Trim().ToLowerInvariant()
    foreach ($r in $Roots) {
        $r = ($r -replace '\s*,\s*', ',').Trim().ToLowerInvariant()
        if ($r -and ($d -eq $r -or $d.EndsWith(',' + $r))) { return $true }
    }
    $false
}

function Test-PrivilegedGroupDn {
    param([string]$Dn, [string[]]$Privileged)
    $first = ($Dn -split '(?<!\\),')[0]
    if ($first -notmatch '^(?i)cn=(.+)$') { return $true }  # not a plain CN=... DN: refuse
    $Privileged -contains $Matches[1].Trim().ToLowerInvariant()
}

function Remove-ControlChars {
    param([string]$Value, [int]$Max = 256)
    if ($null -eq $Value) { return '' }
    $v = ($Value -replace '[\x00-\x1f\x7f]', '').Trim()
    if ($v.Length -gt $Max) { $v = $v.Substring(0, $Max) }
    $v
}

function Hide-Secret {
    # Defensive: an error message must never carry the password it was about to set.
    param([string]$Text, [string]$Secret)
    if ($Secret -and $Text) { return $Text.Replace($Secret, '***') }
    $Text
}

function ConvertTo-SidString {
    # Binary SID -> S-1-5-21-... (done by hand: identical on Windows and in the Linux test container).
    param([byte[]]$Bytes)
    if ($Bytes.Length -lt 8) { return '' }
    $count = $Bytes[1]
    if ($Bytes.Length -lt 8 + 4 * $count) { return '' }
    [uint64]$auth = 0
    for ($i = 2; $i -le 7; $i++) { $auth = ($auth * 256) + $Bytes[$i] }
    $out = 'S-{0}-{1}' -f $Bytes[0], $auth
    for ($n = 0; $n -lt $count; $n++) { $out += '-' + [BitConverter]::ToUInt32($Bytes, 8 + 4 * $n) }
    $out
}

function ConvertTo-Inspection {
    <# Turns the raw attribute values of an account (lower-case keys, as DirectorySearcher returns them) into the
       same shape the backend's LDAP inspection produces. Pure, so it can be unit-tested without a domain. #>
    param([hashtable]$Raw, [string]$Dn)
    $uac = 0
    if ($Raw['useraccountcontrol'] -and @($Raw['useraccountcontrol']).Count -gt 0) { $uac = [int64]@($Raw['useraccountcontrol'])[0] }
    $guid = ''
    $g = @($Raw['objectguid'])
    if ($g.Count -gt 0 -and $g[0] -is [byte[]] -and $g[0].Length -eq 16) {
        $guid = (New-Object System.Guid -ArgumentList (, [byte[]]$g[0])).ToString()
    }
    $sid = ''
    $s = @($Raw['objectsid'])
    if ($s.Count -gt 0 -and $s[0] -is [byte[]]) {
        $sid = ConvertTo-SidString ([byte[]]$s[0])
    }
    $pls = 0
    if (@($Raw['pwdlastset']).Count -gt 0) { $pls = [int64]@($Raw['pwdlastset'])[0] }
    $sat = 0
    if (@($Raw['samaccounttype']).Count -gt 0) { $sat = [int64]@($Raw['samaccounttype'])[0] }
    $cat = ''
    if (@($Raw['objectcategory']).Count -gt 0) { $cat = [string]@($Raw['objectcategory'])[0] }
    $upn = ''
    if (@($Raw['userprincipalname']).Count -gt 0) { $upn = [string]@($Raw['userprincipalname'])[0] }
    @{
        dn                = $Dn
        guid              = $guid
        sid               = $sid
        object_classes    = @($Raw['objectclass'] | ForEach-Object { [string]$_ })
        object_category   = $cat
        sam_account_type  = $sat
        enabled           = (($uac -band 2) -eq 0)
        pwd_last_set      = $pls
        upn               = $upn
        groups            = @($Raw['memberof'] | ForEach-Object { [string]$_ })
    }
}

# ------------------------------------------------------------------------------------------------ config
function Get-WorkerConfig {
    param([Parameter(Mandatory)][string]$Path)
    $cfg = Import-PowerShellDataFile -Path $Path
    $defaults = @{
        PollTimeoutSec = 35; HeartbeatSec = 60; AllowInsecureHttp = $false; Server = ''
        AllowedObjectClasses = @('inetOrgPerson'); RequiredSamPrefix = @('genex.', 'ent.genex.'); MaxSamLength = 20
        PrivilegedGroups = @(); TokenFile = ''; LogFile = ''
        CollectEvents = $false; EventSources = @(); EventPollSec = 60; EventBatchSize = 200; EventLookbackMinutes = 15
    }
    foreach ($k in $defaults.Keys) { if (-not $cfg.ContainsKey($k)) { $cfg[$k] = $defaults[$k] } }
    $cfg.PrivilegedGroups = @($script:DefaultPrivilegedGroups + @($cfg.PrivilegedGroups | ForEach-Object { $_.ToLowerInvariant() }) | Select-Object -Unique)
    Test-WorkerConfig $cfg
    $cfg
}

function Test-WorkerConfig {
    param([hashtable]$Cfg)
    $errs = @()
    if (-not $Cfg.ServerUrl) { $errs += 'ServerUrl is required.' }
    elseif ($Cfg.ServerUrl -notmatch '^https://' -and -not $Cfg.AllowInsecureHttp) {
        $errs += 'ServerUrl must be https:// (the job feed carries one-time passwords). AllowInsecureHttp exists for lab tests only.'
    }
    if (-not $Cfg.AllowedOuRoots -or @($Cfg.AllowedOuRoots).Count -eq 0) { $errs += 'AllowedOuRoots must list at least one OU the worker may manage.' }
    if (-not $Cfg.AllowedGroupRoots) { $Cfg.AllowedGroupRoots = @() }
    foreach ($c in @($Cfg.AllowedObjectClasses)) {
        if ($c -notin @('inetOrgPerson', 'user')) { $errs += "AllowedObjectClasses: '$c' is not supported." }
    }
    if (-not $Cfg.TokenFile -and -not $env:ADWORKER_TOKEN) { $errs += 'Set TokenFile (or the ADWORKER_TOKEN environment variable).' }
    if ($errs.Count -gt 0) { throw ('Invalid worker configuration:' + [Environment]::NewLine + ($errs -join [Environment]::NewLine)) }
}

function Get-WorkerToken {
    param([hashtable]$Cfg)
    if ($env:ADWORKER_TOKEN) { return $env:ADWORKER_TOKEN.Trim() }
    if (-not (Test-Path $Cfg.TokenFile)) { throw "Token file not found: $($Cfg.TokenFile)" }
    (Get-Content -Path $Cfg.TokenFile -Raw).Trim()
}

# ------------------------------------------------------------------------------------------------ job validation
function Assert-JobAllowed {
    <# Throws when a job is outside what this worker is configured to do. Runs BEFORE any AD cmdlet. #>
    param([hashtable]$Job, [hashtable]$Cfg)
    $op = [string]$Job.op
    if ($op -notin $script:AllowedOps) { throw "Operation '$op' is not allowed." }
    $p = $Job.payload
    if ($null -eq $p -or $p -isnot [hashtable]) { throw 'Job has no payload.' }

    $needsPassword = $op -in @('create_user', 'reset_password')
    if ($needsPassword -and -not $Job.password) { throw 'The job needs a password but none was delivered.' }
    if (-not $needsPassword -and $Job.password) { throw 'Unexpected password on a job that must not carry one.' }

    if ($op -eq 'create_user') {
        foreach ($f in 'ou_dn', 'cn', 'sam', 'upn', 'display_name', 'given_name', 'sn', 'object_class') {
            if (-not $p[$f] -or $p[$f] -isnot [string]) { throw "create_user: '$f' is missing." }
        }
        if ($p.object_class -notin @($Cfg.AllowedObjectClasses)) { throw "create_user: object class '$($p.object_class)' is not allowed here." }
        if ($p.sam.Length -gt $Cfg.MaxSamLength -or $p.sam -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') { throw 'create_user: invalid sAMAccountName.' }
        $prefixes = @($Cfg.RequiredSamPrefix | Where-Object { $_ })  # one string or a list
        if ($prefixes -and -not ($prefixes | Where-Object { $p.sam.StartsWith($_, [StringComparison]::OrdinalIgnoreCase) })) {
            throw "create_user: sAMAccountName must start with '$($prefixes -join "' or '")'."
        }
        if ($p.upn -notmatch '^[^@\s]+@[^@\s]+$') { throw 'create_user: invalid userPrincipalName.' }
        if ($p.cn.Length -gt 64 -or $p.cn -match '[\x00-\x1f]') { throw 'create_user: invalid CN.' }
        if (-not (Test-DnUnder $p.ou_dn @($Cfg.AllowedOuRoots))) { throw 'create_user: target OU is outside the OUs this worker may manage.' }
        foreach ($g in @($p.group_dns | Where-Object { $_ })) { Assert-GroupAllowed $g $Cfg }
        return
    }

    if ($op -in @('create_group', 'update_group', 'delete_group')) {
        Assert-GroupJob $op $p $Cfg
        return
    }

    if (-not $p.guid -or $p.guid -notmatch $script:GuidRegex) { throw "$op`: invalid account GUID." }
    if ($op -in @('add_to_group', 'remove_from_group')) {
        if (-not $p.group_dn) { throw "$op`: group_dn is missing." }
        Assert-GroupAllowed $p.group_dn $Cfg
    }
    if ($op -eq 'set_enabled' -and $p.enabled -isnot [bool]) { throw 'set_enabled: enabled must be true or false.' }
}

function Assert-GroupName {
    param([string]$Name, [string]$Op)
    if (-not $Name -or $Name.Trim().Length -lt 1 -or $Name.Length -gt 64) { throw "$Op`: a group name must be 1 to 64 characters." }
    if ($Name -match '[\\/\[\]:;|=,+*?<>"@\x00-\x1f]' -or $Name.StartsWith('#') -or $Name.StartsWith(' ') -or $Name.EndsWith('.')) { throw "$Op`: the group name contains characters that are not allowed." }
}

function Assert-GroupJob {
    param([string]$Op, [hashtable]$P, [hashtable]$Cfg)
    if ($Op -eq 'create_group') {
        if (-not $P.ou_dn -or $P.ou_dn -isnot [string]) { throw 'create_group: ou_dn is missing.' }
        Assert-GroupName $P.name 'create_group'
        if ($P.scope -notin @('global', 'domainlocal', 'universal')) { throw 'create_group: unknown scope.' }
        if ($P.category -notin @('security', 'distribution')) { throw 'create_group: unknown category.' }
        if (-not (Test-DnUnder $P.ou_dn @($Cfg.AllowedGroupRoots))) { throw 'create_group: the target OU is outside the groups this worker may change.' }
        $newDn = 'CN=' + (($P.name -replace '([\\,+"<>;=#])', '\$1')) + ',' + $P.ou_dn
        if (Test-PrivilegedGroupDn $newDn @($Cfg.PrivilegedGroups)) { throw 'create_group: that name belongs to an administrative group.' }
        return
    }
    if (-not $P.group_dn -or $P.group_dn -isnot [string]) { throw "$Op`: group_dn is missing." }
    Assert-GroupAllowed $P.group_dn $Cfg
    if ($Op -eq 'update_group') {
        if ($null -eq $P.name -and $null -eq $P.description) { throw 'update_group: nothing to change.' }
        if ($null -ne $P.name) {
            Assert-GroupName $P.name 'update_group'
            $parent = Get-DnParent $P.group_dn
            if (Test-PrivilegedGroupDn ('CN=' + $P.name + ',' + $parent) @($Cfg.PrivilegedGroups)) { throw 'update_group: that name belongs to an administrative group.' }
        }
        if ($null -ne $P.description -and $P.description.Length -gt 1024) { throw 'update_group: description is too long.' }
    }
}

function Resolve-TargetGroup {
    # The group an operation acts on, re-read from AD and re-checked against this worker's own scope.
    param([string]$Dn, [hashtable]$Cfg)
    $srv = Get-AdServerArgs $Cfg
    $g = Get-ADGroup -Identity $Dn -Properties adminCount, member, description @srv
    if (-not $g) { throw 'Group not found.' }
    Assert-GroupAllowed $g.DistinguishedName $Cfg
    if ($g.adminCount -eq 1) { throw 'Protected (adminCount=1) groups are never changed by this worker.' }
    $g
}

function Assert-GroupAllowed {
    param([string]$GroupDn, [hashtable]$Cfg)
    if (-not (Test-DnUnder $GroupDn @($Cfg.AllowedGroupRoots))) { throw 'Group is outside the groups this worker may change.' }
    if (Test-PrivilegedGroupDn $GroupDn @($Cfg.PrivilegedGroups)) { throw 'Membership of administrative groups is never changed by this worker.' }
}

# ------------------------------------------------------------------------------------------------ AD access (thin, mockable)
function Get-AdsiEntry {
    # DirectorySearcher (not Get-ADObject) because only LDAP returns the FULL objectClass chain,
    # which is what proves the account really is an inetOrgPerson.
    param([string]$Dn, [string]$Server)
    $props = 'objectclass', 'objectcategory', 'samaccounttype', 'useraccountcontrol', 'pwdlastset', 'objectsid',
             'objectguid', 'userprincipalname', 'memberof', 'distinguishedname'
    $path = if ($Server) { "LDAP://$Server/$Dn" } else { "LDAP://$Dn" }
    $root = New-Object System.DirectoryServices.DirectoryEntry($path)
    try {
        $ds = New-Object System.DirectoryServices.DirectorySearcher($root, '(objectClass=*)', [string[]]$props, [System.DirectoryServices.SearchScope]::Base)
        $r = $ds.FindOne()
        if (-not $r) { return $null }
        $h = @{}
        foreach ($k in $props) { $h[$k] = @($r.Properties[$k]) }
        $h
    } finally { $root.Dispose() }
}

function Get-AdServerArgs {
    param([hashtable]$Cfg)
    if ($Cfg.Server) { return @{ Server = $Cfg.Server } }
    @{}
}

function Resolve-TargetUser {
    # The account an operation acts on, re-checked against this worker's own scope.
    param([string]$Guid, [hashtable]$Cfg)
    $srv = Get-AdServerArgs $Cfg
    $u = Get-ADUser -Identity ([guid]$Guid) -Properties adminCount, distinguishedName, memberOf @srv
    if (-not $u) { throw 'Account not found.' }
    if (-not (Test-DnUnder $u.DistinguishedName @($Cfg.AllowedOuRoots))) { throw 'Account is outside the OUs this worker may manage.' }
    if ($u.adminCount -eq 1) { throw 'Protected (adminCount=1) accounts are never changed by this worker.' }
    $u
}

# ------------------------------------------------------------------------------------------------ handlers
function Invoke-CreateUser {
    param([hashtable]$P, [string]$Password, [hashtable]$Cfg)
    $srv = Get-AdServerArgs $Cfg
    $sam = $P.sam
    $esc = ConvertTo-LdapFilterValue $sam
    if (Get-ADObject -LDAPFilter "(sAMAccountName=$esc)" @srv) { throw "An account with sAMAccountName '$sam' already exists." }
    $ou = Get-ADObject -Identity $P.ou_dn @srv
    if (-not $ou) { throw 'Target OU does not exist.' }

    $attrs = @{
        sAMAccountName = $sam; userPrincipalName = $P.upn; displayName = $P.display_name
        givenName = $P.given_name; sn = $P.sn
        userAccountControl = 514   # NORMAL_ACCOUNT + ACCOUNTDISABLE: created disabled, enabled only after the password is set
    }
    $optional = @{ mail = 'mail'; department = 'department'; title = 'title'; office = 'physicalDeliveryOfficeName'
                   phone = 'telephoneNumber'; mobile = 'mobile'; company = 'company'; employee_id = 'employeeID'
                   description = 'description' }
    foreach ($k in $optional.Keys) {
        $v = Remove-ControlChars ([string]$P[$k])
        if ($v) { $attrs[$optional[$k]] = $v }
    }

    # The environment's account class. Deliberately New-ADObject, never New-ADUser: see docs/ad-validation.
    $created = New-ADObject -Name $P.cn -Type $P.object_class -Path $P.ou_dn -OtherAttributes $attrs -PassThru @srv
    $dn = [string]$created.DistinguishedName
    $step = 'set password'
    try {
        $secure = ConvertTo-SecureString -String $Password -AsPlainText -Force
        Set-ADAccountPassword -Identity $dn -Reset -NewPassword $secure @srv
        $step = 'force password change'
        if ($P.must_change_password -ne $false) { Set-ADUser -Identity $dn -ChangePasswordAtLogon $true @srv }
        $step = 'enable account'
        Enable-ADAccount -Identity $dn @srv
        foreach ($g in @($P.group_dns | Where-Object { $_ })) {
            $step = 'add to group'
            Add-ADGroupMember -Identity $g -Members $dn @srv
        }
    } catch {
        $msg = Hide-Secret $_.Exception.Message $Password
        $rolled = 'the account was removed again'
        try { Remove-ADObject -Identity $dn -Confirm:$false @srv } catch { $rolled = 'ROLLBACK FAILED, remove the account manually' }
        throw "Failed at step '$step': $msg. $rolled."
    }
    $res = @{ dn = $dn }
    try {
        $raw = Get-AdsiEntry -Dn $dn -Server $Cfg.Server
        if ($raw) {
            $ins = ConvertTo-Inspection $raw $dn
            $res.guid = $ins.guid; $res.sid = $ins.sid; $res.inspection = $ins
        }
    } catch { Write-WorkerLog "Inspection after create failed: $($_.Exception.Message)" 'WARN' }
    $res
}

function Invoke-AdJob {
    <# Executes one validated job. Returns the result hashtable; throws on failure. #>
    param([hashtable]$Job, [hashtable]$Cfg)
    Assert-JobAllowed $Job $Cfg
    $p = $Job.payload
    $srv = Get-AdServerArgs $Cfg
    switch ($Job.op) {
        'create_user' { return Invoke-CreateUser $p $Job.password $Cfg }
        'set_enabled' {
            $u = Resolve-TargetUser $p.guid $Cfg
            if ($p.enabled) { Enable-ADAccount -Identity $u.DistinguishedName @srv } else { Disable-ADAccount -Identity $u.DistinguishedName @srv }
            return @{ enabled = [bool]$p.enabled }
        }
        'unlock' {
            $u = Resolve-TargetUser $p.guid $Cfg
            Unlock-ADAccount -Identity $u.DistinguishedName @srv
            return @{}
        }
        'reset_password' {
            $u = Resolve-TargetUser $p.guid $Cfg
            try {
                $secure = ConvertTo-SecureString -String $Job.password -AsPlainText -Force
                Set-ADAccountPassword -Identity $u.DistinguishedName -Reset -NewPassword $secure @srv
                if ($p.must_change -ne $false) { Set-ADUser -Identity $u.DistinguishedName -ChangePasswordAtLogon $true @srv }
            } catch { throw (Hide-Secret $_.Exception.Message $Job.password) }
            return @{}
        }
        'create_group' {
            $scope = @{ global = 'Global'; domainlocal = 'DomainLocal'; universal = 'Universal' }[$p.scope]
            $cat = @{ security = 'Security'; distribution = 'Distribution' }[$p.category]
            $args2 = @{ Name = $p.name; SamAccountName = $p.name; Path = $p.ou_dn; GroupScope = $scope; GroupCategory = $cat }
            if ($p.description) { $args2.Description = [string]$p.description }
            New-ADGroup @args2 @srv
            $newDn = 'CN=' + (($p.name -replace '([\\,+"<>;=#])', '\$1')) + ',' + $p.ou_dn
            $g = Get-ADGroup -Identity $newDn @srv
            if (-not $g) { throw 'The group was created but could not be read back.' }
            return @{ dn = [string]$g.DistinguishedName }
        }
        'update_group' {
            $g = Resolve-TargetGroup $p.group_dn $Cfg
            $dn = [string]$g.DistinguishedName
            if ($null -ne $p.description) { Set-ADGroup -Identity $dn -Description ([string]$p.description) @srv }
            if ($null -ne $p.name -and $p.name -ne $g.Name) {
                Rename-ADObject -Identity $dn -NewName $p.name @srv
                $dn = 'CN=' + (($p.name -replace '([\\,+"<>;=#])', '\$1')) + ',' + (Get-DnParent $dn)
                Set-ADGroup -Identity $dn -SamAccountName $p.name @srv
            }
            return @{ dn = $dn }
        }
        'delete_group' {
            $g = Resolve-TargetGroup $p.group_dn $Cfg
            $n = @($g.member).Count
            if ($n -gt 0 -and $p.force -ne $true) { throw "delete_group: the group has $n member(s) and the job did not confirm deleting it." }
            Remove-ADGroup -Identity ([string]$g.DistinguishedName) -Confirm:$false @srv
            return @{ members_removed = $n }
        }
        'add_to_group' {
            $u = Resolve-TargetUser $p.guid $Cfg
            $already = @($u.memberOf) -contains $p.group_dn
            if (-not $already) { Add-ADGroupMember -Identity $p.group_dn -Members $u.DistinguishedName @srv }
            return @{ changed = (-not $already) }
        }
        'remove_from_group' {
            $u = Resolve-TargetUser $p.guid $Cfg
            $member = @($u.memberOf) -contains $p.group_dn
            if ($member) { Remove-ADGroupMember -Identity $p.group_dn -Members $u.DistinguishedName -Confirm:$false @srv }
            return @{ changed = $member }
        }
    }
}

# ------------------------------------------------------------------------------------------------ security events
# The ONLY events this worker will ever read or report. Logon successes (4624) are left out on purpose: volume.
$script:CollectibleEventIds = @(4625, 4740, 4720, 4722, 4725, 4726, 4738, 4767, 4723, 4724, 4728, 4729, 4732, 4733, 4756, 4757)
$script:GroupEventIds = @(4728, 4729, 4732, 4733, 4756, 4757)

function ConvertFrom-SecurityEventXml {
    <# Pure: one event's XML -> the small normalised record the backend stores, or $null when it is not wanted
       (unsupported id, or about a computer account). Passwords are not in these events, and nothing else is copied. #>
    param([Parameter(Mandatory)][string]$Xml)
    $x = [xml]$Xml
    $sys = $x.Event.System
    # PowerShell's XML adapter hands back a plain string for a text-only element and an XmlElement when it has
    # attributes (e.g. EventID Qualifiers), and "Name" on an element is its tag, not its attribute: be explicit.
    function local:Txt($n) { if ($n -is [string]) { $n } elseif ($n) { $n.InnerText } else { '' } }
    $id = [int](Txt $sys.EventID)
    if ($id -notin $script:CollectibleEventIds) { return $null }
    $d = @{}
    foreach ($n in @($x.Event.EventData.Data)) {
        if ($n -is [System.Xml.XmlElement]) { $k = $n.GetAttribute('Name'); if ($k) { $d[$k] = [string]$n.InnerText } }
    }
    function local:V($k) { $v = $d[$k]; if ($null -eq $v -or $v -eq '-' -or $v -eq '::1') { '' } else { Remove-ControlChars $v 256 } }
    $rec = @{
        record_id = [int64](Txt $sys.EventRecordID)
        event_id  = $id
        time      = ([datetime]::Parse($sys.TimeCreated.GetAttribute('SystemTime'), [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal)).ToString('yyyy-MM-ddTHH:mm:ss.fffZ')
        actor = ''; target = ''; group = ''; member_dn = ''; source_ip = ''; workstation = ''; detail = ''
    }
    if ($id -in $script:GroupEventIds) {
        $rec.group = V 'TargetUserName'; $rec.member_dn = V 'MemberName'; $rec.actor = V 'SubjectUserName'
        $rec.target = ''
    } else {
        $rec.target = V 'TargetUserName'
        if ($rec.target.EndsWith('$')) { return $null }   # machine accounts are noise for these rules
        switch ($id) {
            4625 { $rec.source_ip = V 'IpAddress'; $rec.workstation = V 'WorkstationName'
                   $rec.detail = ('logon type {0}, status {1}/{2}' -f (V 'LogonType'), (V 'Status'), (V 'SubStatus')) }
            4740 { $rec.workstation = V 'TargetDomainName' }   # for a lockout this is the caller computer
            default { $rec.actor = V 'SubjectUserName' }
        }
    }
    $rec
}

function Get-SecurityEventBatch {
    # Thin wrapper over Get-WinEvent (mockable). Returns normalised records with RecordId > $AfterRecordId, oldest first.
    param([string]$ComputerName, [long]$AfterRecordId, [datetime]$Since, [int]$Max = 200, [int[]]$Ids)
    $filter = @{ LogName = 'Security'; Id = $Ids; StartTime = $Since }
    $p = @{ FilterHashtable = $filter; ErrorAction = 'Stop' }
    if ($ComputerName -and $ComputerName -ne $env:COMPUTERNAME -and $ComputerName -ne 'localhost') { $p.ComputerName = $ComputerName }
    try { $raw = @(Get-WinEvent @p) }
    catch {
        if ($_.FullyQualifiedErrorId -like '*NoMatchingEventsFound*') { return @{ Events = @(); LastRecordId = $AfterRecordId; More = $false } }
        throw
    }
    $out = @()
    foreach ($e in ($raw | Where-Object { $_.RecordId -gt $AfterRecordId } | Sort-Object RecordId | Select-Object -First $Max)) {
        $r = ConvertFrom-SecurityEventXml $e.ToXml()
        if ($r) { $out += , $r }
    }
    # Records dropped as unwanted still advance the cursor, otherwise they would be re-read forever.
    $last = ($raw | Where-Object { $_.RecordId -gt $AfterRecordId } | Sort-Object RecordId | Select-Object -First $Max | Select-Object -Last 1)
    @{ Events = $out; LastRecordId = $(if ($last) { [int64]$last.RecordId } else { $AfterRecordId }); More = ($raw | Where-Object { $_.RecordId -gt $AfterRecordId }).Count -gt $Max }
}

function Invoke-EventCollection {
    <# One pass over every configured source DC. Never throws: a failure is reported to the backend (which alerts on
       it) so a broken collector is visible instead of silent. The backend holds the bookmark, so this keeps no state. #>
    param([hashtable]$Cfg, [string]$Token, [int[]]$BackendIds)
    $ids = @($BackendIds | Where-Object { $_ -in $script:CollectibleEventIds })
    if ($ids.Count -eq 0) { $ids = $script:CollectibleEventIds }
    $sources = @($Cfg.EventSources | Where-Object { $_ })
    if ($sources.Count -eq 0) { $sources = @($env:COMPUTERNAME) }
    foreach ($src in $sources) {
        $hostKey = ([string]$src).ToLowerInvariant()
        try {
            $cur = Invoke-WorkerApi GET ('/events/cursor?source_host=' + [uri]::EscapeDataString($hostKey)) $null $Cfg $Token
            $after = 0; $since = (Get-Date).ToUniversalTime().AddMinutes(-[int]$Cfg.EventLookbackMinutes)
            if ($cur.record_id) {
                $after = [int64]$cur.record_id
                if ($cur.occurred_at) { $since = ([datetime]::Parse($cur.occurred_at, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal)).AddMinutes(-5) }
            }
            do {
                $b = Get-SecurityEventBatch -ComputerName $src -AfterRecordId $after -Since $since -Max ([int]$Cfg.EventBatchSize) -Ids $ids
                $events = @($b.Events)
                $resp = Invoke-WorkerApi POST '/events' @{ source_host = $hostKey; events = $events; error = '' } $Cfg $Token 60
                if ($events.Count -gt 0) { Write-WorkerLog "Events from ${hostKey}: $($resp.accepted) new, $($resp.duplicates) known" }
                $after = $b.LastRecordId
                if (-not $resp.collecting) { break }
            } while ($b.More)
        } catch {
            $msg = Remove-ControlChars ("{0}: {1}" -f $hostKey, $_.Exception.Message) 280
            Write-WorkerLog "Event collection failed: $msg" 'WARN'
            try { [void](Invoke-WorkerApi POST '/events' @{ source_host = $hostKey; events = @(); error = $msg } $Cfg $Token) } catch { }
        }
    }
}

# ------------------------------------------------------------------------------------------------ backend protocol
function Invoke-WorkerApi {
    param([string]$Method, [string]$Path, $Body, [hashtable]$Cfg, [string]$Token, [int]$TimeoutSec = 30)
    $uri = $Cfg.ServerUrl.TrimEnd('/') + '/api/v1/worker' + $Path
    $args2 = @{ Uri = $uri; Method = $Method; TimeoutSec = $TimeoutSec; UseBasicParsing = $true
                Headers = @{ Authorization = "Bearer $Token" } }
    if ($null -ne $Body) {
        $args2.Body = [System.Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 8 -Compress))
        $args2.ContentType = 'application/json; charset=utf-8'
    }
    $resp = Invoke-RestMethod @args2
    ConvertTo-Hashtable $resp
}

function Get-HttpStatus {
    param($ErrorRecord)
    try { return [int]$ErrorRecord.Exception.Response.StatusCode } catch { return 0 }
}

function Send-JobResult {
    # A finished job's result must not be lost to a network blip, so retry before giving up.
    param([int]$JobId, [bool]$Ok, $Result, [string]$ErrorText, [hashtable]$Cfg, [string]$Token)
    $body = @{ ok = $Ok }
    if ($Ok) { $body.result = $Result } else { $body.error = $ErrorText }
    for ($i = 1; $i -le 5; $i++) {
        try {
            [void](Invoke-WorkerApi POST "/jobs/$JobId/result" $body $Cfg $Token)
            return $true
        } catch {
            $code = Get-HttpStatus $_
            if ($code -in 404, 409, 401) { Write-WorkerLog "Result for job $JobId was refused (HTTP $code)." 'ERROR'; return $false }
            Start-Sleep -Seconds ([Math]::Min(30, 2 * $i))
        }
    }
    Write-WorkerLog "Could not deliver the result of job $JobId. The backend will time the job out." 'ERROR'
    $false
}

function Confirm-JobReceipt {
    # A claim is only a lease. Tell the backend we hold the job BEFORE changing anything; if it refuses (the lease
    # lapsed and another worker was given the job) or cannot be reached, the job is skipped, never run twice.
    param([int]$JobId, [hashtable]$Cfg, [string]$Token)
    for ($i = 1; $i -le 3; $i++) {
        try {
            [void](Invoke-WorkerApi POST "/jobs/$JobId/ack" @{} $Cfg $Token)
            return $true
        } catch {
            $code = Get-HttpStatus $_
            if ($code -in 404, 409, 401) { Write-WorkerLog "Job $JobId is no longer ours (HTTP $code); skipping it." 'WARN'; return $false }
            Start-Sleep -Seconds $i
        }
    }
    Write-WorkerLog "Could not acknowledge job $JobId; skipping it (the backend will hand it out again)." 'WARN'
    $false
}

function Invoke-OneJob {
    param([hashtable]$Job, [hashtable]$Cfg, [string]$Token)
    $id = [int]$Job.id
    $pw = [string]$Job.password
    if (-not (Confirm-JobReceipt $id $Cfg $Token)) { $Job.password = $null; $pw = $null; return }
    $target = ''
    if ($Job.payload -is [hashtable] -and $Job.payload.sam) { $target = $Job.payload.sam }
    Write-WorkerLog "Job $id $($Job.op) $target"
    $ok = $false; $result = $null; $err = ''
    try {
        $result = Invoke-AdJob $Job $Cfg
        $ok = $true
        Write-WorkerLog "Job $id done"
    } catch {
        $err = Hide-Secret $_.Exception.Message $pw
        Write-WorkerLog "Job $id failed: $err" 'ERROR'
    } finally {
        $Job.password = $null; $pw = $null
    }
    [void](Send-JobResult $id $ok $result $err $Cfg $Token)
}

function Start-AdWorker {
    <# Main loop. Returns only when the backend revokes the token or -Once finishes. #>
    param([Parameter(Mandatory)][hashtable]$Cfg, [switch]$Once, [int]$MaxIdlePolls = 0)
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch { }
    $token = Get-WorkerToken $Cfg
    Initialize-WorkerLog $Cfg.LogFile
    Write-WorkerLog "Worker $script:WorkerVersion starting; backend $($Cfg.ServerUrl)"
    $lastBeat = [datetime]::MinValue
    $lastEvents = [datetime]::MinValue
    $collect = $false
    $backendIds = @()
    $backoff = 2
    $idle = 0
    while ($true) {
        try {
            if (((Get-Date) - $lastBeat).TotalSeconds -ge $Cfg.HeartbeatSec) {
                $info = Invoke-WorkerApi POST '/heartbeat' @{ version = $script:WorkerVersion; host = [Environment]::MachineName } $Cfg $token
                if ($info.object_class -and $info.object_class -notin @($Cfg.AllowedObjectClasses)) {
                    Write-WorkerLog "Backend creates '$($info.object_class)' accounts but this worker only allows: $(@($Cfg.AllowedObjectClasses) -join ', ')." 'WARN'
                }
                $collect = [bool]$Cfg.CollectEvents -and [bool]$info.event_collection
                $backendIds = @($info.event_ids | ForEach-Object { [int]$_ })
                $lastBeat = Get-Date
            }
            if ($collect -and ((Get-Date) - $lastEvents).TotalSeconds -ge $Cfg.EventPollSec) {
                Invoke-EventCollection $Cfg $token $backendIds
                $lastEvents = Get-Date
            }
            $resp = Invoke-WorkerApi POST '/claim' @{} $Cfg $token ($Cfg.PollTimeoutSec)
            $backoff = 2
            if ($resp.job) {
                $idle = 0
                Invoke-OneJob $resp.job $Cfg $token
                if ($Once) { return }
            } else {
                $idle++
                if ($Once -and $MaxIdlePolls -gt 0 -and $idle -ge $MaxIdlePolls) { return }
            }
        } catch {
            $code = Get-HttpStatus $_
            if ($code -eq 401) { Write-WorkerLog 'The backend rejected this worker token (rotated or disabled). Stopping.' 'ERROR'; throw }
            if ($code -eq 409) { Write-WorkerLog 'The backend says the domain is disabled. Waiting.' 'WARN' }
            else { Write-WorkerLog "Backend unreachable or failed: $($_.Exception.Message)" 'WARN' }
            Start-Sleep -Seconds $backoff
            $backoff = [Math]::Min(60, $backoff * 2)
        }
    }
}

Export-ModuleMember -Function *
