; dsmd-setup.exe: a thin wrapper around install.ps1, which fetches the latest release
; from PyPI. It holds no dsmd code, so it is rebuilt only when this file or
; install.ps1 changes, not per dsmd release. Built by .github/workflows/installer.yml.

#define InstallerVersion "1.0.0"

[Setup]
AppId={{6B0E2C1D-5F4A-4E8B-9C3D-2A7F1E9B4D60}
AppName=dBsync (datasheets.md)
AppVersion={#InstallerVersion}
AppPublisher=datasheets.md
AppPublisherURL=https://datasheets.md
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

[Types]
Name: "gui"; Description: "Desktop app and command line (recommended)"
Name: "cli"; Description: "Command line only"

[Components]
Name: "gui"; Description: "dBsync desktop app + the dsmd command line"; Types: gui; Flags: exclusive
Name: "cli"; Description: "dsmd command line only"; Types: cli; Flags: exclusive

[Files]
Source: "install.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\icon.ico"; DestDir: "{app}"; Flags: ignoreversion

[Run]
Filename: "{%USERPROFILE}\.datasheets-md\bin\dsmd-gui.exe"; Description: "Start dBsync"; Flags: postinstall nowait skipifsilent; Components: gui

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\install.ps1"" -Uninstall"; RunOnceId: "dsmd"

[Code]
// install.ps1 runs in a visible console: it downloads Python and dsmd (a minute or
// two) and may ask whether to remove other dsmd installs it found.
procedure CurStepChanged(CurStep: TSetupStep);
var
  Params: String;
  ResultCode: Integer;
begin
  if CurStep <> ssPostInstall then
    Exit;
  Params := '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\install.ps1') + '"';
  if WizardIsComponentSelected('cli') then
    Params := Params + ' -Cli';
  if WizardSilent then
    Params := Params + ' -Yes'
  else
    Params := Params + ' -Pause';
  if not Exec('powershell.exe', Params, '', SW_SHOW, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    SuppressibleMsgBox('Installing dsmd failed; the console window showed why. Run the setup again to retry.', mbError, MB_OK, IDOK);
end;
