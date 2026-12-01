; Instalador do Predict Eye (Inno Setup 6).
; Não compile direto: use ferramentas\gerar_instalador.py, que gera o executável, o ícone e as
; imagens antes e passa AppVersion, SourceDir, BuildDir e OutputDir.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\PredictEye"
#endif
#ifndef BuildDir
  #define BuildDir "..\build"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

#define AppName "Predict Eye"
#define AppExe "PredictEye.exe"
#define TaskName "PredictEye Coleta"

[Setup]
AppId={{6F1C3B8E-9A47-4C2D-B5E1-3D7A2F904C61}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName={#AppName}
VersionInfoDescription=Instalador do {#AppName}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
; Administrador por padrão (instala para todos em Arquivos de Programas). Quem não é administrador
; pode escolher "Instalar só para mim" na primeira tela.
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Python 3.12 e Qt 6 exigem Windows 10 ou mais novo: avisa em vez de instalar algo que não abre
MinVersion=10.0
WizardStyle=modern
WizardSizePercent=110
SetupIconFile={#BuildDir}\predicteye.ico
WizardImageFile={#BuildDir}\wizard_large_100.bmp,{#BuildDir}\wizard_large_150.bmp,{#BuildDir}\wizard_large_200.bmp
WizardSmallImageFile={#BuildDir}\wizard_small_100.bmp,{#BuildDir}\wizard_small_150.bmp,{#BuildDir}\wizard_small_200.bmp
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir={#OutputDir}
OutputBaseFilename=PredictEye-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
; Fecha o Predict Eye (e o serviço) se estiverem abertos durante a atualização
CloseApplications=force
RestartApplications=no
SetupLogging=yes
ShowLanguageDialog=no

[Languages]
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[CustomMessages]
ptbr.TaskDesktop=Criar um atalho na Área de Trabalho
ptbr.TaskLogin=Abrir o Predict Eye ao entrar no Windows (fica na bandeja, perto do relógio, coletando)
ptbr.GroupStart=Início automático:
ptbr.RunNow=Abrir o Predict Eye agora
ptbr.DataKept=O programa foi removido.%n%nOs dados foram mantidos em:%n%1%n%n(configuração, logs e banco de teste). Se não for mais usar o Predict Eye neste computador, você pode apagar essa pasta.

[Tasks]
Name: "desktopicon"; Description: "{cm:TaskDesktop}"
Name: "loginstart"; Description: "{cm:TaskLogin}"; GroupDescription: "{cm:GroupStart}"; Flags: unchecked

[Dirs]
; Pasta de dados compartilhada: o app, o serviço e qualquer usuário do PC gravam nela.
; Não é apagada na desinstalação (guarda a configuração do banco e os logs).
Name: "{commonappdata}\PredictEye"; Permissions: users-modify; Flags: uninsneveruninstall; Check: IsAdminInstallMode

[InstallDelete]
; Atualização: apaga as bibliotecas da versão anterior antes de copiar as novas (evita misturar versões)
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "PredictEye.App"; Comment: "Monitoramento de energia, temperatura e liga/desliga"
Name: "{group}\{#AppName} (demonstração)"; Filename: "{app}\{#AppExe}"; Parameters: "--demo"; Comment: "Dados simulados. Não aciona nenhum equipamento real."
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; AppUserModelID: "PredictEye.App"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "PredictEye"; ValueData: """{app}\{#AppExe}"" --bandeja"; Flags: uninsdeletevalue; Tasks: loginstart

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:RunNow}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\schtasks.exe"; Parameters: "/End /TN ""{#TaskName}"""; Flags: runhidden; RunOnceId: "EndTask"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""{#TaskName}"" /F"; Flags: runhidden; RunOnceId: "DeleteTask"
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM {#AppExe}"; Flags: runhidden; RunOnceId: "KillApp"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Code]
var
  TaskExisted: Boolean;

function SchTasks(const Params: String): Integer;
var
  Code: Integer;
begin
  if not Exec(ExpandConstant('{sys}\schtasks.exe'), Params, '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := -1;
  Result := Code;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  { Atualização com a coleta como serviço ativa: para o serviço para liberar os arquivos
    e inicia de novo no fim, já com a versão nova. }
  TaskExisted := SchTasks('/Query /TN "{#TaskName}"') = 0;
  if TaskExisted then
    SchTasks('/End /TN "{#TaskName}"');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and TaskExisted then
    SchTasks('/Run /TN "{#TaskName}"');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
  begin
    DataDir := ExpandConstant('{commonappdata}\PredictEye');
    if DirExists(DataDir) then
      MsgBox(FmtMessage(CustomMessage('DataKept'), [DataDir]), mbInformation, MB_OK);
  end;
end;
