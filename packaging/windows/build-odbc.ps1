<#
.SYNOPSIS
Builds the SQLite3 ODBC driver (Christian Werner's sqliteodbc, http://www.ch-werner.de/sqliteodbc/)
into odbc\<Arch>\sqlite3odbc.dll, SQLite linked in and the C runtime static, so the one
DLL is all a computer needs. There is no published ARM64 build, so we build all three.

Runs in a Visual Studio developer shell for the target (cl, rc and link on the PATH);
installer.yml sets one up per architecture.
#>
param([Parameter(Mandatory)][ValidateSet('x64', 'x86', 'arm64')][string]$Arch)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$OdbcVersion = '0.99991'
$OdbcSha256 = '4d94adb8d3cde1fa94a28aeb0dfcc7be73145bcdfcdf3d5e225434db31dc8a5c'
$SqliteZip = '2026/sqlite-amalgamation-3550000.zip'
$SqliteSha256 = 'c3408626159420e3096ff78825648787eb92e3e1250ecbae1ea096cfeb1fd782'

$work = Join-Path $env:RUNNER_TEMP "odbc-$Arch"
$out = Join-Path $PSScriptRoot "odbc\$Arch"
New-Item -ItemType Directory -Force $work, $out | Out-Null
Set-Location $work

function Get-Checked($url, $file, $sha256) {
    Invoke-WebRequest $url -OutFile $file -UseBasicParsing
    if ((Get-FileHash $file -Algorithm SHA256).Hash -ne $sha256) { throw "$file does not match its SHA-256" }
}
Get-Checked "http://www.ch-werner.de/sqliteodbc/sqliteodbc-$OdbcVersion.tar.gz" odbc.tar.gz $OdbcSha256
Get-Checked "https://www.sqlite.org/$SqliteZip" sqlite.zip $SqliteSha256
tar -xzf odbc.tar.gz
Expand-Archive sqlite.zip . -Force
$src = Join-Path $work "sqliteodbc-$OdbcVersion"
$amalgamation = (Get-ChildItem -Directory sqlite-amalgamation-*)[0].FullName
Copy-Item "$amalgamation\sqlite3.c", "$amalgamation\sqlite3.h" $src
Set-Location $src

# What the Makefile's fixup step writes; the .rc appends ,0,0 and a part is 16 bits, so 0,9999
(Get-Content resource.h.in) -replace '--VERS_C--', '0,9999' -replace '--VERS--', $OdbcVersion | Set-Content resource3.h

# The flags of upstream's Makefile.mingw64-cross for a driver with SQLite built in
$flags = @('/nologo', '/O2', '/MT', '/W1', '/DNDEBUG=1', '/DWIN32=1',
    '/DHAVE_SQLITE3COLUMNTABLENAME=1', '/DHAVE_SQLITE3COLUMNDATABASENAME=1', '/DHAVE_SQLITE3COLUMNORIGINNAME=1',
    '/DHAVE_SQLITE3LOADEXTENSION=1', '/DHAVE_SQLITE3PREPAREV2=1', '/DHAVE_SQLITE3VFS=1', '/DHAVE_SQLITE3PROFILE=1',
    '/DHAVE_SQLITE3CLOSEV2=1', '/DHAVE_SQLITE3STRNICMP=1', '/DHAVE_SQLITE3TABLECOLUMNMETADATA=1',
    '/DHAVE_LONG_LONG=1', '/DHAVE_SQLROWOFFSET=1', '/DHAVE_SQLLEN=1', '/DHAVE_SQLULEN=1', '/DHAVE_SQLROWCOUNT=1',
    '/DHAVE_SQLSETPOSIROW=1', '/DPTRDIFF_T=ptrdiff_t', '/DWITHOUT_SHELL=1',
    '/DSQLITE_ENABLE_COLUMN_METADATA=1', '/DSQLITE_THREADSAFE=1', '/DSQLITE_SOUNDEX=1')
function Invoke-Tool($exe) {
    & $exe @args
    if ($LASTEXITCODE) { throw "$exe failed (exit $LASTEXITCODE)" }
}
Invoke-Tool cl @flags /c sqlite3.c sqlite3odbc.c
Invoke-Tool rc /nologo /I. /fo sqlite3odbc.res sqlite3odbc.rc
Invoke-Tool link /nologo /DLL /RELEASE /OUT:sqlite3odbc.dll /DEF:sqlite3odbc.def sqlite3odbc.obj sqlite3.obj sqlite3odbc.res `
    odbccp32.lib odbc32.lib legacy_stdio_definitions.lib user32.lib gdi32.lib comdlg32.lib advapi32.lib shell32.lib kernel32.lib

Copy-Item sqlite3odbc.dll $out
# The licence asks for its notice in every distribution
Copy-Item license.terms (Join-Path $PSScriptRoot 'odbc\LICENSE-sqliteodbc.txt')
Write-Host "Built $out\sqlite3odbc.dll"
