#requires -Version 5.1
#requires -RunAsAdministrator
<#
.SYNOPSIS
  Installs the AD Control Center worker as a scheduled task that runs under a (group) managed service account.

.DESCRIPTION
  - copies the worker files to -InstallDir
  - creates -DataDir (config, token, log) and restricts it to SYSTEM, Administrators and the service account
  - stores the worker token you paste (never echoed, never passed on a command line)
  - registers a startup task that restarts itself if it stops

  It does NOT delegate any rights in Active Directory. Do that deliberately, see docs/worker.md.

.EXAMPLE
  # gMSA created beforehand with New-ADServiceAccount and installed with Install-ADServiceAccount
  .\Install-AdWorker.ps1 -ServiceAccount 'CORP\svc-adworker$' -WhatIf
  .\Install-AdWorker.ps1 -ServiceAccount 'CORP\svc-adworker$' -Start
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory)][string]$ServiceAccount,
    [string]$InstallDir = (Join-Path $env:ProgramFiles 'AdWorker'),
    [string]$DataDir = (Join-Path $env:ProgramData 'AdWorker'),
    [string]$TaskName = 'AD Control Center Worker',
    [switch]$Start
)
$ErrorActionPreference = 'Stop'
$src = $PSScriptRoot
if ($ServiceAccount -notmatch '\$$') {
    Write-Warning 'The account name does not end in $: a gMSA is strongly recommended (no password to store or rotate by hand).'
}
if (-not (Get-Module -ListAvailable -Name ActiveDirectory)) {
    throw 'RSAT ActiveDirectory module not found. Install it first: Install-WindowsFeature RSAT-AD-PowerShell (server) or Add-WindowsCapability (client).'
}

if ($PSCmdlet.ShouldProcess($InstallDir, 'Copy worker files')) {
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    Copy-Item -Path (Join-Path $src 'AdWorker.psm1'), (Join-Path $src 'Start-AdWorker.ps1') -Destination $InstallDir -Force
    # Code that the task runs must not be writable by the service account or by ordinary users.
    $acl = Get-Acl $InstallDir
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($who in 'NT AUTHORITY\SYSTEM', 'BUILTIN\Administrators') {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($who, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
    }
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($ServiceAccount, 'ReadAndExecute', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
    Set-Acl -Path $InstallDir -AclObject $acl
}

$config = Join-Path $DataDir 'config.psd1'
$tokenFile = Join-Path $DataDir 'token.txt'
if ($PSCmdlet.ShouldProcess($DataDir, 'Create data directory with restricted access')) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
    $acl = Get-Acl $DataDir
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($who in 'NT AUTHORITY\SYSTEM', 'BUILTIN\Administrators') {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($who, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
    }
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($ServiceAccount, 'Modify', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
    Set-Acl -Path $DataDir -AclObject $acl

    if (-not (Test-Path $config)) {
        Copy-Item (Join-Path $src 'config.example.psd1') $config
        Write-Host "A template config was written to $config. EDIT IT (server URL, OUs, groups) before starting the worker." -ForegroundColor Yellow
    }
    if (-not (Test-Path $tokenFile)) {
        $secure = Read-Host -AsSecureString -Prompt 'Paste the worker token from Admin > AD workers'
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { Set-Content -Path $tokenFile -Value ([Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)) -Encoding ASCII -NoNewline }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    }
}

if ($PSCmdlet.ShouldProcess($TaskName, 'Register scheduled task')) {
    $arg = '-NoProfile -ExecutionPolicy RemoteSigned -File "{0}" -ConfigPath "{1}"' -f (Join-Path $InstallDir 'Start-AdWorker.ps1'), $config
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId $ServiceAccount -LogonType Password -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    Write-Host "Task '$TaskName' registered for $ServiceAccount."
    if ($Start) { Start-ScheduledTask -TaskName $TaskName; Write-Host 'Started.' }
    else { Write-Host "Review $config, then run: Start-ScheduledTask -TaskName '$TaskName'" }
}
