#define Product "PaperLibrary"
[Setup]
AppId={{C5BD0D99-1107-4A15-9395-4BC4FF0DE990}
AppName={#Product}
AppVersion={#ProductVersion}
VersionInfoVersion={#ProductVersion}.0
DefaultDirName={localappdata}\Programs\PaperLibrary
DisableDirPage=no
SetupMutex=PaperLibraryHELIX.Installer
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

[Messages]
SetupWindowTitle=安装 %1
SetupAppTitle=安装
UninstallAppFullTitle=卸载 %1
ButtonBack=上一步(&B)
ButtonNext=下一步(&N)
ButtonInstall=安装(&I)
ButtonFinish=完成(&F)
ButtonBrowse=浏览…
ButtonWizardBrowse=浏览…
ButtonCancel=取消
ButtonOK=确定
ButtonYes=是
ButtonNo=否
ClickNext=点击「下一步」继续。
WizardSelectDir=选择安装位置
SelectDirDesc=将 PaperLibrary 安装到哪里？
SelectDirLabel3=程序将安装在以下文件夹，安装版文献库默认保存在其 program\data 下。
SelectDirBrowseLabel=点击「浏览」可以更改位置，再点击「下一步」。
BrowseDialogTitle=选择安装文件夹
DiskSpaceMBLabel=安装程序至少需要 [mb] MB 可用空间；迁移已有文献库还需要额外空间。
WizardSelectTasks=快捷方式
SelectTasksDesc=选择打开 PaperLibrary 的方式
SelectTasksLabel2=开始菜单中会添加 PaperLibrary，也可以选择创建桌面快捷方式。
WizardReady=准备安装
ReadyLabel1=即将在此电脑上为当前用户安装 [name]。
ReadyLabel2a=点击「安装」继续。需要调整选项时可返回上一步。
ReadyLabel2b=点击「安装」继续。
ReadyMemoDir=安装位置
ReadyMemoGroup=开始菜单
ReadyMemoTasks=附加选项
WizardInstalling=正在安装
InstallingLabel=正在将 [name] 安装到此电脑。
StatusCreateDirs=正在创建目录…
StatusExtractFiles=正在安装程序文件…
StatusCreateIcons=正在创建快捷方式…
StatusSavingUninstall=正在保存卸载信息…
StatusRunProgram=正在完成安装…
StatusRollback=正在撤销本次安装…
FinishedHeadingLabel=[name] 已安装
FinishedLabel=你可以从开始菜单打开 [name]。
FinishedLabelNoIcons=[name] 安装完成。
ClickFinish=点击「完成」退出安装向导。
ConfirmUninstall=卸载 %1？文献库、原文和设置会保留，重新安装后可继续使用。
UninstalledAll=%1 已卸载，文献库已保留。
StatusUninstalling=正在卸载 %1…

[Tasks]
Name: desktopicon; Description: "创建桌面快捷方式"; Flags: unchecked

[Files]
Source: "migrate_library.py"; Flags: dontcopy
Source: "{#SourceDir}\*"; DestDir: "{app}\program"; Flags: ignoreversion recursesubdirs createallsubdirs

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
const
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{C5BD0D99-1107-4A15-9395-4BC4FF0DE990}_is1';
var LibraryPage: TInputDirWizardPage;
    ModePage: TInputOptionWizardPage;

procedure InitializeWizard;
begin
  ModePage := CreateInputOptionPage(wpSelectDir, '开始使用 PaperLibrary', '选择文献库',
    '如果这台电脑之前安装过安装版，重新安装后会继续使用保留的库。', True, False);
  ModePage.Add('使用安装版文献库（首次使用会创建空库）');
  ModePage.Add('从便携版复制文献库');
  ModePage.SelectedValueIndex := 0;
  if ExpandConstant('{param:LIBRARY|}') <> '' then ModePage.SelectedValueIndex := 1;
  LibraryPage := CreateInputDirPage(ModePage.ID, '带入旧文献库（可选）',
    '请选择旧版 data 文件夹。',
    '如需导入便携版，请先关闭旧程序和命令行服务，再选择包含 library.db 的 data 文件夹。安装器会复制文献、PDF 和设置，原目录会保留。', False, '');
  LibraryPage.Add('旧版 data 文件夹');
  LibraryPage.Values[0] := ExpandConstant('{param:LIBRARY|}');
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = LibraryPage.ID) and (ModePage.SelectedValueIndex = 0);
end;

function HasUnexpectedFiles(const Dir, AllowedDir: String): Boolean;
var F: TFindRec;
begin
  Result := False;
  if FindFirst(AddBackslash(Dir) + '*', F) then try
    repeat
      if (F.Name <> '.') and (F.Name <> '..') and ((CompareText(F.Name, AllowedDir) <> 0) or
         ((F.Attributes and $10) = 0) or ((F.Attributes and $400) <> 0)) then begin
        Result := True;
        Break;
      end;
    until not FindNext(F);
  finally
    FindClose(F);
  end;
end;

function TargetData: String;
begin
  Result := ExpandConstant('{app}\program\data');
end;

function RunLibraryHelper(const Params: String): Boolean;
var TempPython: String;
    Code: Integer;
begin
  ExtractTemporaryFile('migrate_library.py');
  ExtractTemporaryFiles('{app}\program\runtime\portable\*');
  TempPython := ExpandConstant('{tmp}\') + '{app}\program\runtime\portable\python.exe';
  Result := Exec(TempPython, '-I -B "' + ExpandConstant('{tmp}\migrate_library.py') + '" ' + Params,
    ExpandConstant('{tmp}'), SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

function Relocate(const NewRoot: String): String;
var OldRoot, Uninstaller, Cmd, Icon: String;
    Code: Integer;
begin
  Result := '原安装记录不完整。为保护文献库，本次安装已停止；请先检查原安装。';
  if not RegQueryStringValue(HKCU, UninstallKey, 'Inno Setup: App Path', OldRoot) then Exit;
  OldRoot := RemoveBackslashUnlessRoot(OldRoot);
  if CompareText(OldRoot, NewRoot) = 0 then begin
    Result := '此处已安装 PaperLibrary，请在应用内更新。如需原位重装，请先卸载，文献库将保留。';
    Exit;
  end;
  if not RegQueryStringValue(HKCU, UninstallKey, 'UninstallString', Cmd) then Exit;
  if not RegQueryStringValue(HKCU, UninstallKey, 'DisplayIcon', Icon) then Exit;
  Uninstaller := RemoveQuotes(Cmd);
  { Never execute the registry value as a command line. Only a single quoted
    file path is accepted; the helper checks its layout and filename. }
  if (Cmd <> '"' + Uninstaller + '"') or (Pos('"', Uninstaller) <> 0) or
     (Pos('"', OldRoot) <> 0) or (OldRoot = '') or
     (CompareText(Icon, AddBackslash(OldRoot) + 'program\PaperLibrary.exe') <> 0) then Exit;
  if ModePage.SelectedValueIndex = 1 then begin
    Result := '更改安装路径时会带入原安装的文献库，不能同时导入便携版。请返回选择「使用安装版文献库」。';
    Exit;
  end;
  Result := '未迁移。旧安装和文献库未改动；可返回选择其他位置，或取消安装。';
  if WizardSilent then Exit;
  if SuppressibleMsgBox('是否卸载旧位置的程序并安装到新位置？' + #13#10#13#10 +
     '原位置：' + OldRoot + #13#10 + '新位置：' + NewRoot + #13#10#13#10 +
     '请先关闭 PaperLibrary 和命令行服务。安装器会先复制并检查文献库，保留原数据作为备份。' +
     '选择「否」不会更改旧安装。', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) <> IDYES then Exit;
  Result := '未迁移。请关闭 PaperLibrary 后重试。';
  if CheckForMutexes('PaperLibraryHELIX.WebViewHost') then Exit;
  Result := '未卸载旧程序：请检查原安装及文献库、可用空间，并选择不含其他文件且与原位置不重叠的新文件夹。';
  if not RunLibraryHelper('--relocate "' + OldRoot + '" "' + NewRoot + '" "' + Uninstaller +
      '" "{#ProductVersion}"') then Exit;
  Result := '未完成迁移。请检查原安装状态；请勿删除旧文献库或新位置的副本。';
  if CheckForMutexes('PaperLibraryHELIX.WebViewHost') then Exit;
  if not Exec(Uninstaller, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', ExpandConstant('{tmp}'),
              SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then Exit;
  if RegKeyExists(HKCU, UninstallKey) or FileExists(AddBackslash(OldRoot) + 'program\PaperLibrary.exe') then Exit;
  Result := '';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  try
    if RegKeyExists(HKCU, UninstallKey) then
      Result := Relocate(ExpandConstant('{app}'))
    else if FileExists(ExpandConstant('{app}\program\PaperLibrary.exe')) then
      Result := '此处已安装 PaperLibrary，请在应用内更新。如需重新安装，请先卸载，文献库将保留。'
    else if HasUnexpectedFiles(ExpandConstant('{app}'), 'program') or
            HasUnexpectedFiles(ExpandConstant('{app}\program'), 'data') then
      Result := '安装目标包含其他程序文件。请使用空目录或仅保留安装版的 data 文件夹。'
    else if ModePage.SelectedValueIndex = 1 then begin
      if not FileExists(AddBackslash(LibraryPage.Values[0]) + 'library.db') then
        Result := '请选择包含 library.db 的 data 文件夹。'
      else if DirExists(TargetData) then
        Result := '目标位置已有文献库，不能覆盖。请返回并选择「使用安装版文献库」。'
      else if not ForceDirectories(ExtractFileDir(TargetData)) then
        Result := '无法创建文献库目标目录。'
      else if not RunLibraryHelper('"' + LibraryPage.Values[0] + '" "' + TargetData + '"') then
        Result := '旧文献库复制失败，未安装。请关闭旧程序，检查文献库、可用空间及目录链接后重试。原库保留在原处。';
    end;
  except
    Result := '未完成安装准备：' + GetExceptionMessage;
  end;
end;
