# Pester 5. The ActiveDirectory cmdlets are replaced by stubs, so these tests prove the worker's LOGIC
# (allow-list, ordering, rollback, secret handling, protocol). They cannot prove behaviour against a real domain.
BeforeAll {
    # Stubs standing in for the ActiveDirectory module so Pester can mock them on any machine.
    foreach ($n in 'New-ADObject', 'Get-ADObject', 'Get-ADUser', 'Set-ADUser', 'Set-ADAccountPassword', 'Enable-ADAccount',
                   'Disable-ADAccount', 'Unlock-ADAccount', 'Add-ADGroupMember', 'Remove-ADGroupMember', 'Remove-ADObject',
                   'New-ADGroup', 'Get-ADGroup', 'Set-ADGroup', 'Remove-ADGroup', 'Rename-ADObject') {
        Set-Item -Path "function:global:$n" -Value { [CmdletBinding()] param(
            $Name, $Type, $Path, $OtherAttributes, [switch]$PassThru, $Identity, $Members, $LDAPFilter, $Server,
            $NewPassword, [switch]$Reset, $ChangePasswordAtLogon, $Properties, [switch]$Confirm, $SamAccountName, $GroupScope, $GroupCategory, $Description, $NewName) }
    }
    Import-Module (Join-Path $PSScriptRoot '..' 'AdWorker.psm1') -Force

    $script:Cfg = @{
        ServerUrl = 'https://admgr.example.com'; Server = 'dc01'
        AllowedOuRoots = @('OU=Agents,DC=corp,DC=example,DC=com')
        AllowedGroupRoots = @('OU=Groups,DC=corp,DC=example,DC=com')
        AllowedObjectClasses = @('inetOrgPerson'); RequiredSamPrefix = 'genex.'; MaxSamLength = 20
        PrivilegedGroups = @('domain admins', 'enterprise admins', 'administrators')
    }
    function script:NewJob($overrides = @{}) {
        $p = @{ ou_dn = 'OU=Agents,DC=corp,DC=example,DC=com'; cn = 'Emp One'; sam = 'genex.emp1'; upn = 'emp1@corp.example.com'
                display_name = 'Emp One'; given_name = 'Emp'; sn = 'One'; object_class = 'inetOrgPerson'
                must_change_password = $true; group_dns = @('CN=VPN Users,OU=Groups,DC=corp,DC=example,DC=com') }
        foreach ($k in $overrides.Keys) { $p[$k] = $overrides[$k] }
        @{ id = 7; op = 'create_user'; payload = $p; password = 'Sup3r-Secret-pw!' }
    }
    $script:Guid = '11111111-1111-1111-1111-111111111111'
}

Describe 'pure helpers' {
    . {
        It 'Test-DnUnder honours boundaries, case and spaces' {
            Test-DnUnder 'CN=a,OU=Agents,DC=x,DC=y' @('OU=Agents,DC=x,DC=y') | Should -BeTrue
            Test-DnUnder 'cn=a, ou=agents, dc=x, dc=y' @('OU=Agents,DC=x,DC=y') | Should -BeTrue
            Test-DnUnder 'OU=Agents,DC=x,DC=y' @('OU=Agents,DC=x,DC=y') | Should -BeTrue
            Test-DnUnder 'CN=a,OU=NotAgents,DC=x,DC=y' @('OU=Agents,DC=x,DC=y') | Should -BeFalse
            Test-DnUnder 'CN=a,OU=Agents,DC=x,DC=y,OU=Evil' @('OU=Agents,DC=x,DC=y') | Should -BeFalse
            Test-DnUnder 'CN=a,DC=x,DC=y' @() | Should -BeFalse
        }
        It 'Get-DnParent skips escaped commas' {
            Get-DnParent 'CN=Smith\, John,OU=A,DC=x' | Should -Be 'OU=A,DC=x'
        }
        It 'escapes LDAP filter metacharacters' {
            ConvertTo-LdapFilterValue 'a*)(objectClass=*' | Should -Be 'a\2a\29\28objectClass=\2a'
            ConvertTo-LdapFilterValue 'x\y' | Should -Be 'x\5cy'
        }
        It 'recognises privileged groups, and refuses odd DNs' {
            $priv = @('domain admins')
            Test-PrivilegedGroupDn 'CN=Domain Admins,CN=Users,DC=x' $priv | Should -BeTrue
            Test-PrivilegedGroupDn 'CN=VPN Users,OU=Groups,DC=x' $priv | Should -BeFalse
            Test-PrivilegedGroupDn 'OU=Groups,DC=x' $priv | Should -BeTrue
        }
        It 'strips control characters and caps length' {
            Remove-ControlChars "a`r`nb`t" | Should -Be 'ab'
            (Remove-ControlChars ('x' * 500)).Length | Should -Be 256
        }
        It 'converts JSON objects to hashtables recursively, keeping arrays' {
            $h = ConvertTo-Hashtable ('{"a":{"b":[1,2],"c":"x"},"d":[]}' | ConvertFrom-Json)
            $h.a.b.Count | Should -Be 2
            $h.a.c | Should -Be 'x'
            @($h.d).Count | Should -Be 0
        }
        It 'Hide-Secret masks the password' {
            Hide-Secret 'bad value Sup3r-Secret-pw! here' 'Sup3r-Secret-pw!' | Should -Be 'bad value *** here'
        }
        It 'builds the inspection the backend verifies (full class chain, SID, GUID, enabled flag)' {
            $guid = [guid]'2f1e5c3a-0d4b-4a8e-9c11-aabbccddeeff'
            $sidBytes = [byte[]](1, 5, 0, 0, 0, 0, 0, 5, 21, 0, 0, 0, 1, 0, 0, 0, 2, 0, 0, 0, 3, 0, 0, 0, 0x51, 0x04, 0, 0)
            $raw = @{ objectclass = @('top', 'person', 'organizationalPerson', 'user', 'inetOrgPerson')
                      objectcategory = @('CN=Person,CN=Schema,CN=Configuration,DC=x'); samaccounttype = @([int64]805306368)
                      useraccountcontrol = @(512); pwdlastset = @([int64]0); objectsid = @(, $sidBytes)
                      objectguid = @(, $guid.ToByteArray()); userprincipalname = @('a@x'); memberof = @('CN=G,DC=x') }
            $i = ConvertTo-Inspection $raw 'CN=a,DC=x'
            $i.object_classes | Should -Contain 'inetOrgPerson'
            $i.guid | Should -Be '2f1e5c3a-0d4b-4a8e-9c11-aabbccddeeff'
            $i.sid | Should -Be 'S-1-5-21-1-2-3-1105'
            $i.enabled | Should -BeTrue
            $i.pwd_last_set | Should -Be 0
            $i.groups | Should -Be @('CN=G,DC=x')
            $raw.useraccountcontrol = @(514)
            (ConvertTo-Inspection $raw 'CN=a,DC=x').enabled | Should -BeFalse
        }
    }
}

Describe 'configuration' {
    . {
        BeforeAll {
            $script:base = @{ ServerUrl = 'https://h'; AllowedOuRoots = @('OU=A,DC=x'); TokenFile = 'C:\t'; AllowedObjectClasses = @('inetOrgPerson') }
        }
        It 'accepts a valid config' { { Test-WorkerConfig ($base.Clone()) } | Should -Not -Throw }
        It 'refuses plain http unless explicitly allowed' {
            $c = $base.Clone(); $c.ServerUrl = 'http://h'
            { Test-WorkerConfig $c } | Should -Throw '*https*'
            $c.AllowInsecureHttp = $true
            { Test-WorkerConfig $c } | Should -Not -Throw
        }
        It 'requires an OU scope' {
            $c = $base.Clone(); $c.AllowedOuRoots = @()
            { Test-WorkerConfig $c } | Should -Throw '*AllowedOuRoots*'
        }
        It 'refuses unknown object classes' {
            $c = $base.Clone(); $c.AllowedObjectClasses = @('computer')
            { Test-WorkerConfig $c } | Should -Throw '*not supported*'
        }
        It 'loads the shipped example and always protects the built-in admin groups' {
            $cfg = Get-WorkerConfig -Path (Join-Path $PSScriptRoot '..' 'config.example.psd1')
            $cfg.PrivilegedGroups | Should -Contain 'domain admins'
            $cfg.AllowedObjectClasses | Should -Be @('inetOrgPerson')
        }
    }
}

Describe 'job validation (runs before any AD cmdlet)' {
    . {
        It 'accepts a well-formed create_user' { { Assert-JobAllowed (NewJob) $Cfg } | Should -Not -Throw }
        It 'accepts the Enterprise prefix' {
            { Assert-JobAllowed (NewJob @{ sam = 'ent.genex.emp1' }) $Cfg } | Should -Throw '*must start with*'
            $both = $Cfg.Clone(); $both.RequiredSamPrefix = @('genex.', 'ent.genex.')
            { Assert-JobAllowed (NewJob @{ sam = 'ent.genex.emp1' }) $both } | Should -Not -Throw
        }
        It 'rejects unknown operations' {
            $j = NewJob; $j.op = 'delete_user'
            { Assert-JobAllowed $j $Cfg } | Should -Throw '*not allowed*'
        }
        It 'rejects <why>' -ForEach @(
            @{ why = 'a class other than inetOrgPerson'; o = @{ object_class = 'user' } }
            @{ why = 'a sam without the required prefix'; o = @{ sam = 'bob.smith' } }
            @{ why = 'a sam longer than 20'; o = @{ sam = 'genex.abcdefghijklmnop' } }
            @{ why = 'a sam with odd characters'; o = @{ sam = 'genex.a b' } }
            @{ why = 'an OU outside the allowed roots'; o = @{ ou_dn = 'OU=Servers,DC=corp,DC=example,DC=com' } }
            @{ why = 'an OU that only looks similar'; o = @{ ou_dn = 'OU=Agents,DC=corp,DC=example,DC=com,OU=x' } }
            @{ why = 'an administrative group'; o = @{ group_dns = @('CN=Domain Admins,OU=Groups,DC=corp,DC=example,DC=com') } }
            @{ why = 'a group outside the group roots'; o = @{ group_dns = @('CN=Helpdesk,CN=Users,DC=corp,DC=example,DC=com') } }
            @{ why = 'a bad UPN'; o = @{ upn = 'not-a-upn' } }
            @{ why = 'a CN with control characters'; o = @{ cn = "a`nb" } }
        ) {
            { Assert-JobAllowed (NewJob $o) $Cfg } | Should -Throw
        }
        It 'requires a password for create/reset and forbids one elsewhere' {
            $j = NewJob; $j.password = $null
            { Assert-JobAllowed $j $Cfg } | Should -Throw '*password*'
            $u = @{ id = 1; op = 'unlock'; payload = @{ guid = $Guid }; password = 'x' }
            { Assert-JobAllowed $u $Cfg } | Should -Throw '*Unexpected password*'
        }
        It 'validates guid and group for group operations' {
            { Assert-JobAllowed @{ op = 'unlock'; payload = @{ guid = 'not-a-guid' } } $Cfg } | Should -Throw '*GUID*'
            { Assert-JobAllowed @{ op = 'add_to_group'; payload = @{ guid = $Guid; group_dn = 'CN=Administrators,OU=Groups,DC=corp,DC=example,DC=com' } } $Cfg } | Should -Throw '*administrative*'
            { Assert-JobAllowed @{ op = 'set_enabled'; payload = @{ guid = $Guid; enabled = 'yes' } } $Cfg } | Should -Throw '*true or false*'
        }
    }
}

Describe 'create_user' {
    . {
        BeforeEach {
            $global:AdCalls = New-Object System.Collections.ArrayList
            $script:attrsSeen = $null
            Mock Get-ADObject -ModuleName AdWorker { if ($LDAPFilter) { $null } else { [pscustomobject]@{ DistinguishedName = $Identity } } }
            Mock New-ADObject -ModuleName AdWorker { [void]$global:AdCalls.Add("New-ADObject:$Type"); $script:attrsSeen = $OtherAttributes; [pscustomobject]@{ DistinguishedName = "CN=$Name,$Path" } }
            Mock Set-ADAccountPassword -ModuleName AdWorker { [void]$global:AdCalls.Add('Set-ADAccountPassword') }
            Mock Set-ADUser -ModuleName AdWorker { [void]$global:AdCalls.Add("Set-ADUser:$ChangePasswordAtLogon") }
            Mock Enable-ADAccount -ModuleName AdWorker { [void]$global:AdCalls.Add('Enable-ADAccount') }
            Mock Add-ADGroupMember -ModuleName AdWorker { [void]$global:AdCalls.Add('Add-ADGroupMember') }
            Mock Remove-ADObject -ModuleName AdWorker { [void]$global:AdCalls.Add('Remove-ADObject') }
            Mock Get-AdsiEntry -ModuleName AdWorker { $null }
        }
        It 'creates with New-ADObject -Type inetOrgPerson, disabled, then password, change-at-logon, enable, groups' {
            $r = Invoke-AdJob (NewJob) $Cfg
            $r.dn | Should -Be 'CN=Emp One,OU=Agents,DC=corp,DC=example,DC=com'
            ($global:AdCalls -join ',') | Should -Be 'New-ADObject:inetOrgPerson,Set-ADAccountPassword,Set-ADUser:True,Enable-ADAccount,Add-ADGroupMember'
            $script:attrsSeen.userAccountControl | Should -Be 514
            $script:attrsSeen.sAMAccountName | Should -Be 'genex.emp1'
        }
        It 'never passes the password to New-ADObject' {
            [void](Invoke-AdJob (NewJob) $Cfg)
            ($script:attrsSeen.Values -join '|') | Should -Not -Match 'Sup3r'
        }
        It 'does not create anything when the sam already exists' {
            Mock Get-ADObject -ModuleName AdWorker { if ($LDAPFilter) { [pscustomobject]@{ DistinguishedName = 'x' } } }
            { Invoke-AdJob (NewJob) $Cfg } | Should -Throw '*already exists*'
            Should -ModuleName AdWorker -Invoke New-ADObject -Times 0 -Exactly
        }
        It 'rolls the account back when the password is rejected, and the message hides the password' {
            Mock Set-ADAccountPassword -ModuleName AdWorker { throw 'The password Sup3r-Secret-pw! does not meet the complexity requirements' }
            $err = $null
            try { Invoke-AdJob (NewJob) $Cfg } catch { $err = $_.Exception.Message }
            $err | Should -Match 'removed again'
            $err | Should -Not -Match 'Sup3r'
            $global:AdCalls | Should -Contain 'Remove-ADObject'
            $global:AdCalls | Should -Not -Contain 'Enable-ADAccount'
        }
        It 'rolls back when a group add fails and reports a failed rollback honestly' {
            Mock Add-ADGroupMember -ModuleName AdWorker { throw 'denied' }
            Mock Remove-ADObject -ModuleName AdWorker { throw 'also denied' }
            { Invoke-AdJob (NewJob) $Cfg } | Should -Throw '*ROLLBACK FAILED*'
        }
        It 'returns the inspection built from LDAP when available' {
            Mock Get-AdsiEntry -ModuleName AdWorker { @{ objectclass = @('top', 'person', 'organizationalPerson', 'user', 'inetOrgPerson'); useraccountcontrol = @(512)
                                    objectguid = @(, ([guid]'2f1e5c3a-0d4b-4a8e-9c11-aabbccddeeff').ToByteArray()) } }
            $r = Invoke-AdJob (NewJob) $Cfg
            $r.inspection.object_classes | Should -Contain 'inetOrgPerson'
            $r.guid | Should -Be '2f1e5c3a-0d4b-4a8e-9c11-aabbccddeeff'
        }
        It 'refuses to run a job outside the allow-list without touching AD' {
            { Invoke-AdJob (NewJob @{ object_class = 'user' }) $Cfg } | Should -Throw
            Should -ModuleName AdWorker -Invoke New-ADObject -Times 0 -Exactly
        }
    }
}

Describe 'operations on existing accounts' {
    . {
        BeforeEach {
            $script:user = [pscustomobject]@{ DistinguishedName = 'CN=Emp,OU=Agents,DC=corp,DC=example,DC=com'; adminCount = 0; memberOf = @() }
            Mock Get-ADUser -ModuleName AdWorker { $script:user }
            Mock Enable-ADAccount -ModuleName AdWorker {}; Mock Disable-ADAccount -ModuleName AdWorker {}; Mock Unlock-ADAccount -ModuleName AdWorker {}
            Mock Add-ADGroupMember -ModuleName AdWorker {}; Mock Remove-ADGroupMember -ModuleName AdWorker {}; Mock Set-ADAccountPassword -ModuleName AdWorker {}; Mock Set-ADUser -ModuleName AdWorker {}
        }
        It 'enables and disables' {
            Invoke-AdJob @{ op = 'set_enabled'; payload = @{ guid = $Guid; enabled = $false } } $Cfg | Out-Null
            Should -ModuleName AdWorker -Invoke Disable-ADAccount -Times 1 -Exactly
            Invoke-AdJob @{ op = 'set_enabled'; payload = @{ guid = $Guid; enabled = $true } } $Cfg | Out-Null
            Should -ModuleName AdWorker -Invoke Enable-ADAccount -Times 1 -Exactly
        }
        It 'refuses accounts outside the OU scope' {
            $script:user.DistinguishedName = 'CN=Svc,OU=Servers,DC=corp,DC=example,DC=com'
            { Invoke-AdJob @{ op = 'unlock'; payload = @{ guid = $Guid } } $Cfg } | Should -Throw '*outside the OUs*'
            Should -ModuleName AdWorker -Invoke Unlock-ADAccount -Times 0 -Exactly
        }
        It 'refuses protected adminCount=1 accounts' {
            $script:user.adminCount = 1
            { Invoke-AdJob @{ op = 'set_enabled'; payload = @{ guid = $Guid; enabled = $false } } $Cfg } | Should -Throw '*Protected*'
            Should -ModuleName AdWorker -Invoke Disable-ADAccount -Times 0 -Exactly
        }
        It 'group add/remove are idempotent' {
            $g = 'CN=VPN Users,OU=Groups,DC=corp,DC=example,DC=com'
            (Invoke-AdJob @{ op = 'add_to_group'; payload = @{ guid = $Guid; group_dn = $g } } $Cfg).changed | Should -BeTrue
            $script:user.memberOf = @($g)
            (Invoke-AdJob @{ op = 'add_to_group'; payload = @{ guid = $Guid; group_dn = $g } } $Cfg).changed | Should -BeFalse
            Should -ModuleName AdWorker -Invoke Add-ADGroupMember -Times 1 -Exactly
            (Invoke-AdJob @{ op = 'remove_from_group'; payload = @{ guid = $Guid; group_dn = $g } } $Cfg).changed | Should -BeTrue
            $script:user.memberOf = @()
            (Invoke-AdJob @{ op = 'remove_from_group'; payload = @{ guid = $Guid; group_dn = $g } } $Cfg).changed | Should -BeFalse
            Should -ModuleName AdWorker -Invoke Remove-ADGroupMember -Times 1 -Exactly
        }
        It 'resets a password and forces a change' {
            Invoke-AdJob @{ op = 'reset_password'; payload = @{ guid = $Guid; must_change = $true }; password = 'Tmp-Pw-123!' } $Cfg | Out-Null
            Should -ModuleName AdWorker -Invoke Set-ADAccountPassword -Times 1 -Exactly -ParameterFilter { $Reset }
            Should -ModuleName AdWorker -Invoke Set-ADUser -Times 1 -Exactly -ParameterFilter { $ChangePasswordAtLogon -eq $true }
        }
        It 'does not leak the password through a reset error' {
            Mock Set-ADAccountPassword -ModuleName AdWorker { throw 'policy rejected Tmp-Pw-123!' }
            $err = try { Invoke-AdJob @{ op = 'reset_password'; payload = @{ guid = $Guid; must_change = $true }; password = 'Tmp-Pw-123!' } $Cfg } catch { $_.Exception.Message }
            $err | Should -Not -Match 'Tmp-Pw'
        }
    }
}

Describe 'group administration' {
    . {
        BeforeEach {
            $script:ou = 'OU=Groups,DC=corp,DC=example,DC=com'
            $script:grp = [pscustomobject]@{ DistinguishedName = 'CN=Team A,OU=Groups,DC=corp,DC=example,DC=com'; Name = 'Team A'; adminCount = 0; member = @() }
            Mock Get-ADGroup -ModuleName AdWorker { $script:grp }
            Mock New-ADGroup -ModuleName AdWorker {}; Mock Set-ADGroup -ModuleName AdWorker {}
            Mock Rename-ADObject -ModuleName AdWorker {}; Mock Remove-ADGroup -ModuleName AdWorker {}
        }
        It 'creates a group and reads it back' {
            $r = Invoke-AdJob @{ op = 'create_group'; payload = @{ name = 'Team A'; ou_dn = $script:ou; description = 'd'; scope = 'global'; category = 'security' } } $Cfg
            $r.dn | Should -Be 'CN=Team A,OU=Groups,DC=corp,DC=example,DC=com'
            Should -ModuleName AdWorker -Invoke New-ADGroup -Times 1 -Exactly -ParameterFilter { $GroupScope -eq 'Global' -and $GroupCategory -eq 'Security' -and $Path -eq 'OU=Groups,DC=corp,DC=example,DC=com' }
        }
        It 'refuses to create <why>' -ForEach @(
            @{ why = 'outside the groups roots'; o = @{ ou_dn = 'OU=Servers,DC=corp,DC=example,DC=com' } }
            @{ why = 'an administrative name'; o = @{ name = 'Domain Admins' } }
            @{ why = 'a name with a comma'; o = @{ name = 'a,b' } }
            @{ why = 'an unknown scope'; o = @{ scope = 'forest' } }
        ) {
            $p = @{ name = 'Team A'; ou_dn = $script:ou; scope = 'global'; category = 'security' }
            foreach ($k in $o.Keys) { $p[$k] = $o[$k] }
            { Invoke-AdJob @{ op = 'create_group'; payload = $p } $Cfg } | Should -Throw
            Should -ModuleName AdWorker -Invoke New-ADGroup -Times 0 -Exactly
        }
        It 'renames and changes the description' {
            $r = Invoke-AdJob @{ op = 'update_group'; payload = @{ group_dn = $script:grp.DistinguishedName; name = 'Team B'; description = 'x' } } $Cfg
            $r.dn | Should -Be 'CN=Team B,OU=Groups,DC=corp,DC=example,DC=com'
            Should -ModuleName AdWorker -Invoke Rename-ADObject -Times 1 -Exactly
            Should -ModuleName AdWorker -Invoke Set-ADGroup -Times 2 -Exactly
        }
        It 'refuses to touch administrative, protected or out-of-scope groups' {
            { Invoke-AdJob @{ op = 'delete_group'; payload = @{ group_dn = 'CN=Domain Admins,OU=Groups,DC=corp,DC=example,DC=com' } } $Cfg } | Should -Throw '*administrative*'
            { Invoke-AdJob @{ op = 'delete_group'; payload = @{ group_dn = 'CN=X,OU=Servers,DC=corp,DC=example,DC=com' } } $Cfg } | Should -Throw '*outside*'
            $script:grp.adminCount = 1
            { Invoke-AdJob @{ op = 'delete_group'; payload = @{ group_dn = $script:grp.DistinguishedName } } $Cfg } | Should -Throw '*Protected*'
            Should -ModuleName AdWorker -Invoke Remove-ADGroup -Times 0 -Exactly
        }
        It 'deletes an empty group, and a non-empty one only when confirmed' {
            Invoke-AdJob @{ op = 'delete_group'; payload = @{ group_dn = $script:grp.DistinguishedName } } $Cfg | Out-Null
            Should -ModuleName AdWorker -Invoke Remove-ADGroup -Times 1 -Exactly
            $script:grp.member = @('CN=a,OU=x', 'CN=b,OU=x')
            { Invoke-AdJob @{ op = 'delete_group'; payload = @{ group_dn = $script:grp.DistinguishedName } } $Cfg } | Should -Throw '*member*'
            Should -ModuleName AdWorker -Invoke Remove-ADGroup -Times 1 -Exactly
            (Invoke-AdJob @{ op = 'delete_group'; payload = @{ group_dn = $script:grp.DistinguishedName; force = $true } } $Cfg).members_removed | Should -Be 2
            Should -ModuleName AdWorker -Invoke Remove-ADGroup -Times 2 -Exactly
        }
    }
}

Describe 'job runner' {
    . {
        BeforeEach {
            $script:posted = $null
            $global:AdPaths = New-Object System.Collections.ArrayList
            Mock Write-WorkerLog -ModuleName AdWorker {}
            Mock Invoke-WorkerApi -ModuleName AdWorker { [void]$global:AdPaths.Add($Path); $script:posted = @{ Path = $Path; Body = $Body }; @{} }
        }
        It 'reports success with the result and clears the password from the job object' {
            Mock Invoke-AdJob -ModuleName AdWorker { @{ dn = 'CN=x' } }
            $job = NewJob
            Invoke-OneJob $job $Cfg 'adw_tok'
            ($global:AdPaths -join ',') | Should -Be '/jobs/7/ack,/jobs/7/result'   # acknowledge first, then report
            $script:posted.Path | Should -Be '/jobs/7/result'
            $script:posted.Body.ok | Should -BeTrue
            $script:posted.Body.result.dn | Should -Be 'CN=x'
            $job.password | Should -BeNullOrEmpty
        }
        It 'reports failure without the password in the error or the log' {
            Mock Invoke-AdJob -ModuleName AdWorker { throw 'rejected Sup3r-Secret-pw!' }
            Invoke-OneJob (NewJob) $Cfg 'adw_tok'
            $script:posted.Body.ok | Should -BeFalse
            $script:posted.Body.error | Should -Not -Match 'Sup3r'
            Should -ModuleName AdWorker -Invoke Write-WorkerLog -Times 0 -ParameterFilter { $Message -match 'Sup3r' }
        }
        It 'does not run a job the backend no longer lets it have' {
            Mock -ModuleName AdWorker Invoke-AdJob { throw 'must not run' }
            Mock -ModuleName AdWorker Get-HttpStatus { 409 }
            Mock -ModuleName AdWorker Invoke-WorkerApi { throw 'conflict' }
            $job = NewJob
            Invoke-OneJob $job $Cfg 'adw_tok'
            Should -ModuleName AdWorker -Invoke Invoke-AdJob -Times 0 -Exactly
            $job.password | Should -BeNullOrEmpty
        }
        It 'does not run a job it could not acknowledge' {
            Mock -ModuleName AdWorker Start-Sleep {}
            Mock -ModuleName AdWorker Get-HttpStatus { 0 }
            Mock -ModuleName AdWorker Invoke-WorkerApi { throw 'network down' }
            Mock -ModuleName AdWorker Invoke-AdJob { throw 'must not run' }
            Invoke-OneJob (NewJob) $Cfg 'adw_tok'
            Should -ModuleName AdWorker -Invoke Invoke-AdJob -Times 0 -Exactly
        }
        It 'retries delivery of a result, then stops when the backend refuses it' {
            Mock Start-Sleep -ModuleName AdWorker {}
            $script:n = 0
            Mock Invoke-WorkerApi -ModuleName AdWorker { $script:n++; throw 'network down' }
            Send-JobResult 1 $true @{} '' $Cfg 'adw_tok' | Should -BeFalse
            $script:n | Should -Be 5
        }
    }
}


Describe 'security event collection' {
    BeforeAll {
        function script:EvXml($id, $rid, $data, $time = '2026-12-23T11:59:30.123456700Z') {
            $d = ($data.GetEnumerator() | ForEach-Object { "<Data Name='$($_.Key)'>$($_.Value)</Data>" }) -join ''
            "<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><EventID>$id</EventID><EventRecordID>$rid</EventRecordID><TimeCreated SystemTime='$time'/></System><EventData>$d</EventData></Event>"
        }
    }
    It 'parses a lockout (caller computer, no actor)' {
        $r = ConvertFrom-SecurityEventXml (EvXml 4740 77 @{ TargetUserName = 'bob'; TargetDomainName = 'WS-12'; SubjectUserName = 'DC01$' })
        $r.event_id | Should -Be 4740; $r.record_id | Should -Be 77; $r.target | Should -Be 'bob'; $r.workstation | Should -Be 'WS-12'
        $r.time | Should -Be '2026-12-23T11:59:30.123Z'
    }
    It 'parses a failed logon, treating - as empty' {
        $r = ConvertFrom-SecurityEventXml (EvXml 4625 5 @{ TargetUserName = 'carol'; IpAddress = '10.1.2.3'; WorkstationName = '-'; LogonType = '3'; Status = '0xc000006d'; SubStatus = '0xc000006a' })
        $r.source_ip | Should -Be '10.1.2.3'; $r.workstation | Should -Be ''; $r.detail | Should -Be 'logon type 3, status 0xc000006d/0xc000006a'
    }
    It 'parses a group add with member and actor, leaving target empty' {
        $r = ConvertFrom-SecurityEventXml (EvXml 4728 9 @{ TargetUserName = 'Domain Admins'; MemberName = 'CN=eve,OU=Agents,DC=x'; SubjectUserName = 'mallory' })
        $r.group | Should -Be 'Domain Admins'; $r.member_dn | Should -Be 'CN=eve,OU=Agents,DC=x'; $r.actor | Should -Be 'mallory'; $r.target | Should -Be ''
    }
    It 'parses a password reset with the actor' {
        (ConvertFrom-SecurityEventXml (EvXml 4724 3 @{ TargetUserName = 'dave'; SubjectUserName = 'helpdesk' })).actor | Should -Be 'helpdesk'
    }
    It 'copes with an EventID that carries a Qualifiers attribute' {
        $x = (EvXml 4724 3 @{ TargetUserName = 'dave'; SubjectUserName = 'helpdesk' }).Replace('<EventID>4724', "<EventID Qualifiers='0'>4724")
        (ConvertFrom-SecurityEventXml $x).event_id | Should -Be 4724
    }
    It 'drops events that are not on the list and computer accounts' {
        ConvertFrom-SecurityEventXml (EvXml 4624 1 @{ TargetUserName = 'bob' }) | Should -BeNullOrEmpty
        ConvertFrom-SecurityEventXml (EvXml 4740 2 @{ TargetUserName = 'WS-12$' }) | Should -BeNullOrEmpty
    }
    It 'copies nothing beyond the normalised fields' {
        $r = ConvertFrom-SecurityEventXml (EvXml 4720 4 @{ TargetUserName = 'genex.x'; SubjectUserName = 'svc'; SomethingSecret = 'hunter2'; PrivilegeList = 'x' })
        ($r.Values -join '|') | Should -Not -Match 'hunter2'
    }
    Context 'collection pass' {
        BeforeEach {
            $global:Posts = New-Object System.Collections.ArrayList
            Mock -ModuleName AdWorker Write-WorkerLog {}
            Mock -ModuleName AdWorker Invoke-WorkerApi {
                if ($Method -eq 'GET') { return @{ record_id = 10; occurred_at = '2026-12-23T11:00:00Z' } }
                [void]$global:Posts.Add($Body); @{ accepted = 1; duplicates = 0; collecting = $true } }
        }
        It 'resumes from the backend cursor and reports in batches until nothing is left' {
            $global:Calls = 0
            Mock -ModuleName AdWorker Get-SecurityEventBatch {
                $global:Calls++
                if ($global:Calls -eq 1) { @{ Events = @(@{ record_id = 11; event_id = 4740 }); LastRecordId = 11; More = $true } }
                else { @{ Events = @(@{ record_id = 12; event_id = 4740 }); LastRecordId = 12; More = $false } } }
            Invoke-EventCollection @{ EventSources = @('DC01'); EventLookbackMinutes = 15; EventBatchSize = 1 } 'tok' @(4740, 9999)
            $global:Posts.Count | Should -Be 2
            $global:Posts[0].source_host | Should -Be 'dc01'
            Should -ModuleName AdWorker -Invoke Get-SecurityEventBatch -Times 1 -Exactly -ParameterFilter { $AfterRecordId -eq 10 }
            Should -ModuleName AdWorker -Invoke Get-SecurityEventBatch -Times 1 -Exactly -ParameterFilter { $AfterRecordId -eq 11 }
            # an id the backend asks for that this worker was never built to read is ignored
            Should -ModuleName AdWorker -Invoke Get-SecurityEventBatch -Times 2 -ParameterFilter { ($Ids -join ',') -eq '4740' }
        }
        It 'reports a read failure to the backend instead of failing silently' {
            Mock -ModuleName AdWorker Get-SecurityEventBatch { throw 'Attempted to perform an unauthorized operation.' }
            { Invoke-EventCollection @{ EventSources = @('dc01'); EventLookbackMinutes = 15; EventBatchSize = 200 } 'tok' @() } | Should -Not -Throw
            $global:Posts[-1].error | Should -Match 'unauthorized'
            @($global:Posts[-1].events).Count | Should -Be 0
        }
    }
}
