#requires -Version 5.1
# Helper for the Pushnote Inno Setup installer/uninstaller.
#
# Runs scripts\install.ps1 in a child PowerShell process, captures its output
# into a log file, and exits with install.ps1's exit code. Used from the
# installer's [Code] section so failures surface in the wizard and the log
# survives outside %TEMP%.
#
# Compatible with Windows PowerShell 5.1.

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ScriptPath,
    [string]$Archive = '',
    [string]$InstallDir = '',
    [string]$LogPath = '',
    [switch]$Gpu,
    [switch]$Uninstall,
    [switch]$KeepAppDir
)

$ErrorActionPreference = 'Continue'

$childArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $ScriptPath)
if ($Uninstall) { $childArgs += '-Uninstall' }
if ($KeepAppDir) { $childArgs += '-KeepAppDir' }
if ($Archive) { $childArgs += @('-FromArchive', $Archive) }
if ($InstallDir) { $childArgs += @('-InstallDir', $InstallDir) }
if ($Gpu) { $childArgs += '-Gpu' }

$output = @()
$code = 1
try {
    $raw = & powershell.exe @childArgs 2>&1
    $code = $LASTEXITCODE
    foreach ($line in @($raw)) {
        $output += [string]$line
    }
} catch {
    $output += ('run-install.ps1: error: ' + $_.Exception.Message)
    $code = 1
}
if ($null -eq $code) { $code = 1 }

if ($LogPath) {
    try {
        $parent = Split-Path -Parent $LogPath
        if ($parent -and -not (Test-Path -LiteralPath $parent)) {
            New-Item -ItemType Directory -Force -Path $parent | Out-Null
        }
        $header = @(
            ('# run-install.ps1: {0}' -f (Get-Date).ToString('s')),
            ('# command: powershell.exe ' + ($childArgs -join ' ')),
            ('# exit code: ' + [string]$code),
            ''
        )
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [IO.File]::WriteAllLines($LogPath, [string[]]($header + $output), $utf8NoBom)
    } catch {
        # Logging must never mask the real exit code.
    }
}
foreach ($line in $output) { Write-Output $line }
exit $code
