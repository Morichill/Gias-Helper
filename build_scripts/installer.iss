#ifndef Payload
  #error Payload must point to the PyInstaller distribution
#endif
#ifndef Output
  #error Output must point to the installer directory
#endif
#ifndef AppBuildVersion
  #define AppBuildVersion "1.3.0-dev"
#endif

[Setup]
AppId={{A04EDE97-DA4D-4664-AD80-EBA1FFDB95DB}
AppName=RB Tender Monitor
AppVersion={#AppBuildVersion}
DefaultDirName={localappdata}\Programs\RB Tender Monitor
DefaultGroupName=RB Tender Monitor
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#Output}
OutputBaseFilename=Setup
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\RBTenderMonitor.exe
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Ярлыки"

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\RB Tender Monitor"; Filename: "{app}\RBTenderMonitor.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\RB Tender Monitor"; Filename: "{app}\RBTenderMonitor.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\RBTenderMonitor.exe"; Description: "Запустить RB Tender Monitor"; Flags: nowait postinstall skipifsilent
