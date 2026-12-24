<#
.SYNOPSIS
Installs the datasheets.md Desktop app, and the dsmd command line for the
current user. No Python needed; admin rights only for the SQLite ODBC driver.

.DESCRIPTION
Everything lands in ~/.datasheets-md: a private uv (uv\uv.exe) fetches its own Python
and the latest datasheets-md from PyPI into uv\, and the commands go into bin\, which
is put on the user PATH. Running it again upgrades to the latest release.

KiCad reads the library database (datasheets.kicad_dbl) through the SQLite ODBC driver.
dsmd-setup.exe bundles it (odbc\ next to this script) and installs it machine-wide when
it is missing, which Windows asks permission for; under `irm | iex` it is only checked.

Other dsmd installs (pip, pipx, uv tool) are listed first and removed when you agree,
so only one `dsmd` is left on the PATH.

  irm https://raw.githubusercontent.com/Datasheets-md/datasheets.md-Desktop-and-CLI/main/packaging/windows/install.ps1 | iex

With options: & ([scriptblock]::Create((irm <url>))) -Yes
#>
[CmdletBinding()]
param(
    [switch]$Yes,           # remove other dsmd installs without asking
    [switch]$KeepOthers,    # leave other dsmd installs alone
    [switch]$Uninstall,
    [switch]$NoShortcut,    # the setup makes the Start menu shortcut, with the app's AppUserModelID
    [switch]$OdbcDriver     # internal: the elevated half that installs the bundled ODBC driver
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'    # Invoke-WebRequest crawls with the progress bar on
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Python = '3.12'
$DsmdDir = Join-Path $HOME '.datasheets-md'
$UvHome = Join-Path $DsmdDir 'uv'
$BinDir = Join-Path $DsmdDir 'bin'
$Uv = Join-Path $UvHome 'uv.exe'
$Packages = @('datasheets-md-gui', 'datasheets-md')
$Package = 'datasheets-md-gui'      # the desktop app; it brings the command line too
$Shortcut = Join-Path ([Environment]::GetFolderPath('Programs')) 'datasheets.md Desktop.lnk'
$Icon = Join-Path $DsmdDir 'dbsync.ico'
$IconUrl = 'https://raw.githubusercontent.com/Datasheets-md/datasheets.md-Desktop-and-CLI/main/icon.ico'
$OdbcName = 'SQLite3 ODBC Driver'      # the driver datasheets.kicad_dbl names (datasheets_md/library.py)
$OdbcDir = if ($PSScriptRoot) { Join-Path $PSScriptRoot 'odbc' }
# The computer's architecture, also from a 32-bit PowerShell
$NativeArch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }

# Our uv only, with its folders: a uv the user has themselves keeps its own tools.
# dsmd update sets the same variables (datasheets_md/update.py).
$UvEnv = @{
    UV_TOOL_DIR           = Join-Path $UvHome 'tools'
    UV_TOOL_BIN_DIR       = $BinDir
    UV_PYTHON_INSTALL_DIR = Join-Path $UvHome 'python'
    UV_CACHE_DIR          = Join-Path $UvHome 'cache'
    UV_PYTHON_PREFERENCE  = 'only-managed'   # never the Microsoft Store python.exe or a system Python
}

# Native commands report through their exit code: Windows PowerShell 5.1 turns their
# stderr into errors, which 'Stop' would make fatal. Their output goes out as plain lines,
# which is what the setup shows in its window.
function Invoke-Uv {
    $ErrorActionPreference = 'Continue'
    foreach ($k in $UvEnv.Keys) { Set-Item "env:$k" $UvEnv[$k] }
    try {
        & $Uv @args 2>&1 | ForEach-Object { Write-Host $_ }
        if ($LASTEXITCODE) { throw "uv $($args -join ' ') failed (exit $LASTEXITCODE)" }
    } finally {
        foreach ($k in $UvEnv.Keys) { Remove-Item "env:$k" -ErrorAction SilentlyContinue }
    }
}

function Confirm-Step($question) {
    if ($Yes) { return $true }
    (Read-Host "$question [Y/n]") -notmatch '^\s*n'
}

# "name 1.2.3" / "name v1.2.3" lines from `pipx list --short` and `uv tool list`
function Get-ToolList($exe, [string[]]$listArgs) {
    $ErrorActionPreference = 'Continue'
    $lines = & $exe @listArgs 2>$null
    foreach ($line in $lines) {
        if ($line -match '^(datasheets-md(?:-gui)?) v?(\S+)') { [pscustomobject]@{ Name = $Matches[1]; Version = $Matches[2] } }
    }
}

function Get-OurTools {
    if (-not (Test-Path $Uv)) { return }
    foreach ($k in $UvEnv.Keys) { Set-Item "env:$k" $UvEnv[$k] }
    try { Get-ToolList $Uv @('tool', 'list') }
    finally { foreach ($k in $UvEnv.Keys) { Remove-Item "env:$k" -ErrorAction SilentlyContinue } }
}

# The Python whose pip installed the dsmd.exe in $dir: a venv's Scripts, a Python's
# Scripts, or a user install's %APPDATA%\Python\PythonXY\Scripts.
function Find-PipPython($dir) {
    foreach ($candidate in @((Join-Path $dir 'python.exe'), (Join-Path (Split-Path $dir) 'python.exe'))) {
        if ((Test-Path $candidate) -and $candidate -notmatch '\\WindowsApps\\') { return @($candidate) }
    }
    if ($dir -match '\\Python\\Python(\d)(\d+)(?:-\d+)?\\Scripts\\?$' -and (Get-Command py -ErrorAction SilentlyContinue)) {
        return @('py', "-$($Matches[1]).$($Matches[2])")
    }
}

function Find-OtherInstalls {
    $ErrorActionPreference = 'Continue'
    $found = @()
    $toolBins = @()
    foreach ($tool in 'pipx', 'uv') {
        $exe = Get-Command $tool -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $exe -or $exe.Source -eq $Uv) { continue }
        $listArgs = if ($tool -eq 'pipx') { @('list', '--short') } else { @('tool', 'list') }
        foreach ($t in Get-ToolList $exe.Source $listArgs) {
            $removeArgs = if ($tool -eq 'pipx') { @('uninstall', $t.Name) } else { @('tool', 'uninstall', $t.Name) }
            $found += [pscustomobject]@{ What = "$($t.Name) $($t.Version)"; How = $tool; Exe = $exe.Source; Args = $removeArgs }
            $toolBins += Join-Path $HOME '.local\bin'     # where both put their commands by default
        }
    }
    foreach ($cmd in Get-Command dsmd -All -CommandType Application -ErrorAction SilentlyContinue) {
        $dir = Split-Path $cmd.Source
        if ($dir -eq $BinDir -or $toolBins -contains $dir) { continue }
        $version = try { (& $cmd.Source --version 2>$null) -join ' ' } catch { '' }
        $py = @(Find-PipPython $dir)     # PowerShell unrolls a one-element array on return
        if ($py.Count) {
            $found += [pscustomobject]@{ What = "$version ($($cmd.Source))"; How = 'pip'; Exe = $py[0];
                Args = @($py | Select-Object -Skip 1) + @('-m', 'pip', 'uninstall', '-y') + $Packages }
        } else {
            $found += [pscustomobject]@{ What = "$version ($($cmd.Source))"; How = 'unknown'; Exe = $null; Args = $null }
        }
    }
    $found
}

function Remove-OtherInstalls {
    $others = @(Find-OtherInstalls)
    if (-not $others) { return }
    Write-Host 'Other dsmd installs on this computer:'
    $others | ForEach-Object { Write-Host "  - $($_.What)  [$($_.How)]" }
    Write-Host 'Left in place, one of them can come first on the PATH and run instead of the new dsmd.'
    if ($KeepOthers -or -not (Confirm-Step 'Remove them?')) { return }
    $ErrorActionPreference = 'Continue'
    foreach ($o in $others) {
        if (-not $o.Exe) { Write-Warning "Remove this one by hand: $($o.What)"; continue }
        Write-Host "Removing $($o.What)"
        & $o.Exe @($o.Args) 2>&1 | ForEach-Object { Write-Host $_ }
        if ($LASTEXITCODE) { Write-Warning "Could not remove $($o.What) (exit $LASTEXITCODE)" }
    }
}

function Wait-AppClosed {
    while ($running = Get-Process dsmd, dsmd-gui -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$DsmdDir\*" }) {
        if ($Yes) { throw 'datasheets.md Desktop / dsmd is running; close it and run the installer again' }
        Read-Host 'datasheets.md Desktop / dsmd is running. Close it, then press Enter' | Out-Null
    }
}

function Install-Uv {
    if (Test-Path $Uv) { return }
    $arch = if ($NativeArch -eq 'ARM64') { 'aarch64' } else { 'x86_64' }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) "dsmd-uv-$PID"
    New-Item -ItemType Directory -Force $tmp, $UvHome | Out-Null
    try {
        Write-Host 'Downloading uv'
        Invoke-WebRequest "https://github.com/astral-sh/uv/releases/latest/download/uv-$arch-pc-windows-msvc.zip" -OutFile "$tmp\uv.zip" -UseBasicParsing
        Expand-Archive "$tmp\uv.zip" $tmp -Force
        Copy-Item "$tmp\uv.exe" $Uv
    } finally {
        Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Set-UserPath([switch]$Remove) {
    $parts = @(([Environment]::GetEnvironmentVariable('Path', 'User') -split ';') | Where-Object { $_ -and $_ -ne $BinDir })
    if (-not $Remove) { $parts = @($BinDir) + $parts }
    [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')
    $env:Path = (@(($env:Path -split ';') | Where-Object { $_ -and $_ -ne $BinDir }) + $(if ($Remove) { @() } else { @($BinDir) })) -join ';'
}

function Set-Shortcut {
    if ($NoShortcut) { return }
    if (-not (Test-Path $Icon)) {
        $local = if ($PSScriptRoot) { Join-Path $PSScriptRoot 'icon.ico' }
        try { if ($local -and (Test-Path $local)) { Copy-Item $local $Icon } else { Invoke-WebRequest $IconUrl -OutFile $Icon -UseBasicParsing } }
        catch { Remove-Item $Icon -ErrorAction SilentlyContinue }
    }
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
    $link.TargetPath = Join-Path $BinDir 'dsmd-gui.exe'
    $link.WorkingDirectory = $HOME
    $link.Description = 'the datasheets.md Desktop app'
    if (Test-Path $Icon) { $link.IconLocation = $Icon }
    $link.Save()
}

# Windows reads the machine PATH before the user PATH, so a dsmd.exe in a system-wide
# Python's Scripts folder still wins over ours.
function Test-Shadowed {
    $dirs = ([Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')) -split ';'
    foreach ($d in $dirs | Where-Object { $_ }) {
        $d = [Environment]::ExpandEnvironmentVariables($d)
        if ($d -eq $BinDir) { return }
        if (Test-Path (Join-Path $d 'dsmd.exe')) { Write-Warning "$d\dsmd.exe comes first on the PATH; typing dsmd runs that one, not $BinDir\dsmd.exe" }
    }
}

# One driver per registry view: 64-bit programs (KiCad) read the 64-bit one, 32-bit
# programs the 32-bit one. On ARM64 the 64-bit view holds the ARM64 driver, which x64
# programs running emulated there cannot load.
function Get-OdbcTargets {
    $native = if ($NativeArch -eq 'ARM64') { 'arm64' } else { 'x64' }
    [pscustomobject]@{ Arch = $native; View = 'Registry64'; Dir = $env:ProgramW6432 }
    [pscustomobject]@{ Arch = 'x86'; View = 'Registry32'; Dir = ${env:ProgramFiles(x86)} }
}

function Test-OdbcDriver($view) {
    $key = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', $view).OpenSubKey("SOFTWARE\ODBC\ODBCINST.INI\$OdbcName")
    $dll = if ($key) { $key.GetValue('Driver') }
    [bool]($dll -and (Test-Path $dll))
}

# Elevated: copies the bundled DLLs to Program Files and registers them where missing.
# An existing SQLite3 ODBC Driver (e.g. from ch-werner.de) is left as it is.
function Install-OdbcDriver {
    foreach ($t in Get-OdbcTargets) {
        if (Test-OdbcDriver $t.View) { continue }
        $dir = Join-Path $t.Dir 'datasheets.md\SQLite ODBC'
        New-Item -ItemType Directory -Force $dir | Out-Null
        Copy-Item (Join-Path $OdbcDir "$($t.Arch)\sqlite3odbc.dll"), (Join-Path $OdbcDir 'LICENSE-sqliteodbc.txt') $dir -Force
        $dll = Join-Path $dir 'sqlite3odbc.dll'
        $hklm = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', $t.View)
        $driver = $hklm.CreateSubKey("SOFTWARE\ODBC\ODBCINST.INI\$OdbcName")     # opens it if it exists
        $driver.SetValue('Driver', $dll)
        $driver.SetValue('Setup', $dll)
        $driver.SetValue('UsageCount', 1, 'DWord')
        $hklm.CreateSubKey('SOFTWARE\ODBC\ODBCINST.INI\ODBC Drivers').SetValue($OdbcName, 'Installed')
        Write-Host "Installed the $($t.Arch) SQLite ODBC driver into $dir"
    }
}

function Confirm-OdbcDriver {
    if (-not @(Get-OdbcTargets | Where-Object { -not (Test-OdbcDriver $_.View) }).Count) { return }
    $without = 'dsmd works without it, but KiCad cannot open datasheets.kicad_dbl'
    if (-not $OdbcDir -or -not (Test-Path $OdbcDir)) {
        Write-Warning "The SQLite ODBC driver is not installed; $without. dsmd-setup.exe installs it."
        return
    }
    Write-Host 'Installing the SQLite ODBC driver for KiCad (Windows asks for permission)'
    $ps = Join-Path $env:SystemRoot 'Sysnative\WindowsPowerShell\v1.0\powershell.exe'     # the 64-bit one from a 32-bit process
    if (-not (Test-Path $ps)) { $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe' }
    try {
        $p = Start-Process $ps -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -OdbcDriver"
        if ($p.ExitCode) { throw "exit $($p.ExitCode)" }
    } catch {
        Write-Warning "The SQLite ODBC driver was not installed ($_); $without. Run the setup again to retry."
    }
}

function Install-Dsmd {
    Wait-AppClosed
    Remove-OtherInstalls
    Install-Uv
    # One of the two at a time: both provide dsmd.exe
    foreach ($t in Get-OurTools | Where-Object { $_.Name -ne $Package }) {
        Write-Host "Replacing $($t.Name) $($t.Version)"
        Invoke-Uv tool uninstall $t.Name
    }
    Set-UserPath     # first, or uv warns that bin is not on the PATH
    Write-Host "Installing $Package (latest) with Python $Python"
    Invoke-Uv tool install --upgrade --force --compile-bytecode --python $Python $Package     # compiled now, not on the first start
    Set-Shortcut
    Confirm-OdbcDriver
    $version = & (Join-Path $BinDir 'dsmd.exe') --version
    if ($LASTEXITCODE) { throw "dsmd did not start after the install (exit $LASTEXITCODE)" }
    Test-Shadowed
    Write-Host ''
    Write-Host "Installed $version into $BinDir."
    Write-Host 'Start datasheets.md Desktop from the Start menu.'
    Write-Host 'Open a new terminal to use dsmd; dsmd update (or this installer) upgrades it.'
}

function Uninstall-Dsmd {
    Wait-AppClosed
    foreach ($t in Get-OurTools) { Invoke-Uv tool uninstall $t.Name }
    Remove-Item $Shortcut, $Icon -ErrorAction SilentlyContinue
    Set-UserPath -Remove
    Remove-Item $UvHome, $BinDir -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "dsmd removed. Your sign-ins and settings stay in $DsmdDir; delete that folder to remove them too."
    Write-Host 'The SQLite ODBC driver stays installed; other programs may use it.'
}

try {
    if ($OdbcDriver) { Install-OdbcDriver } elseif ($Uninstall) { Uninstall-Dsmd } else { Install-Dsmd }
} catch {
    Write-Host "Installation failed: $_" -ForegroundColor Red
    if ($PSCommandPath) { exit 1 }     # not under `irm | iex`: exit would close the user's window
}
