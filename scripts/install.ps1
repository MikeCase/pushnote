#requires -Version 5.1
# Pushnote per-user installer / uninstaller for Windows.
#
# Works from a local checkout (.\scripts\install.ps1) or standalone:
#   irm https://raw.githubusercontent.com/MikeCase/pushnote/main/scripts/install.ps1 -OutFile install.ps1
#   .\install.ps1
#
# The standalone path downloads the latest GitHub Release asset
# pushnote-windows-x86_64.zip.
#
# Compatible with Windows PowerShell 5.1 (no ternary / null-coalescing).

[CmdletBinding()]
param(
    [switch]$Update,
    [switch]$Uninstall,
    [switch]$Purge,
    [switch]$KeepAppDir,
    [string]$FromArchive = '',
    [string]$PrebuiltDir = $env:PUSHNOTE_PREBUILT_DIR,
    [string]$InstallDir = $env:PUSHNOTE_INSTALL_DIR,
    [switch]$Gpu,
    [switch]$NoStartup,
    [switch]$NoStart,
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Script:DefaultRepo = 'MikeCase/pushnote'
$Script:DefaultAsset = 'pushnote-windows-x86_64.zip'
$Script:MinPython = '3.12'
$Script:TempDirs = @()

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

function Say {
    param([string]$Message)
    Write-Host "==> $Message"
}

function Cleanup-Temp {
    foreach ($d in @($Script:TempDirs)) {
        if ($d -and (Test-Path -LiteralPath $d)) {
            Remove-Item -LiteralPath $d -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    $Script:TempDirs = @()
}

function Fail {
    param([string]$Message)
    Cleanup-Temp
    [Console]::Error.WriteLine("install.ps1: error: $Message")
    exit 1
}

function Invoke-Native {
    # Run an external program without letting stderr output trigger a
    # terminating NativeCommandError under $ErrorActionPreference = 'Stop'
    # (Windows PowerShell 5.1 does this when stderr is redirected, e.g. *>).
    # Output flows to the caller's streams; the exit code is left in
    # $LASTEXITCODE for the caller to check.
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @()
    )
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $code = 1
    try {
        & $FilePath @Arguments
        $code = $LASTEXITCODE
    } catch {
        Write-Host ("warning: could not run ${FilePath}: " + $_.Exception.Message)
        $code = 1
    } finally {
        $ErrorActionPreference = $prev
    }
    $global:LASTEXITCODE = $code
}

function New-TempDir {
    $root = [Environment]::GetEnvironmentVariable('TEMP')
    if (-not $root) { $root = [IO.Path]::GetTempPath() }
    $d = Join-Path $root ("pushnote-install-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Force -Path $d | Out-Null
    $Script:TempDirs += $d
    return $d
}

function Resolve-FullPath {
    param([string]$Path)
    if ([IO.Path]::IsPathRooted($Path)) {
        return [IO.Path]::GetFullPath($Path)
    }
    return [IO.Path]::GetFullPath((Join-Path (Get-Location).Path $Path))
}

function Trim-TrailingBackslash {
    param([string]$Path)
    $p = $Path.TrimEnd('\')
    # Keep drive roots like C:\ intact.
    if ($p -match '^[A-Za-z]:$') { $p = $p + '\' }
    if (-not $p) { $p = $Path }
    return $p
}

function Get-IpcPort {
    $port = 3946
    $raw = [Environment]::GetEnvironmentVariable('PUSHNOTE_IPC_PORT')
    if ($raw) {
        $parsed = 0
        if ([int]::TryParse(([string]$raw).Trim(), [ref]$parsed)) {
            if ($parsed -gt 0 -and $parsed -lt 65536) { $port = $parsed }
        }
    }
    return $port
}

function Get-JsonField {
    param($Object, [string]$Name)
    if ($null -eq $Object) { return $null }
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -eq $prop) { return $null }
    return $prop.Value
}

function Invoke-DaemonConfigGet {
    # One best-effort JSON-lines IPC request to the Windows daemon over TCP
    # loopback; returns the parsed response object or $null.
    param([int]$Port = 3946, [int]$TimeoutMs = 800)
    $client = $null
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $null }
        $client.EndConnect($iar)
        $stream = $client.GetStream()
        $stream.ReadTimeout = $TimeoutMs
        $stream.WriteTimeout = $TimeoutMs
        $req = [Text.Encoding]::UTF8.GetBytes("{`"cmd`":`"config.get`"}`n")
        $stream.Write($req, 0, $req.Length)
        $buf = New-Object byte[] 8192
        $sb = New-Object System.Text.StringBuilder
        while ($true) {
            $n = 0
            try { $n = $stream.Read($buf, 0, $buf.Length) } catch { break }
            if ($n -le 0) { break }
            [void]$sb.Append([Text.Encoding]::UTF8.GetString($buf, 0, $n))
            if ($sb.ToString().IndexOf("`n") -ge 0) { break }
        }
        $text = $sb.ToString()
        if (-not $text.Trim()) { return $null }
        $line = @($text -split "`n")[0].Trim()
        if (-not $line) { return $null }
        return ($line | ConvertFrom-Json)
    } catch {
        return $null
    } finally {
        if ($null -ne $client) {
            try { $client.Close() } catch { }
        }
    }
}

function Show-Usage {
    Write-Host @'
Usage: install.ps1 [options]

  (no options)          install or upgrade Pushnote for the current user
  -Update               reinstall/upgrade, preserving config, state and audio
  -Uninstall            stop Pushnote and remove installed files;
                        keeps config, state and kept audio
  -Purge                with -Uninstall, also remove config, state and kept audio
                        (never notes folders)
  -KeepAppDir           with -Uninstall, leave the install directory in place
                        (used by the Pushnote Setup uninstaller)
  -FromArchive PATH|URL install from a local release zip or http(s) URL
  -PrebuiltDir DIR      directory containing pushnote-overlay.exe and
                        pushnote-tray.exe (or set PUSHNOTE_PREBUILT_DIR)
  -InstallDir DIR       install directory (default:
                        %LOCALAPPDATA%\Programs\pushnote)
  -Gpu                  also install NVIDIA CUDA runtime wheels for faster-whisper
                        (nvidia-cublas-cu12, nvidia-cudnn-cu12, nvidia-cuda-nvrtc-cu12)
  -NoStartup            skip login autostart and Start Menu shortcuts
  -NoStart              do not launch Pushnote after installing
  -Help                 show this help

Environment: APPDATA, LOCALAPPDATA, PUSHNOTE_REPO (release repo for standalone
             installs), PUSHNOTE_PREBUILT_DIR, PUSHNOTE_INSTALL_DIR.
'@
}

function Get-UrlToFile {
    param([string]$Url, [string]$OutFile)
    try {
        $current = [Net.ServicePointManager]::SecurityProtocol
        [Net.ServicePointManager]::SecurityProtocol = $current -bor [Net.SecurityProtocolType]::Tls12
    } catch {
        # Older/newer runtime without Tls12: leave the default alone.
    }
    Invoke-WebRequest -Uri $Url -UseBasicParsing -OutFile $OutFile
}

function Expand-Zip {
    param([string]$ZipPath, [string]$Dest)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::ExtractToDirectory($ZipPath, $Dest)
}

function Test-Checksums {
    param([string]$Root, [string]$SumsPath)
    $rootFull = $Root.TrimEnd('\')
    foreach ($line in @(Get-Content -LiteralPath $SumsPath)) {
        $text = ([string]$line).Trim()
        if (-not $text) { continue }
        if ($text.StartsWith('#')) { continue }
        if ($text -notmatch '^([0-9A-Fa-f]{64})\s+\*?(.+)$') {
            Fail "malformed line in SHA256SUMS: $text"
        }
        $expected = $Matches[1].ToUpperInvariant()
        $rel = $Matches[2].Trim().Replace('/', '\')
        $path = Join-Path $rootFull $rel
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            Fail "SHA256SUMS lists a missing file: $rel"
        }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToUpperInvariant()
        if ($actual -ne $expected) {
            Fail "checksum mismatch for ${rel}: expected $expected, got $actual"
        }
        Write-Host "    ok  $rel"
    }
}

function Get-WheelVersion {
    # pushnote-<version>[-<build>]-<python>-<abi>-<platform>.whl -> <version>
    param([string]$Path)
    $name = Split-Path -Leaf ([string]$Path)
    if ($name -match '^pushnote-([^-]+)-(?:[^-]+-)?[^-]+-[^-]+-[^-]+\.whl$') {
        return $Matches[1]
    }
    return ''
}

function Get-ProjectVersion {
    # Read the [project] version from a checkout's pyproject.toml.
    param([string]$Root)
    $file = Join-Path $Root 'pyproject.toml'
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { return '' }
    try {
        foreach ($line in @(Get-Content -LiteralPath $file)) {
            if ([string]$line -match '^\s*version\s*=\s*"([^"]+)"') {
                return $Matches[1].Trim()
            }
        }
    } catch {
        return ''
    }
    return ''
}

function Find-Wheel {
    param(
        [string]$Dir,
        [string]$ExpectedVersion = ''
    )
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { return '' }
    $wheels = @(Get-ChildItem -LiteralPath $Dir -Filter 'pushnote-*.whl' -File |
        Sort-Object LastWriteTime -Descending)
    if ($wheels.Count -eq 0) { return '' }
    if ($ExpectedVersion) {
        # Never reuse a wheel left over from a different version: a stale
        # dist\pushnote-<old>-*.whl must not be installed over this checkout.
        foreach ($w in $wheels) {
            if ((Get-WheelVersion -Path $w.FullName) -ieq $ExpectedVersion) {
                return $w.FullName
            }
        }
        return ''
    }
    return $wheels[0].FullName
}

function Find-Uv {
    $cmd = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @()
    $userProfile = [Environment]::GetEnvironmentVariable('USERPROFILE')
    if ($userProfile) { $candidates += (Join-Path $userProfile '.local\bin\uv.exe') }
    $cargoHome = [Environment]::GetEnvironmentVariable('CARGO_HOME')
    if ($cargoHome) { $candidates += (Join-Path $cargoHome 'bin\uv.exe') }
    $localAppData = [Environment]::GetEnvironmentVariable('LOCALAPPDATA')
    if ($localAppData) { $candidates += (Join-Path $localAppData 'Programs\uv\uv.exe') }
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c -PathType Leaf)) { return $c }
    }
    return ''
}

function Test-PythonVersion {
    param([string]$Exe, [string[]]$Prefix)
    $all = @()
    if ($Prefix) { $all += $Prefix }
    $all += @('-c', 'import sys; print(sys.version_info[0]*100 + sys.version_info[1])')
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $out = $null
    $code = 1
    try {
        $out = & $Exe @all 2>$null
        $code = $LASTEXITCODE
    } catch {
        $code = 1
    } finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) { return $false }
    $text = ''
    if ($out) {
        $text = ([string]($out | Select-Object -First 1)).Trim()
    }
    if ($text -notmatch '^(\d+)$') { return $false }
    return ([int]$Matches[1] -ge 312)
}

function Find-Python {
    $candidates = @()
    $py = Get-Command py -CommandType Application -ErrorAction SilentlyContinue
    if ($py) {
        $candidates += @{ Exe = $py.Source; Prefix = @('-3.12') }
        $candidates += @{ Exe = $py.Source; Prefix = @('-3') }
        $candidates += @{ Exe = $py.Source; Prefix = @() }
    }
    foreach ($name in @('python', 'python3')) {
        $cmd = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue
        if ($cmd) { $candidates += @{ Exe = $cmd.Source; Prefix = @() } }
    }
    foreach ($c in $candidates) {
        if (Test-PythonVersion -Exe $c.Exe -Prefix $c.Prefix) { return $c }
    }
    return $null
}

function Expand-ReleaseArchive {
    param([string]$ZipPath, [string]$Label)
    $tmp = New-TempDir
    $dest = Join-Path $tmp 'extract'
    try {
        Expand-Zip -ZipPath $ZipPath -Dest $dest
    } catch {
        Fail "could not extract ${Label}: $($_.Exception.Message)"
    }
    $sums = Join-Path $dest 'SHA256SUMS'
    $hasSums = Test-Path -LiteralPath $sums -PathType Leaf
    if ($hasSums) {
        Say "verifying SHA256SUMS"
        Test-Checksums -Root $dest -SumsPath $sums
    } else {
        Write-Host 'note: SHA256SUMS not present in archive; skipping checksum check'
    }
    # Use the exact wheel named in SHA256SUMS when present (a release zip
    # carries one pushnote-<version>-*.whl); otherwise accept the only one.
    $archivedWheels = @(Get-ChildItem -LiteralPath $dest -Filter 'pushnote-*.whl' -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending)
    if ($archivedWheels.Count -eq 0) { Fail 'no pushnote-*.whl found in archive' }
    $wheel = ''
    if ($hasSums) {
        foreach ($line in @(Get-Content -LiteralPath $sums)) {
            $text = ([string]$line).Trim()
            if (-not $text -or $text.StartsWith('#')) { continue }
            if ($text -match '^[0-9A-Fa-f]{64}\s+\*?(pushnote-[^\\/]+\.whl)$') {
                $listed = $Matches[1].Trim()
                foreach ($w in $archivedWheels) {
                    if ($w.Name -ieq $listed) { $wheel = $w.FullName; break }
                }
                if ($wheel) { break }
            }
        }
    }
    if (-not $wheel) {
        if ($archivedWheels.Count -eq 1) {
            $wheel = $archivedWheels[0].FullName
        } else {
            $names = ($archivedWheels | ForEach-Object { $_.Name }) -join ', '
            Fail "multiple pushnote-*.whl files in archive and none matched SHA256SUMS: $names"
        }
    }
    $overlay = Join-Path $dest 'bin\pushnote-overlay.exe'
    $tray = Join-Path $dest 'bin\pushnote-tray.exe'
    if (-not (Test-Path -LiteralPath $overlay -PathType Leaf)) {
        Fail 'missing binary in archive: bin\pushnote-overlay.exe'
    }
    if (-not (Test-Path -LiteralPath $tray -PathType Leaf)) {
        Fail 'missing binary in archive: bin\pushnote-tray.exe'
    }
    return @{ Wheel = $wheel; Overlay = $overlay; Tray = $tray }
}

function Get-StartupDir {
    $dir = ''
    try { $dir = [Environment]::GetFolderPath('Startup') } catch { $dir = '' }
    if (-not $dir) {
        $appdata = [Environment]::GetEnvironmentVariable('APPDATA')
        if (-not $appdata) { $appdata = Join-Path $env:USERPROFILE 'AppData\Roaming' }
        $dir = Join-Path $appdata 'Microsoft\Windows\Start Menu\Programs\Startup'
    }
    return $dir
}

function Get-ProgramsDir {
    $dir = ''
    try { $dir = [Environment]::GetFolderPath('Programs') } catch { $dir = '' }
    if (-not $dir) {
        $appdata = [Environment]::GetEnvironmentVariable('APPDATA')
        if (-not $appdata) { $appdata = Join-Path $env:USERPROFILE 'AppData\Roaming' }
        $dir = Join-Path $appdata 'Microsoft\Windows\Start Menu\Programs'
    }
    return $dir
}

function New-Shortcut {
    param(
        [string]$LinkPath,
        [string]$TargetPath,
        [string]$Arguments = '',
        [string]$WorkingDirectory = '',
        [string]$Description = '',
        [string]$IconLocation = ''
    )
    $parent = Split-Path -Parent $LinkPath
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    $ws = New-Object -ComObject WScript.Shell
    try {
        $sc = $ws.CreateShortcut($LinkPath)
        $sc.TargetPath = $TargetPath
        if ($Arguments) { $sc.Arguments = $Arguments }
        if ($WorkingDirectory) { $sc.WorkingDirectory = $WorkingDirectory }
        if ($Description) { $sc.Description = $Description }
        if ($IconLocation) { $sc.IconLocation = $IconLocation }
        $sc.WindowStyle = 7
        $sc.Save()
    } finally {
        try { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($ws) } catch { }
    }
}

function Remove-Shortcuts {
    $startupDir = Get-StartupDir
    foreach ($name in @('Pushnote Daemon.lnk', 'Pushnote Tray.lnk')) {
        $p = Join-Path $startupDir $name
        if (Test-Path -LiteralPath $p) {
            Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
        }
    }
    $menuDir = Join-Path (Get-ProgramsDir) 'Pushnote'
    if (Test-Path -LiteralPath $menuDir) {
        Remove-Item -LiteralPath $menuDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Stop-InstallProcesses {
    param([string]$Root)
    $full = [IO.Path]::GetFullPath($Root).TrimEnd('\') + '\'
    $procs = @()
    try {
        $procs = @(Get-CimInstance -ClassName Win32_Process -ErrorAction Stop)
    } catch {
        try {
            $procs = @(Get-WmiObject -Class Win32_Process -ErrorAction Stop)
        } catch {
            $procs = @()
        }
    }
    $byPid = @{}
    $children = @{}
    foreach ($p in $procs) {
        if ($null -eq $p) { continue }
        $procId = 0
        try { $procId = [int]$p.ProcessId } catch { $procId = 0 }
        if ($procId -le 0) { continue }
        $byPid[$procId] = $p
        $ppid = 0
        try { $ppid = [int]$p.ParentProcessId } catch { $ppid = 0 }
        if ($ppid -gt 0) {
            if (-not $children.ContainsKey($ppid)) { $children[$ppid] = @() }
            $children[$ppid] = @($children[$ppid]) + $procId
        }
    }

    $matched = @{}
    foreach ($procId in @($byPid.Keys)) {
        $p = $byPid[$procId]
        $name = ''
        try { $name = [string]$p.Name } catch { $name = '' }
        if (-not $name) { continue }
        $lname = $name.ToLowerInvariant()
        $exe = ''
        try { $exe = [string]$p.ExecutablePath } catch { $exe = '' }
        $cmd = ''
        try { $cmd = [string]$p.CommandLine } catch { $cmd = '' }
        $exeNorm = ''
        if ($exe) { $exeNorm = $exe.Replace('/', '\') }
        $cmdNorm = ''
        if ($cmd) { $cmdNorm = $cmd.Replace('/', '\') }
        $exeInInstall = ($exeNorm -and $exeNorm.StartsWith($full, [StringComparison]::OrdinalIgnoreCase))
        $cmdRefsInstall = ($cmdNorm -and ($cmdNorm.IndexOf($full, [StringComparison]::OrdinalIgnoreCase) -ge 0))
        $isPushnoteExe = ($lname -eq 'pushnote-tray.exe' -or $lname -eq 'pushnote-overlay.exe' -or $lname -eq 'pushnote.exe')
        $isPython = ($lname -match '^pythonw?(?:[0-9.]+)?\.exe$')
        $isPyLauncher = ($lname -match '^pyw?(?:[0-9.]+)?\.exe$')
        if ($isPushnoteExe) {
            if ($exeInInstall -or $cmdRefsInstall) { $matched[$procId] = $true }
        } elseif ($isPython) {
            # On Windows the venv's pythonw.exe is a launcher: its
            # ExecutablePath is the base uv/python interpreter outside
            # InstallDir. Match both the installed venv python and any
            # python whose command line points into InstallDir.
            if ($exeInInstall) {
                $matched[$procId] = $true
            } elseif ($cmdRefsInstall -and ($cmd -match '(?i)pushnote')) {
                $matched[$procId] = $true
            }
        } elseif ($isPyLauncher -and $cmdRefsInstall -and ($cmd -match '(?i)pushnote')) {
            $matched[$procId] = $true
        }
    }

    # Follow children of matched processes: a venv pythonw.exe launcher
    # spawns the real base pythonw.exe, whose ExecutablePath and CommandLine
    # name only the base interpreter (no InstallDir). Include that child so
    # the daemon actually stops, while leaving a separate checkout's daemon
    # (whose launcher is under another path) alone.
    $queue = @($matched.Keys)
    $qi = 0
    while ($qi -lt $queue.Count) {
        $cur = $queue[$qi]
        $qi++
        if (-not $children.ContainsKey($cur)) { continue }
        foreach ($childId in @($children[$cur])) {
            if ($matched.ContainsKey($childId)) { continue }
            $cp = $byPid[$childId]
            if ($null -eq $cp) { continue }
            $cname = ''
            try { $cname = ([string]$cp.Name).ToLowerInvariant() } catch { $cname = '' }
            if ($cname -notmatch '^(?:pythonw?|pyw?|pushnote|pushnote-tray|pushnote-overlay)(?:[0-9.]+)?\.exe$') {
                continue
            }
            $ccexe = ''
            try { $ccexe = [string]$cp.ExecutablePath } catch { $ccexe = '' }
            $ccmd = ''
            try { $ccmd = [string]$cp.CommandLine } catch { $ccmd = '' }
            $cExeInInstall = ($ccexe -and $ccexe.Replace('/', '\').StartsWith($full, [StringComparison]::OrdinalIgnoreCase))
            $cCmdPushnote = ($ccmd -match '(?i)-m\s+pushnote\b') -or ($ccmd -match '(?i)pushnote')
            if ($cExeInInstall -or $cCmdPushnote) {
                $matched[$childId] = $true
                $queue += $childId
            }
        }
    }

    $targets = @($matched.Keys | Sort-Object)
    if ($targets.Count -eq 0) { return }
    Say ("stopping running Pushnote processes for {0} (PID {1})" -f $Root, ($targets -join ', '))
    foreach ($procId in $targets) {
        Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
    }
    $deadline = (Get-Date).AddSeconds(5)
    $alive = @()
    while ((Get-Date) -lt $deadline) {
        $alive = @($targets | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
        if ($alive.Count -eq 0) { break }
        Start-Sleep -Milliseconds 200
    }
    if ($alive.Count -gt 0) {
        Fail ("Pushnote is still running (PID {0}) and could not be stopped; it may have been started as administrator. Quit it from Task Manager or run this installer as administrator, then try again." -f ($alive -join ', '))
    }
    # Elevated processes can hide their ExecutablePath from a non-elevated query; catch them too.
    $left = @(Get-Process -Name 'pushnote-tray', 'pushnote-overlay' -ErrorAction SilentlyContinue)
    if ($left.Count -gt 0) {
        $ids = ($left | ForEach-Object { [string]$_.Id }) -join ', '
        Fail ("Pushnote is still running (PID {0}); it may have been started as administrator. Quit it from Task Manager or run this installer as administrator, then try again." -f $ids)
    }
}

function Add-UserPath {
    param([string]$Dir)
    $current = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($null -eq $current) { $current = '' }
    $parts = @()
    foreach ($p in ($current -split ';')) {
        if ($p -and $p.Trim() -ne '') { $parts += $p.Trim() }
    }
    $normDir = $Dir.TrimEnd('\')
    foreach ($p in $parts) {
        if ($p.TrimEnd('\') -ieq $normDir) { return $false }
    }
    $parts += $normDir
    [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')
    return $true
}

function Remove-UserPath {
    param([string]$Dir)
    $current = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($null -eq $current) { return $false }
    $normDir = $Dir.TrimEnd('\')
    $parts = @()
    $removed = $false
    foreach ($p in ($current -split ';')) {
        $t = $p.Trim()
        if (-not $t) { continue }
        if ($t.TrimEnd('\') -ieq $normDir) {
            $removed = $true
            continue
        }
        $parts += $t
    }
    if ($removed) {
        [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')
    }
    return $removed
}

function Remove-Tree {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return }
    Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $Path) {
        Start-Sleep -Milliseconds 300
        Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $Path) {
        Write-Host "warning: could not fully remove $Path"
    }
}

# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------

$AppDataRoot = [Environment]::GetEnvironmentVariable('APPDATA')
if (-not $AppDataRoot) { $AppDataRoot = Join-Path $env:USERPROFILE 'AppData\Roaming' }
$LocalAppDataRoot = [Environment]::GetEnvironmentVariable('LOCALAPPDATA')
if (-not $LocalAppDataRoot) { $LocalAppDataRoot = Join-Path $env:USERPROFILE 'AppData\Local' }

# Config/plugins live under %APPDATA%; state, runtime and kept audio under
# %LOCALAPPDATA% (see src/pushnote/paths.py).
$ConfigDir = Join-Path $AppDataRoot 'pushnote'
$LocalDataDir = Join-Path $LocalAppDataRoot 'pushnote'
$StateDir = Join-Path $LocalDataDir 'state'
$RuntimeDir = Join-Path $LocalDataDir 'run'
$KeepDir = Join-Path $LocalDataDir 'audio'

if (-not $InstallDir) {
    $InstallDir = Join-Path $LocalAppDataRoot 'Programs\pushnote'
}
$InstallDir = Trim-TrailingBackslash (Resolve-FullPath $InstallDir)

$ScriptDir = ''
if ($PSScriptRoot) { $ScriptDir = $PSScriptRoot }
$RepoRoot = ''
if ($ScriptDir) {
    $candidate = Split-Path -Parent $ScriptDir
    if ($candidate) {
        if ((Test-Path -LiteralPath (Join-Path $candidate 'pyproject.toml') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $candidate 'src\pushnote') -PathType Container)) {
            $RepoRoot = $candidate
        }
    }
}

# ---------------------------------------------------------------------------
# uninstall
# ---------------------------------------------------------------------------

function Invoke-Uninstall {
    Say "uninstalling Pushnote from $InstallDir"
    Stop-InstallProcesses -Root $InstallDir
    Remove-Shortcuts
    $binDir = Join-Path $InstallDir 'bin'
    if (Remove-UserPath -Dir $binDir) {
        Say "removed $binDir from your user PATH"
    }

    if ($KeepAppDir) {
        Say "leaving install directory in place for the Setup uninstaller: $InstallDir"
    } elseif (Test-Path -LiteralPath $InstallDir) {
        Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $InstallDir) {
            Start-Sleep -Milliseconds 500
            Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $InstallDir) {
            Fail "could not remove $InstallDir (close anything using it and try again)"
        }
    } else {
        Say "install directory not present: $InstallDir"
    }

    if ($Purge) {
        Remove-Tree -Path $LocalDataDir
        Remove-Tree -Path $ConfigDir
        Say 'removed installed files, shortcuts, config, state and kept audio (notes folders untouched)'
    } elseif ($KeepAppDir) {
        Say 'removed shortcuts and PATH entry; install directory left for the Setup uninstaller'
        Say "kept: $ConfigDir, $StateDir, $RuntimeDir, $KeepDir"
    } else {
        Say 'removed installed files, shortcuts and venv'
        Say "kept: $ConfigDir, $StateDir, $RuntimeDir, $KeepDir"
    }
    Say 'uninstall complete'
}

# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

try {
    if ($Help) {
        Show-Usage
        Cleanup-Temp
        exit 0
    }
    if ($Purge) { $Uninstall = $true }
    if ($Uninstall) {
        Invoke-Uninstall
        Cleanup-Temp
        exit 0
    }

    if ($Update) {
        Say 'updating Pushnote (config, state and kept audio are preserved)'
    }

    # -- tooling ------------------------------------------------------------
    $Uv = Find-Uv
    $PyExe = ''
    $PyPrefix = @()
    if ($Uv) {
        Say "using uv: $Uv"
    } else {
        $py = Find-Python
        if (-not $py) {
            Fail "Python $($Script:MinPython)+ is required (or uv); install Python from https://www.python.org/downloads/ or uv from https://astral.sh/uv and re-run"
        }
        $PyExe = $py.Exe
        $PyPrefix = $py.Prefix
        Say "using Python: $PyExe $($PyPrefix -join ' ')"
    }

    # -- acquire assets -----------------------------------------------------
    $OverlayExe = ''
    $TrayExe = ''
    $WheelPath = ''

    if ($FromArchive) {
        $tmp = New-TempDir
        $zipPath = ''
        if ($FromArchive -match '^(?i)https?://') {
            Say "downloading $FromArchive"
            $zipPath = Join-Path $tmp 'asset.zip'
            try {
                Get-UrlToFile -Url $FromArchive -OutFile $zipPath
            } catch {
                Fail "could not download $FromArchive ($($_.Exception.Message))"
            }
        } else {
            $zipPath = Resolve-FullPath $FromArchive
            if (-not (Test-Path -LiteralPath $zipPath -PathType Leaf)) {
                Fail "archive not found: $FromArchive"
            }
        }
        $assets = Expand-ReleaseArchive -ZipPath $zipPath -Label $FromArchive
        $OverlayExe = $assets.Overlay
        $TrayExe = $assets.Tray
        $WheelPath = $assets.Wheel
    } elseif ($RepoRoot -or $PrebuiltDir) {
        if ($PrebuiltDir) {
            $pdir = Resolve-FullPath $PrebuiltDir
            $OverlayExe = Join-Path $pdir 'pushnote-overlay.exe'
            $TrayExe = Join-Path $pdir 'pushnote-tray.exe'
            if (-not (Test-Path -LiteralPath $OverlayExe -PathType Leaf)) {
                Fail "pushnote-overlay.exe not found in $pdir"
            }
            if (-not (Test-Path -LiteralPath $TrayExe -PathType Leaf)) {
                Fail "pushnote-tray.exe not found in $pdir"
            }
        } else {
            $targetDir = ''
            $cargoTarget = [Environment]::GetEnvironmentVariable('CARGO_TARGET_DIR')
            if ($cargoTarget) {
                $targetDir = Join-Path $cargoTarget 'release'
            } else {
                $targetDir = Join-Path $RepoRoot 'overlay\target\release'
            }
            $OverlayExe = Join-Path $targetDir 'pushnote-overlay.exe'
            $TrayExe = Join-Path $targetDir 'pushnote-tray.exe'
            if (-not ((Test-Path -LiteralPath $OverlayExe -PathType Leaf) -and
                      (Test-Path -LiteralPath $TrayExe -PathType Leaf))) {
                $cargo = Get-Command cargo -CommandType Application -ErrorAction SilentlyContinue
                if (-not $cargo) {
                    Fail 'cargo not found and prebuilt binaries are missing; install Rust (rustup) or pass -PrebuiltDir'
                }
                Say 'building overlay + tray with cargo (this can take a minute)'
                Push-Location (Join-Path $RepoRoot 'overlay')
                try {
                    Invoke-Native -FilePath $cargo.Source -Arguments @('build', '--release')
                    if ($LASTEXITCODE -ne 0) { Fail 'cargo build --release failed' }
                } finally {
                    Pop-Location
                }
                if (-not (Test-Path -LiteralPath $OverlayExe -PathType Leaf)) {
                    Fail "pushnote-overlay.exe not found: $OverlayExe"
                }
                if (-not (Test-Path -LiteralPath $TrayExe -PathType Leaf)) {
                    Fail "pushnote-tray.exe not found: $TrayExe"
                }
            }
        }

        if (-not $RepoRoot) {
            Fail "no checkout found to take the wheel from; pass -FromArchive or run scripts\install.ps1 from the repository"
        }
        $distDir = Join-Path $RepoRoot 'dist'
        $expectedVersion = Get-ProjectVersion -Root $RepoRoot
        if ($expectedVersion) {
            # Only reuse a wheel built for the checkout's version. A stale
            # dist\pushnote-<old>-*.whl (from an earlier version) must not be
            # installed over the current source; rebuild instead.
            $WheelPath = Find-Wheel -Dir $distDir -ExpectedVersion $expectedVersion
            if (-not $WheelPath) {
                foreach ($w in @(Get-ChildItem -LiteralPath $distDir -Filter 'pushnote-*.whl' -File -ErrorAction SilentlyContinue)) {
                    if ((Get-WheelVersion -Path $w.FullName) -ine $expectedVersion) {
                        Write-Host ("note: ignoring stale wheel {0} (checkout is version {1})" -f $w.Name, $expectedVersion)
                    }
                }
            }
        } else {
            Write-Host 'warning: could not read version from pyproject.toml; using any pushnote wheel in dist'
            $WheelPath = Find-Wheel -Dir $distDir
        }
        if (-not $WheelPath) {
            if ($expectedVersion) {
                Say "building Python wheel for version $expectedVersion"
            } else {
                Say 'building Python wheel'
            }
            Push-Location $RepoRoot
            try {
                if ($Uv) {
                    Invoke-Native -FilePath $Uv -Arguments @('build', '--wheel', '--out-dir', $distDir)
                    if ($LASTEXITCODE -ne 0) { Fail 'uv build --wheel failed' }
                } else {
                    $wheelArgs = @($PyPrefix) + @('-m', 'pip', 'wheel', '--no-deps', '--wheel-dir', $distDir, $RepoRoot)
                    Invoke-Native -FilePath $PyExe -Arguments $wheelArgs
                    if ($LASTEXITCODE -ne 0) { Fail 'pip wheel failed' }
                }
            } finally {
                Pop-Location
            }
            if ($expectedVersion) {
                $WheelPath = Find-Wheel -Dir $distDir -ExpectedVersion $expectedVersion
            } else {
                $WheelPath = Find-Wheel -Dir $distDir
            }
        }
        if (-not $WheelPath) {
            if ($expectedVersion) {
                $found = @(Get-ChildItem -LiteralPath $distDir -Filter 'pushnote-*.whl' -File -ErrorAction SilentlyContinue |
                    ForEach-Object { $_.Name }) -join ', '
                Fail "could not find or build pushnote-$expectedVersion-*.whl in ${distDir} (found: $found)"
            }
            Fail 'could not find or build a pushnote-*.whl'
        }
    } else {
        $repo = [Environment]::GetEnvironmentVariable('PUSHNOTE_REPO')
        if (-not $repo) { $repo = $Script:DefaultRepo }
        $url = "https://github.com/$repo/releases/latest/download/$($Script:DefaultAsset)"
        $tmp = New-TempDir
        $zipPath = Join-Path $tmp $Script:DefaultAsset
        Say "downloading $url"
        try {
            Get-UrlToFile -Url $url -OutFile $zipPath
        } catch {
            Fail "could not download the latest Pushnote release from $repo. Check your network, or run scripts\install.ps1 from a git checkout. ($($_.Exception.Message))"
        }
        $assets = Expand-ReleaseArchive -ZipPath $zipPath -Label $Script:DefaultAsset
        $OverlayExe = $assets.Overlay
        $TrayExe = $assets.Tray
        $WheelPath = $assets.Wheel
    }

    $wheelName = Split-Path -Leaf $WheelPath

    # -- install files ------------------------------------------------------
    $VenvDir = Join-Path $InstallDir '.venv'
    $VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
    $VenvPythonw = Join-Path $VenvDir 'Scripts\pythonw.exe'
    $VenvPushnote = Join-Path $VenvDir 'Scripts\pushnote.exe'
    $BinDir = Join-Path $InstallDir 'bin'
    $OverlayDest = Join-Path $BinDir 'pushnote-overlay.exe'
    $TrayDest = Join-Path $BinDir 'pushnote-tray.exe'
    $ShimDest = Join-Path $BinDir 'pushnote.cmd'

    Stop-InstallProcesses -Root $InstallDir

    Say "installing into $InstallDir"
    New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
    try {
        Copy-Item -LiteralPath $OverlayExe -Destination $OverlayDest -Force
        Copy-Item -LiteralPath $TrayExe -Destination $TrayDest -Force
    } catch {
        Fail ("could not replace the Pushnote binaries in {0}: {1}. Close any running Pushnote tray/overlay (or run this installer as administrator) and try again." -f $BinDir, $_.Exception.Message)
    }

    if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        if (Test-Path -LiteralPath $VenvDir) {
            Say "removing incomplete Python environment at $VenvDir"
            Remove-Item -LiteralPath $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
            if (Test-Path -LiteralPath $VenvDir) {
                Start-Sleep -Milliseconds 300
                Remove-Item -LiteralPath $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
        Say "creating Python environment in $VenvDir"
        if ($Uv) {
            Invoke-Native -FilePath $Uv -Arguments @('venv', '--clear', '--python', $Script:MinPython, $VenvDir)
            if ($LASTEXITCODE -ne 0) {
                Remove-Item -LiteralPath $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
                Fail "could not create venv at $VenvDir (is Python $($Script:MinPython) available to uv?)"
            }
        } else {
            $venvArgs = @($PyPrefix) + @('-m', 'venv', '--clear', $VenvDir)
            Invoke-Native -FilePath $PyExe -Arguments $venvArgs
            if ($LASTEXITCODE -ne 0) {
                Remove-Item -LiteralPath $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
                Fail "could not create venv at $VenvDir"
            }
        }
        if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
            Remove-Item -LiteralPath $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
            Fail "venv creation did not produce $VenvPython"
        }
    }

    if ($Uv) {
        Say "installing wheel $wheelName"
        Invoke-Native -FilePath $Uv -Arguments @('pip', 'install', '--python', $VenvPython, '--reinstall', $WheelPath)
        if ($LASTEXITCODE -ne 0) { Fail 'uv pip install failed' }
    } else {
        $prev = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $null = & $VenvPython -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('pushnote') else 1)" 2>$null
        $installedCode = $LASTEXITCODE
        $ErrorActionPreference = $prev
        if ($installedCode -eq 0) {
            Say "upgrading wheel $wheelName"
            Invoke-Native -FilePath $VenvPython -Arguments @('-m', 'pip', 'install', '--upgrade', '--force-reinstall', '--disable-pip-version-check', $WheelPath)
            if ($LASTEXITCODE -ne 0) { Fail 'pip install failed' }
        } else {
            Say "installing wheel $wheelName"
            Invoke-Native -FilePath $VenvPython -Arguments @('-m', 'pip', 'install', '--upgrade', '--disable-pip-version-check', $WheelPath)
            if ($LASTEXITCODE -ne 0) { Fail 'pip install failed' }
        }
    }
    if (-not (Test-Path -LiteralPath $VenvPushnote -PathType Leaf)) {
        Fail "pushnote entry point missing in $VenvDir\Scripts"
    }

    if ($Gpu) {
        $gpuPkgs = @('nvidia-cublas-cu12', 'nvidia-cudnn-cu12', 'nvidia-cuda-nvrtc-cu12')
        Say 'installing NVIDIA CUDA runtime wheels (nvidia-cublas-cu12, nvidia-cudnn-cu12, nvidia-cuda-nvrtc-cu12)'
        if ($Uv) {
            $gpuArgs = @('pip', 'install', '--python', $VenvPython) + $gpuPkgs
            Invoke-Native -FilePath $Uv -Arguments $gpuArgs
            if ($LASTEXITCODE -ne 0) { Fail 'uv pip install of NVIDIA CUDA wheels failed' }
        } else {
            $gpuArgs = @('-m', 'pip', 'install', '--upgrade', '--disable-pip-version-check') + $gpuPkgs
            Invoke-Native -FilePath $VenvPython -Arguments $gpuArgs
            if ($LASTEXITCODE -ne 0) { Fail 'pip install of NVIDIA CUDA wheels failed' }
        }
    }

    # Convenience shim: bin\pushnote.cmd -> .venv\Scripts\pushnote.exe
    $shim = "@echo off`r`n`"%~dp0..\.venv\Scripts\pushnote.exe`" %*`r`n"
    [IO.File]::WriteAllText($ShimDest, $shim, [Text.Encoding]::ASCII)

    if (Add-UserPath -Dir $BinDir) {
        Say "added $BinDir to your user PATH (new terminals only)"
    }
    # Make the shim/overlay visible to this process too (doctor, launch).
    $env:Path = $BinDir + ';' + $env:Path

    if (-not (Test-Path -LiteralPath $LocalDataDir)) {
        New-Item -ItemType Directory -Force -Path $LocalDataDir | Out-Null
    }

    $DaemonPython = $VenvPythonw
    if (-not (Test-Path -LiteralPath $DaemonPython -PathType Leaf)) {
        $DaemonPython = $VenvPython
    }

    if (-not $NoStartup) {
        Say 'creating Startup and Start Menu shortcuts'
        $startupDir = Get-StartupDir
        New-Shortcut -LinkPath (Join-Path $startupDir 'Pushnote Daemon.lnk') `
            -TargetPath $DaemonPython `
            -Arguments '-m pushnote daemon' `
            -WorkingDirectory $LocalDataDir `
            -Description 'Pushnote voice-notes daemon'
        New-Shortcut -LinkPath (Join-Path $startupDir 'Pushnote Tray.lnk') `
            -TargetPath $TrayDest `
            -WorkingDirectory $LocalDataDir `
            -Description 'Pushnote tray icon' `
            -IconLocation "$TrayDest,0"
        $menuDir = Join-Path (Get-ProgramsDir) 'Pushnote'
        New-Shortcut -LinkPath (Join-Path $menuDir 'Pushnote.lnk') `
            -TargetPath $TrayDest `
            -WorkingDirectory $LocalDataDir `
            -Description 'Pushnote tray and overlay' `
            -IconLocation "$TrayDest,0"
        New-Shortcut -LinkPath (Join-Path $menuDir 'Pushnote Settings.lnk') `
            -TargetPath $TrayDest `
            -Arguments '--settings' `
            -WorkingDirectory $LocalDataDir `
            -Description 'Pushnote settings' `
            -IconLocation "$TrayDest,0"
    } else {
        Say 'skipping Startup and Start Menu shortcuts (-NoStartup)'
    }

    # Best-effort doctor run; never fail install because of it.
    Say 'checking installation'
    try {
        Invoke-Native -FilePath $VenvPushnote -Arguments @('doctor')
    } catch {
        Write-Host ("warning: doctor failed: " + $_.Exception.Message)
    }

    if (-not $NoStart) {
        Say 'starting Pushnote daemon and tray'
        $daemonProc = $null
        try {
            $daemonProc = Start-Process -FilePath $DaemonPython -ArgumentList @('-m', 'pushnote', 'daemon') -WorkingDirectory $LocalDataDir -PassThru
        } catch {
            Fail ("could not start Pushnote daemon: " + $_.Exception.Message)
        }
        if (Test-Path -LiteralPath $TrayDest -PathType Leaf) {
            Start-Process -FilePath $TrayDest -WorkingDirectory $LocalDataDir
        }

        # Verify the daemon we just started actually came up and is the
        # installed version (a surviving old daemon may still hold the port).
        $ipcPort = Get-IpcPort
        $daemonVersion = Get-WheelVersion -Path $WheelPath
        $deadline = (Get-Date).AddSeconds(8)
        $ready = $false
        $lastState = "daemon IPC not reachable on tcp 127.0.0.1:$ipcPort"
        while ((Get-Date) -lt $deadline) {
            if ($null -ne $daemonProc) {
                try {
                    if ($daemonProc.HasExited) {
                        $lastState = 'daemon process exited during startup'
                        break
                    }
                } catch { }
            }
            $resp = Invoke-DaemonConfigGet -Port $ipcPort
            if ($null -ne $resp) {
                $okField = Get-JsonField -Object $resp -Name 'ok'
                $versionField = ''
                $meta = Get-JsonField -Object $resp -Name 'meta'
                if ($null -ne $meta) {
                    $v = Get-JsonField -Object $meta -Name 'version'
                    if ($null -ne $v) { $versionField = [string]$v }
                }
                if ($okField -eq $true) {
                    if (-not $daemonVersion) {
                        $ready = $true
                        break
                    } elseif ($versionField -eq $daemonVersion) {
                        $ready = $true
                        break
                    } else {
                        $shown = $versionField
                        if (-not $shown) { $shown = '(unknown)' }
                        $lastState = "daemon answered as version $shown, expected $daemonVersion"
                    }
                } else {
                    $lastState = 'daemon returned an error to config.get'
                }
            } else {
                $lastState = "daemon IPC not reachable on tcp 127.0.0.1:$ipcPort"
            }
            Start-Sleep -Milliseconds 250
        }
        if (-not $ready) {
            $logPath = Join-Path $StateDir 'pushnote.log'
            Fail ("Pushnote daemon did not come up: {0}. A stale daemon may still be holding tcp 127.0.0.1:{1}; check {2}" -f $lastState, $ipcPort, $logPath)
        }
    }

    Write-Host ''
    Write-Host 'Pushnote installed:'
    Write-Host "  cli:      $ShimDest"
    Write-Host "  overlay:  $OverlayDest"
    Write-Host "  tray:     $TrayDest"
    Write-Host "  venv:     $VenvDir"
    Write-Host "  config:   $ConfigDir\config.toml (left untouched)"
    Write-Host "  state:    $StateDir"
    Write-Host "  audio:    $KeepDir"
    Write-Host ''
    Write-Host 'Hotkey: in-app (default Meta+Alt+N; change it in Settings -> Hotkey).'
    Write-Host 'Settings: launch "Pushnote" from the Start Menu, or run: pushnote-tray --settings'
    Cleanup-Temp
    exit 0
} catch {
    Cleanup-Temp
    [Console]::Error.WriteLine("install.ps1: error: " + $_.Exception.Message)
    exit 1
}
