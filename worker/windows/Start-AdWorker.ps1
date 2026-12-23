#requires -Version 5.1
<#
.SYNOPSIS  Runs the AD Control Center worker.
.EXAMPLE   .\Start-AdWorker.ps1 -ConfigPath C:\ProgramData\AdWorker\config.psd1
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ConfigPath,
    [switch]$Once
)
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'AdWorker.psm1') -Force
if (-not (Get-Module -ListAvailable -Name ActiveDirectory) -and -not (Get-Command Get-ADUser -ErrorAction SilentlyContinue)) {
    throw 'The ActiveDirectory PowerShell module (RSAT) is required on this machine.'
}
if (Get-Module -ListAvailable -Name ActiveDirectory) { Import-Module ActiveDirectory }
$cfg = Get-WorkerConfig -Path $ConfigPath
Start-AdWorker -Cfg $cfg -Once:$Once
