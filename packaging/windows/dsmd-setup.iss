; dsmd-setup.exe: a thin wrapper around install.ps1, which fetches the latest release
; from PyPI. It holds no dsmd code, so it is rebuilt only when this file or
; install.ps1 changes, not per dsmd release. Built by .github/workflows/installer.yml,
; which first builds the SQLite ODBC driver into odbc\ (build-odbc.ps1).

; The installer's own version, separate from dsmd's (it installs whatever PyPI has).
; Bump it for every installer change; it names the .exe and the CI artifact.
#define InstallerVersion "0.0.2"

[Setup]
AppId={{6B0E2C1D-5F4A-4E8B-9C3D-2A7F1E9B4D60}
AppName=datasheets.md Desktop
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
InfoBeforeFile=info.rtf
PrivilegesRequired=lowest
; On by default since 6.7.0 and, by a bug fixed in 7, inherited by install.ps1: uv then
; cannot traverse the Python junction it just made ("untrusted mount point", os error 448)
RedirectionGuard=no
OutputDir=Output
OutputBaseFilename=dsmd-setup-{#InstallerVersion}
SetupIconFile=..\..\icon.ico
UninstallDisplayIcon={app}\icon.ico
UninstallDisplayName=datasheets.md Desktop
WizardStyle=modern

[Files]
Source: "install.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\icon.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "odbc\*"; DestDir: "{app}\odbc"; Flags: ignoreversion recursesubdirs

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"

; install.ps1 puts dsmd-gui.exe there after the files are copied; uninstall removes the shortcuts.
; datasheets.md Desktop sets this AppUserModelID on itself (datasheets_md/gui/app.py APP_ID): a shortcut
; carrying the same one is where Windows takes the taskbar icon from. Without it the
; taskbar shows dsmd-gui.exe's, and uv's launcher has none.
[Icons]
Name: "{userprograms}\datasheets.md Desktop"; Filename: "{%USERPROFILE}\.datasheets-md\bin\dsmd-gui.exe"; WorkingDir: "{%USERPROFILE}"; IconFilename: "{app}\icon.ico"; AppUserModelID: "md.datasheets.desktop"; Comment: "the datasheets.md Desktop app"
Name: "{userdesktop}\datasheets.md Desktop"; Filename: "{%USERPROFILE}\.datasheets-md\bin\dsmd-gui.exe"; WorkingDir: "{%USERPROFILE}"; IconFilename: "{app}\icon.ico"; AppUserModelID: "md.datasheets.desktop"; Tasks: desktopicon

[Run]
Filename: "{%USERPROFILE}\.datasheets-md\bin\dsmd-gui.exe"; Description: "Start datasheets.md Desktop"; Flags: postinstall nowait skipifsilent; Check: Installed

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\install.ps1"" -Uninstall -Yes"; Flags: runhidden; RunOnceId: "dsmd"

[Code]
// install.ps1 runs hidden, its output streamed into a box on the Installing page
// (ExecAndLogOutput, Inno Setup 6.3+): it downloads Python and dsmd (a minute or two),
// removes other dsmd installs it finds, and asks Windows for admin rights only when the
// SQLite ODBC driver is missing.
const
  EM_SCROLLCARET = $00B7;

var
  OutputMemo: TNewMemo;
  Succeeded: Boolean;

function Installed: Boolean;
begin
  Result := Succeeded;
end;

procedure InitializeWizard;
begin
  OutputMemo := TNewMemo.Create(WizardForm);
  OutputMemo.Parent := WizardForm.InstallingPage;
  OutputMemo.Left := WizardForm.ProgressGauge.Left;
  OutputMemo.Top := WizardForm.ProgressGauge.Top + WizardForm.ProgressGauge.Height + ScaleY(12);
  OutputMemo.Width := WizardForm.ProgressGauge.Width;
  OutputMemo.Height := WizardForm.InstallingPage.ClientHeight - OutputMemo.Top;
  OutputMemo.ReadOnly := True;
  OutputMemo.ScrollBars := ssVertical;
  OutputMemo.Font.Name := 'Consolas';
end;

procedure OnOutput(const S: String; const Error, FirstLine: Boolean);
begin
  OutputMemo.Lines.Add(S);
  SendMessage(OutputMemo.Handle, EM_SCROLLCARET, 0, 0);
  Log(S);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  Why: String;
begin
  if CurStep <> ssPostInstall then
    Exit;
  WizardForm.StatusLabel.Caption := 'Installing datasheets.md Desktop: downloading Python and the app, a minute or two...';
  WizardForm.ProgressGauge.Style := npbstMarquee;
  Succeeded := ExecAndLogOutput(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\install.ps1') + '" -Yes -NoShortcut',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode, @OnOutput) and (ResultCode = 0);
  WizardForm.ProgressGauge.Style := npbstNormal;
  OutputMemo.Lines.SaveToFile(ExpandConstant('{app}\install.log'));
  if not Succeeded then begin
    Why := '';
    if OutputMemo.Lines.Count > 0 then
      Why := OutputMemo.Lines[OutputMemo.Lines.Count - 1] + #13#10#13#10;
    SuppressibleMsgBox('Installing datasheets.md Desktop failed:' + #13#10#13#10 + Why + 'The full output is in ' +
      ExpandConstant('{app}\install.log') + '. Run the setup again to retry.', mbError, MB_OK, IDOK);
  end;
end;
