; Inno Setup script for Terminal Auto-Enter
; Build with:  ISCC.exe installer\TerminalAutoEnter.iss   (run from repo root)
; Requires dist\TerminalAutoEnter.exe to exist first (see build.ps1).

#define MyAppName "Terminal Auto-Enter"
#define MyAppVersion "1.7.1"
; Publisher is the company, copyright is the author. Windows shows the publisher
; in Settings > Apps and on the SmartScreen prompt, so it carries the branding.
#define MyAppPublisher "iSoutien"
#define MyAppCopyright "Copyright (c) 2026 Moad Dahbi"
#define MyAppURL "https://github.com/dahbimoad/TerminalAutoEnter"
#define MyPublisherURL "https://isoutien.com"
#define MyAppExeName "TerminalAutoEnter.exe"

[Setup]
; Stable unique ID so upgrades/uninstalls are tracked correctly.
AppId={{B8E7B2A1-6C4D-4E9A-9F3B-2D1A7C5E8F04}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyPublisherURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
AppCopyright={#MyAppCopyright}
; Properties > Details on Setup.exe itself, so the installer is not anonymous
; either. The app exe gets the same fields from PyInstaller (see build.ps1).
VersionInfoVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoCopyright={#MyAppCopyright}
VersionInfoProductName={#MyAppName}
VersionInfoDescription={#MyAppName} Setup
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Per-user install: no admin/UAC prompt needed.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=Output
OutputBaseFilename=TerminalAutoEnter-Setup-{#MyAppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
; A running copy locks the exe and holds the global hotkey, so close it first,
; otherwise the freshly installed copy starts up with no hotkey. This alone is
; not enough, though: see StopRunningApp in [Code].
CloseApplications=yes
RestartApplications=no
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
LicenseFile=..\LICENSE

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; PyInstaller builds a folder, not a single exe: the app exe sits beside an
; _internal folder holding Python and its DLLs. Shipping them as real installed
; files is the whole point, so recurse. (A onefile build unpacked the same DLLs
; into %TEMP% on every launch, and an update that ran the brand new exe one
; second after writing it could die with "Failed to load Python DLL".)
Source: "..\dist\TerminalAutoEnter\*"; DestDir: "{app}"; \
    Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[UninstallDelete]
; Anything the app folder picked up that setup did not install itself, so an
; uninstall leaves no empty folder behind.
Type: filesandordirs; Name: "{app}\_internal"
Type: dirifempty; Name: "{app}"

[Registry]
; The app writes both of these itself, so setup never creates them
; (dontcreatekey). They are listed only so an uninstall does not leave a startup
; entry pointing at a deleted exe, or the app's own settings, behind. An upgrade
; is not an uninstall, so "Start with Windows" survives one.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; \
    ValueType: none; ValueName: "TerminalAutoEnter"; \
    Flags: dontcreatekey uninsdeletevalue
Root: HKCU; Subkey: "Software\TerminalAutoEnter"; ValueType: none; \
    Flags: dontcreatekey uninsdeletekey

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
; In-app updates run this setup silently with /RELAUNCH=1 (plus /BACKGROUND=1 if
; the app was in the tray), so the new build comes straight back up on its own.
; A silent run skips the entry above, which is why this second one exists.
Filename: "{app}\{#MyAppExeName}"; Parameters: "{code:RelaunchParameters}"; Flags: nowait runasoriginaluser; Check: ShouldRelaunch

[Code]
// Restart Manager cannot close this app, so setup used to fail on an install
// over a running copy with "DeleteFile failed; code 5. Access is denied", and
// an uninstall left the exe behind. RM closes applications through their
// windows, and in the notification area the app has none to close. Closing it
// outright is the only thing that works, and it is safe, because every setting
// the app owns is written to the registry the moment it changes. It matters
// more now than it used to: a running copy holds not just the exe open but
// every DLL in {app}\_internal as well.
procedure StopRunningApp;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyAppExeName}', '',
       SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // Give Windows a moment to release the file handles.
  Sleep(1200);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningApp;
  Result := '';
end;

function InitializeUninstall(): Boolean;
begin
  StopRunningApp;
  Result := True;
end;

function ShouldRelaunch(): Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

function RelaunchParameters(Value: string): string;
begin
  if ExpandConstant('{param:BACKGROUND|0}') = '1' then
    Result := '--background'
  else
    Result := '';
end;
