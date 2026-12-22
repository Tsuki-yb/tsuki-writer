[Setup]
AppId={{48A9B387-384C-4D5D-9D60-BB7ED3184885}
AppName=Tsuki Writer
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
VersionInfoProductName=Tsuki Writer
DefaultDirName={localappdata}\Programs\Tsuki Writer
DefaultGroupName=Tsuki Writer
PrivilegesRequired=lowest
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
SetupIconFile={#AppIcon}
UninstallDisplayIcon={app}\TsukiWriter.exe
CloseApplications=yes
CloseApplicationsFilter=TsukiWriter.exe,TsukiWriter-MCP.exe
RestartApplications=no
CreateUninstallRegKey=not IsSmokeTest
DisableProgramGroupPage=yes
ChangesAssociations=not IsSmokeTest

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#AppDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Tsuki Writer"; Filename: "{app}\TsukiWriter.exe"; Check: not IsSmokeTest
Name: "{userdesktop}\Tsuki Writer"; Filename: "{app}\TsukiWriter.exe"; Tasks: desktopicon; Check: not IsSmokeTest

[Registry]
Root: HKCU; Subkey: "Software\Classes\.paperplot"; ValueType: string; ValueName: ""; ValueData: "TsukiWriter.Paperplot"; Flags: uninsdeletevalue; Check: not IsSmokeTest
Root: HKCU; Subkey: "Software\Classes\.paperplot\OpenWithProgids"; ValueType: string; ValueName: "TsukiWriter.Paperplot"; ValueData: ""; Flags: uninsdeletevalue; Check: not IsSmokeTest
Root: HKCU; Subkey: "Software\Classes\TsukiWriter.Paperplot"; ValueType: string; ValueName: ""; ValueData: "月书项目 (Tsuki Writer)"; Flags: uninsdeletekey; Check: not IsSmokeTest
Root: HKCU; Subkey: "Software\Classes\TsukiWriter.Paperplot\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\TsukiWriter.exe"",0"; Check: not IsSmokeTest
Root: HKCU; Subkey: "Software\Classes\TsukiWriter.Paperplot\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\TsukiWriter.exe"" ""%1"""; Check: not IsSmokeTest

[Run]
Filename: "{app}\TsukiWriter.exe"; Description: "{cm:LaunchProgram,Tsuki Writer}"; Flags: nowait postinstall skipifsilent

[Code]
function IsSmokeTest: Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/TW_SMOKE') = 0 then begin
      Result := True;
      Exit;
    end;
end;
