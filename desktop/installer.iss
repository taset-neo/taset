[Setup]
AppId={{CE20B02C-3775-413C-AB09-A93B992EF13D}
AppName=Taset Neo
AppVersion=0.7.1
DefaultDirName={localappdata}\Programs\Taset Neo
DefaultGroupName=Taset Neo
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=Taset-Neo-Windows-x64
SetupIconFile=Mira.ico
UninstallDisplayIcon={app}\Taset Neo.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "..\..\dist\Taset Neo\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Taset Neo"; Filename: "{app}\Taset Neo.exe"

[Run]
Filename: "{app}\Taset Neo.exe"; Description: "Open Taset Neo"; Flags: postinstall skipifsilent nowait
