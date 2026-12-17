; dsmd-setup.exe: a thin wrapper around install.ps1, which fetches the latest release
; from PyPI. It holds no dsmd code, so it is rebuilt only when this file or
; install.ps1 changes, not per dsmd release. Built by .github/workflows/installer.yml,
; which first builds the SQLite ODBC driver into odbc\ (build-odbc.ps1).

#define InstallerVersion "1.1.0"

[Setup]
AppId={{6B0E2C1D-5F4A-4E8B-9C3D-2A7F1E9B4D60}
AppName=dBsync (datasheets.md)
AppVersion={#InstallerVersion}
AppPublisher=datasheets.md
AppPublisherURL=https://datasheets.md
; x64 and ARM64 Windows, in 64-bit mode so install.ps1 runs in the native PowerShell.
; No 32-bit Windows: the desktop app's Qt (PySide6) has no 32-bit build.
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DefaultDirName={%USERPROFILE}\.datasheets-md\installer
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
InfoBeforeFile=privacy.txt
PrivilegesRequired=lowest
OutputDir=Output
OutputBaseFilename=dsmd-setup
SetupIconFile=..\..\icon.ico
UninstallDisplayIcon={app}\icon.ico
UninstallDisplayName=dBsync (datasheets.md)
WizardStyle=modern

[Files]
Source: "install.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\icon.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "odbc\*"; DestDir: "{app}\odbc"; Flags: ignoreversion recursesubdirs

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"

; install.ps1 puts dsmd-gui.exe there after the files are copied; uninstall removes the shortcut
[Icons]
Name: "{userdesktop}\dBsync"; Filename: "{%USERPROFILE}\.datasheets-md\bin\dsmd-gui.exe"; WorkingDir: "{%USERPROFILE}"; IconFilename: "{app}\icon.ico"; Tasks: desktopicon

[Run]
Filename: "{%USERPROFILE}\.datasheets-md\bin\dsmd-gui.exe"; Description: "Start dBsync"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\install.ps1"" -Uninstall"; RunOnceId: "dsmd"

[Code]
// install.ps1 runs in a visible console: it downloads Python and dsmd (a minute or
// two), may ask whether to remove other dsmd installs it found, and asks Windows for
// admin rights only when the SQLite ODBC driver is missing.
procedure CurStepChanged(CurStep: TSetupStep);
var
  Params: String;
  ResultCode: Integer;
begin
  if CurStep <> ssPostInstall then
    Exit;
  Params := '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\install.ps1') + '"';
  if WizardSilent then
    Params := Params + ' -Yes'
  else
    Params := Params + ' -Pause';
  if not Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), Params, '', SW_SHOW, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    SuppressibleMsgBox('Installing dsmd failed; the console window showed why. Run the setup again to retry.', mbError, MB_OK, IDOK);
end;
