; Pushnote per-user Windows installer (Inno Setup 6, Unicode).
;
; Build from the repository root:
;   ISCC.exe /DAppVersion=0.2.4 /DRepoRoot=C:\path\to\pushnote packaging\windows\pushnote.iss
;
; The setup carries the same payload as the release zip
; (dist\pushnote-windows-x86_64.zip) and drives scripts\install.ps1 for the
; actual install/uninstall work, so the setup and the scripted installer
; produce the same layout: %LOCALAPPDATA%\Programs\pushnote, venv, bin,
; user PATH entry, Startup + Start Menu shortcuts, config/state untouched.

#ifndef AppVersion
  #define AppVersion "0.2.4"
#endif

#ifndef RepoRoot
  #define RepoRoot AddBackslash(SourcePath) + "..\.."
#endif

#define ScriptDir AddBackslash(SourcePath)

[Setup]
AppId={{db5c5f73-3e3a-480b-adf8-dc761767f242}
AppName=Pushnote
AppVersion={#AppVersion}
AppVerName=Pushnote {#AppVersion}
AppPublisher=Mike Case
AppPublisherURL=https://github.com/MikeCase/pushnote
AppSupportURL=https://github.com/MikeCase/pushnote
AppUpdatesURL=https://github.com/MikeCase/pushnote/releases
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\pushnote
DefaultGroupName=Pushnote
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#RepoRoot}\dist
OutputBaseFilename=Pushnote-Setup-{#AppVersion}
SetupIconFile={#ScriptDir}pushnote.ico
UninstallDisplayIcon={app}\bin\pushnote-tray.exe
LicenseFile={#RepoRoot}\LICENSE
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ChangesEnvironment=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "gpu"; Description: "Install optional NVIDIA GPU runtime (CUDA; large download, only needed for NVIDIA GPUs)"; GroupDescription: "Optional components:"; Flags: unchecked

[Files]
; Payload for the install step: extracted to {tmp}, removed afterwards.
Source: "{#RepoRoot}\dist\pushnote-windows-x86_64.zip"; DestDir: "{tmp}\pushnote-payload"; Flags: deleteafterinstall
Source: "{#RepoRoot}\scripts\install.ps1"; DestDir: "{tmp}\pushnote-payload"; Flags: deleteafterinstall
Source: "{#ScriptDir}run-install.ps1"; DestDir: "{tmp}\pushnote-payload"; Flags: deleteafterinstall
; Kept in the app dir so the uninstaller can reuse them.
Source: "{#RepoRoot}\scripts\install.ps1"; DestDir: "{app}\scripts"; Flags: ignoreversion
Source: "{#ScriptDir}run-install.ps1"; DestDir: "{app}\scripts"; Flags: ignoreversion
Source: "{#RepoRoot}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#RepoRoot}\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
function ReadLogTail(const FileName: string): string;
var
  S: AnsiString;
begin
  Result := '';
  if LoadStringFromFile(FileName, S) then
  begin
    if Length(S) > 1500 then
      S := Copy(S, Length(S) - 1499, 1500);
    Result := String(S);
  end;
end;

function QuoteArg(const S: string): string;
begin
  Result := '"' + S + '"';
end;

procedure RunInstallScript;
var
  Helper, ScriptPath, Archive, LogPath, Params: string;
  ResultCode: Integer;
begin
  Helper := ExpandConstant('{tmp}\pushnote-payload\run-install.ps1');
  ScriptPath := ExpandConstant('{tmp}\pushnote-payload\install.ps1');
  Archive := ExpandConstant('{tmp}\pushnote-payload\pushnote-windows-x86_64.zip');
  LogPath := ExpandConstant('{localappdata}\pushnote\install.log');

  Params := '-NoProfile -ExecutionPolicy Bypass -File ' + QuoteArg(Helper) +
            ' -ScriptPath ' + QuoteArg(ScriptPath) +
            ' -Archive ' + QuoteArg(Archive) +
            ' -InstallDir ' + QuoteArg(ExpandConstant('{app}')) +
            ' -LogPath ' + QuoteArg(LogPath);
  if WizardIsTaskSelected('gpu') then
    Params := Params + ' -Gpu';

  WizardForm.StatusLabel.Caption :=
    'Installing Pushnote (creating the Python environment; this can take a few minutes)...';
  Log('Running: powershell.exe ' + Params);
  if not Exec('powershell.exe', Params, ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    RaiseException('Could not start PowerShell to run the Pushnote installer.');

  Log(Format('install.ps1 exit code: %d (log: %s)', [ResultCode, LogPath]));
  if ResultCode <> 0 then
    RaiseException(Format(
      'Pushnote installation failed (exit code %d).' + #13#10 + #13#10 +
      'Last lines of the install log:' + #13#10 + '%s' + #13#10 + #13#10 +
      'Full log: %s', [ResultCode, ReadLogTail(LogPath), LogPath]));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    RunInstallScript;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Helper, ScriptPath, LogPath, Params: string;
  ResultCode: Integer;
begin
  if CurUninstallStep <> usUninstall then
    Exit;
  ScriptPath := ExpandConstant('{app}\scripts\install.ps1');
  Helper := ExpandConstant('{app}\scripts\run-install.ps1');
  LogPath := ExpandConstant('{localappdata}\pushnote\uninstall.log');
  if not FileExists(ScriptPath) then
  begin
    Log('uninstall: install.ps1 not found; skipping scripted cleanup');
    Exit;
  end;

  if FileExists(Helper) then
    Params := '-NoProfile -ExecutionPolicy Bypass -File ' + QuoteArg(Helper) +
              ' -ScriptPath ' + QuoteArg(ScriptPath) +
              ' -Uninstall -KeepAppDir' +
              ' -InstallDir ' + QuoteArg(ExpandConstant('{app}')) +
              ' -LogPath ' + QuoteArg(LogPath)
  else
    Params := '-NoProfile -ExecutionPolicy Bypass -File ' + QuoteArg(ScriptPath) +
              ' -Uninstall -KeepAppDir' +
              ' -InstallDir ' + QuoteArg(ExpandConstant('{app}'));

  Log('Running: powershell.exe ' + Params);
  if Exec('powershell.exe', Params, ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Log(Format('uninstall helper exit code: %d (log: %s)', [ResultCode, LogPath]))
  else
    Log('uninstall: could not start PowerShell; shortcuts and PATH entry may need manual cleanup');
end;
