; Inno Setup script for Handsoff.
; Build (after PyInstaller, from this folder): ISCC.exe installer.iss  ->  output\Handsoff-Setup-<version>.exe

#define AppName "Handsoff"
#define AppVersion "1.2.4"
#define AppExe "Handsoff.exe"

[Setup]
AppId={{4F2B9D7A-1C3E-4A8B-B6D2-9E5F7A1C3B20}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Handsoff
AppComments=Talk to your AI without touching the keyboard. Works offline.
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=output
OutputBaseFilename=Handsoff-Setup-{#AppVersion}
SetupIconFile=..\talk_to_claude.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Ask to close the app if it's running while installing or uninstalling.
AppMutex=Handsoff.SingleInstance
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "startup"; Description: "Start Handsoff when I sign in to Windows"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "dist\{#AppName}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: startup

[Run]
Filename: "{app}\{#AppExe}"; Description: "Open {#AppName} now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Settings and the log live in %LOCALAPPDATA%\Handsoff.
Type: filesandordirs; Name: "{localappdata}\Handsoff"
