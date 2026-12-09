#define Product "PaperLibrary"
[Setup]
AppId={{C5BD0D99-1107-4A15-9395-4BC4FF0DE990}
AppName={#Product}
AppVersion={#ProductVersion}
VersionInfoVersion={#ProductVersion}.0
DefaultDirName={localappdata}\Programs\PaperLibrary
DisableDirPage=yes
DefaultGroupName=PaperLibrary
DisableProgramGroupPage=yes
AllowNoIcons=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
MinVersion={#MinWindows}
UninstallFilesDir={app}\maintenance
UninstallDisplayIcon={app}\program\PaperLibrary.exe
AppMutex=PaperLibraryHELIX.WebViewHost
SetupIconFile={#SourceDir}\public\paperlibrary.ico
OutputBaseFilename=PaperLibrary-Setup
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Tasks]
Name: desktopicon; Description: "创建桌面快捷方式"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}\program"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "migrate_library.py"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Icons]
Name: "{group}\PaperLibrary"; Filename: "{app}\program\PaperLibrary.exe"; WorkingDir: "{app}\program"
Name: "{userdesktop}\PaperLibrary"; Filename: "{app}\program\PaperLibrary.exe"; WorkingDir: "{app}\program"; Tasks: desktopicon

[Run]
Filename: "{app}\program\PaperLibrary.exe"; Description: "打开 PaperLibrary"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\program\runtime"
Type: filesandordirs; Name: "{app}\program\paperlib"
Type: filesandordirs; Name: "{app}\program\tools"
Type: filesandordirs; Name: "{app}\program\shared"
Type: filesandordirs; Name: "{app}\program\vendor"
Type: filesandordirs; Name: "{app}\program\public"
Type: filesandordirs; Name: "{app}\program\assets"
Type: filesandordirs; Name: "{app}\program\launcher"
Type: dirifempty; Name: "{app}\program"

[Code]
var LibraryPage: TInputDirWizardPage;

procedure InitializeWizard;
begin
  LibraryPage := CreateInputDirPage(wpSelectDir, '带入旧文献库（可选）',
    '第一次使用可以留空，直接继续。',
    '如需导入便携版，请先关闭旧程序和命令行服务，再选择包含 library.db 的 data 文件夹。安装器会复制文献、PDF 和设置，原目录会保留。', False, '');
  LibraryPage.Add('旧版 data 文件夹');
  LibraryPage.Values[0] := ExpandConstant('{param:LIBRARY|}');
end;

function TargetData: String;
begin
  Result := ExpandConstant('{app}\program\data');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if FileExists(ExpandConstant('{app}\program\PaperLibrary.exe')) then
    Result := '此处已安装 PaperLibrary，请在应用内更新。如需重新安装，请先卸载，文献库将保留。'
  else if LibraryPage.Values[0] <> '' then begin
    if not FileExists(AddBackslash(LibraryPage.Values[0]) + 'library.db') then
      Result := '请选择包含 library.db 的 data 文件夹。'
    else if DirExists(TargetData) then
      Result := '目标位置已有文献库，不能覆盖。请清空导入选项以继续使用现有库。';
  end;
end;

procedure CurStepChanged(Step: TSetupStep);
var Code: Integer;
begin
  if (Step = ssPostInstall) and (LibraryPage.Values[0] <> '') then
    if not Exec(ExpandConstant('{app}\program\runtime\portable\python.exe'),
      '-B "' + ExpandConstant('{tmp}\migrate_library.py') + '" "' + LibraryPage.Values[0] + '" "' + TargetData + '"',
      '', SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then
      RaiseException('旧文献库复制失败。请检查空间、关闭旧程序并确认库中没有目录链接。原库保留在原处。');
end;
