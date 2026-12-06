; MoonCancer 安装版脚本（Inno Setup 6）
; 编译示例：
;   ISCC.exe /DMyAppVersion=3.0.0 /DMyBuildDir=..\build /DMyOutputDir=..\build\installer installer\MoonCancer.iss

#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif
#ifndef MyBuildDir
  #define MyBuildDir "..\build"
#endif
#ifndef MyOutputDir
  #define MyOutputDir "..\build\installer"
#endif

#define MyAppName "MoonCancer"
#define MyAppPublisher "SwakinX"
#define MyAppExeName "MoonCancer.exe"

[Setup]
AppId=MoonCancerBySwakinX
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
; 默认当前用户目录，安装向导里仍可改到其他可写路径
DefaultDirName={localappdata}\Programs\MoonCancer
DisableDirPage=no
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#MyOutputDir}
OutputBaseFilename=MoonCancer_x64_v{#MyAppVersion}_Setup
SetupIconFile=..\MoonCancer\resource\imagesUI\BB.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
AllowNoIcons=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "{#MyBuildDir}\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#MyBuildDir}\MoonCancer.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBuildDir}\Updater.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyBuildDir}\version.ini"; DestDir: "{app}"; Flags: ignoreversion
; assets 只在目标文件不存在时写入，避免覆盖用户已更新的资源；缺失文件仍会补齐
Source: "..\assets\*"; DestDir: "{app}\assets"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs

[InstallDelete]
; 覆盖升级时清掉旧的 app 目录，避免残留旧模块
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\update"
Type: files; Name: "{app}\Moon Cancer.exe"

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent
