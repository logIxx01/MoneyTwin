; Установщик MoneyTwin (Inno Setup 7).
; Берёт готовую сборку из корня папки проекта (MoneyTwin.exe, _internal, pgsql, licenses)
; и кладёт MoneyTwin_Setup.exe в папку «Установщик» рядом с ней.
; Сборка: "%LOCALAPPDATA%\Programs\Inno Setup 7\ISCC.exe" MoneyTwin.iss

#define AppName "MoneyTwin"
#define AppVersion "1.0"
#define AppExe "MoneyTwin.exe"
#define Build "..\.."

[Setup]
AppId={{169D5E06-D4A3-4023-A5A3-AFD8DD39FF40}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Адилхан Олжас, Байбусин Кайдар
AppComments=Десктопный финансовый ассистент
; Без прав администратора: программа ставится в %LOCALAPPDATA%\Programs\MoneyTwin.
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#Build}\Установщик
OutputBaseFilename=MoneyTwin_Setup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "uninstallicon"; Description: "Значок «Удалить MoneyTwin» на рабочем столе"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#Build}\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Build}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Build}\pgsql\*"; DestDir: "{app}\pgsql"; Flags: ignoreversion recursesubdirs createallsubdirs
; PostgreSQL нужна среда Visual C++ 2015–2022. Кладём её рядом с pg_ctl.exe из _internal,
; чтобы база запускалась и на компьютере без установленного Visual C++ Redistributable.
Source: "{#Build}\_internal\VCRUNTIME140.dll"; DestDir: "{app}\pgsql\bin"; Flags: ignoreversion
Source: "{#Build}\_internal\VCRUNTIME140_1.dll"; DestDir: "{app}\pgsql\bin"; Flags: ignoreversion
Source: "{#Build}\_internal\PySide6\MSVCP140.dll"; DestDir: "{app}\pgsql\bin"; Flags: ignoreversion
Source: "{#Build}\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Build}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Build}\Android\*.apk"; DestDir: "{app}\Android"; Flags: ignoreversion skipifsourcedoesntexist
Source: "{#Build}\cloud.example.txt"; DestDir: "{app}"; Flags: ignoreversion
; Адрес облака: с ним открывается облачный вход. Свой cloud.txt пользователя при обновлении не затирается.
Source: "{#Build}\cloud.txt"; DestDir: "{app}"; Flags: onlyifdoesntexist skipifsourcedoesntexist

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\MoneyTwin — личная база"; Filename: "{app}\{#AppExe}"; Parameters: "--local"; Comment: "База на этом компьютере, без облака"
Name: "{group}\MoneyTwin — демонстрация"; Filename: "{app}\{#AppExe}"; Parameters: "--reset-demo"; Comment: "Демо с датами от сегодняшнего дня"
; Удаление: пункт в меню «Пуск», ярлык в папке программы и, по желанию, на рабочем столе.
; Ещё MoneyTwin удаляется обычным способом: «Параметры» → «Приложения» → «Установленные приложения».
Name: "{group}\Удалить {#AppName}"; Filename: "{uninstallexe}"; Comment: "Удалить MoneyTwin с этого компьютера"
Name: "{app}\Удалить {#AppName}"; Filename: "{uninstallexe}"; Comment: "Удалить MoneyTwin с этого компьютера"
Name: "{autodesktop}\Удалить {#AppName}"; Filename: "{uninstallexe}"; Tasks: uninstallicon; Comment: "Удалить MoneyTwin с этого компьютера"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Если встроенный PostgreSQL ещё работает, останавливаем его, иначе файлы pgsql не удалятся.
Filename: "{app}\pgsql\bin\pg_ctl.exe"; Parameters: "stop -D ""{localappdata}\MoneyTwin\postgres"" -m fast -w -t 20"; Flags: runhidden waituntilterminated; RunOnceId: "StopPostgres"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal\__pycache__"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  PgCtl: String;
  Code: Integer;
begin
  Result := '';
  { При обновлении поверх старой версии сначала останавливаем её PostgreSQL. }
  PgCtl := ExpandConstant('{app}\pgsql\bin\pg_ctl.exe');
  if FileExists(PgCtl) then
    Exec(PgCtl, 'stop -D "' + ExpandConstant('{localappdata}\MoneyTwin\postgres') + '" -m fast -w -t 20', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

var
  RemoveData: Boolean;

{ Перед удалением: спросить, удалять ли данные на этом компьютере. По умолчанию — «Нет». }
function InitializeUninstall(): Boolean;
begin
  Result := True;
  RemoveData := False;
  if not UninstallSilent then
    RemoveData := MsgBox('Удалить также данные MoneyTwin на этом компьютере?' + #13#10 + #13#10 +
      'Это личная и демонстрационная базы и настройки оформления из папки' + #13#10 +
      ExpandConstant('{localappdata}\MoneyTwin') + '.' + #13#10 +
      'Восстановить их будет нельзя. Данные в облаке MoneyTwin не затрагиваются.' + #13#10 + #13#10 +
      '«Нет» — удалить только программу, данные останутся.',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;
  DataDir := ExpandConstant('{localappdata}\MoneyTwin');
  if RemoveData then
  begin
    { PostgreSQL уже остановлен шагом [UninstallRun]. }
    DelTree(DataDir, True, True, True);
    RegDeleteKeyIncludingSubkeys(HKCU, 'Software\MoneyTwin');
    if not UninstallSilent then
      MsgBox('MoneyTwin и его данные на этом компьютере удалены.', mbInformation, MB_OK);
  end
  else if not UninstallSilent then
    MsgBox('Программа удалена. Ваши данные остались в папке' + #13#10 + DataDir + #13#10 +
      'При повторной установке MoneyTwin откроет их снова.', mbInformation, MB_OK);
end;
