; MediaSlim Inno Setup script. Build with: iscc /DVersion=0.2.2 installer\MediaSlim.iss
; Not executed in the development environment used for this repository.

#ifndef Version
  #define Version "0.2.2"
#endif

#define MyAppName "MediaSlim"

[Setup]
AppId={{8D2A6A1D-5D0A-4D66-9F5E-6A3E1C28E3B7}
AppName={#MyAppName}
AppVersion={#Version}
AppPublisher=MediaSlim contributors
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=Output
OutputBaseFilename=MediaSlim-Setup-{#Version}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\MediaSlim.exe
; No automatic startup, no automatic updates in 0.2.2.

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked

[Files]
Source: "..\publish\app\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\MediaSlim.exe"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\MediaSlim.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\MediaSlim.exe"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent
