; Inno Setup script for QB AI Insights (needs Inno Setup 6: https://jrsoftware.org/isdl.php).
; build_installer.bat compiles this after PyInstaller has built dist\QB AI Insights.
;
; Installs per user by default (no administrator prompt). Settings, the synced
; data and logs live in %LOCALAPPDATA%\QB AI Insights and are kept on uninstall.

#define AppName "QB AI Insights"
#define AppVersion "0.9.0"
#define AppExe "QB AI Insights.exe"

[Setup]
AppId={{6C1E2A57-3B7B-4F7E-9C55-7A0E4B1D2F60}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=QB AI Insights prototype
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=QB-AI-Insights-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
UninstallDisplayIcon={app}\{#AppExe}

[Tasks]
Name: "autostart"; Description: "Start automatically when I sign in to Windows (recommended, so scheduled syncs work)"; GroupDescription: "Background service:"
Name: "startqbwc"; Description: "Also start the QuickBooks Web Connector when I sign in (needed for automatic sync)"; GroupDescription: "Background service:"; Check: WebConnectorFound
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Files]
Source: "..\dist\QB AI Insights\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "Open QB AI Insights in your browser"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; Auto-start at sign-in, without opening the browser.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#AppName}"; ValueData: """{app}\{#AppExe}"" --no-browser"; Flags: uninsdeletevalue; Tasks: autostart

; Start the QuickBooks Web Connector at sign-in, if it is installed in its usual place.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "QuickBooks Web Connector (for {#AppName})"; ValueData: """{code:WebConnectorPath}"""; Flags: uninsdeletevalue; Tasks: startqbwc

[Run]
Filename: "{app}\{#AppExe}"; Description: "Open {#AppName} now"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM ""{#AppExe}"""; Flags: runhidden; RunOnceId: "StopApp"

[Code]
function WebConnectorPath(Param: String): String;
begin
  Result := ExpandConstant('{commoncf32}\Intuit\QuickBooks\QBWebConnector\QBWebConnector.exe');
end;

function WebConnectorFound: Boolean;
begin
  Result := FileExists(WebConnectorPath(''));
end;
