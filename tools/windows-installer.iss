[Setup]
AppId={{D4C7DD95-F0CA-463D-96C9-EB63E7D0B26D}
AppName=MacroFlow Studio
AppVersion={#AppVersion}
AppPublisher=MacroFlow Studio
AppPublisherURL=https://github.com/SakuraLoveForever/MacroFlowStudio-Releases
DefaultDirName={localappdata}\Programs\MacroFlow Studio
DefaultGroupName=MacroFlow Studio
DisableDirPage=no
DisableProgramGroupPage=yes
AllowNoIcons=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern
CloseApplications=no
RestartApplications=no
UninstallDisplayIcon={app}\MacroFlowStudio.exe
OutputBaseFilename=MacroFlowStudio_Setup_{#AppVersion}_win64
Compression=lzma2
SolidCompression=yes
ArchiveExtraction=full

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "{tmp}\pyside6-essentials-6.12.0.zip"; DestDir: "{app}\_internal"; ExternalSize: 218973578; Flags: external extractarchive recursesubdirs createallsubdirs ignoreversion
Source: "{tmp}\shiboken6-6.12.0.zip"; DestDir: "{app}\_internal"; ExternalSize: 3117427; Flags: external extractarchive recursesubdirs createallsubdirs ignoreversion
Source: "{tmp}\pynput-1.8.2.zip"; DestDir: "{app}\_internal"; ExternalSize: 305915; Flags: external extractarchive recursesubdirs createallsubdirs ignoreversion
Source: "{#InstallerPayload}\MacroFlowStudio.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#InstallerPayload}\_internal\*"; DestDir: "{app}\_internal"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#InstallerPayload}\rapidocr_ocr\*"; DestDir: "{app}\rapidocr_ocr"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#InstallerPayload}\qt-flowlayout-BSD-3-Clause.txt"; DestDir: "{app}"
Source: "{#InstallerPayload}\LGPL-3.0.txt"; DestDir: "{app}"
Source: "{#InstallerPayload}\GPL-3.0.txt"; DestDir: "{app}"
Source: "{#InstallerGuide}"; DestDir: "{app}"
Source: "{#InstallerNotices}"; DestDir: "{app}"

[Icons]
Name: "{group}\MacroFlow Studio"; Filename: "{app}\MacroFlowStudio.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\MacroFlow Studio"; Filename: "{app}\MacroFlowStudio.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Code]
const
  InstallPathTooLong = 'Choose an installation folder with a path of 90 characters or fewer.';

var
  DownloadPage: TDownloadWizardPage;

procedure InitializeWizard;
begin
  DownloadPage := CreateDownloadPage(
    'Downloading required runtime components',
    'Setup downloads and verifies Qt for Python, Shiboken6 and pynput.', nil);
  DownloadPage.ShowBaseNameInsteadOfUrl := True;
end;

function InstallPathFits: Boolean;
begin
  // The pinned Qt wheel has a 161-character relative path. Inno Setup 6
  // needs the full destination path to fit below the Windows MAX_PATH limit.
  Result := Length(WizardDirValue) <= 90;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpSelectDir) and (not InstallPathFits) then
  begin
    SuppressibleMsgBox(InstallPathTooLong, mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not InstallPathFits then
  begin
    Result := InstallPathTooLong;
    Log(Result);
    Exit;
  end;
  DownloadPage.Clear;
  DownloadPage.Add(
    'https://files.pythonhosted.org/packages/03/61/9a7e32a37b224f68506785bfb0f288d516098ec71681782d72b695a6c95d/pyside6_essentials-6.12.0-cp310-abi3-win_amd64.whl',
    'pyside6-essentials-6.12.0.zip', 'c9a95102aa23c1f86516a30d5a9be37552d324eee7e567eb7508973f1218cb42');
  DownloadPage.Add(
    'https://files.pythonhosted.org/packages/2a/b6/bee97e7a2edeab72aafabb46ee5adc939790a638d107860b4cad7a20e407/shiboken6-6.12.0-cp310-abi3-win_amd64.whl',
    'shiboken6-6.12.0.zip', 'a1906cb8116869178c64b6bab52623bbc8b4ceed7b30bfc3c9aa0f6e67f6438e');
  DownloadPage.Add(
    'https://files.pythonhosted.org/packages/6d/98/bbeb760852adb27f166ce1617f0e51aabb15f21b1e60ea703f2aed3c78ac/pynput-1.8.2-py2.py3-none-any.whl',
    'pynput-1.8.2.zip', '8cc38cf13a6ab2749cb375678be8a0fd705d7ce49c8001ff5db4007a723bbef1');
  if not WizardSilent then
    DownloadPage.Show;
  try
    try
      DownloadPage.Download;
    except
      Result := 'Required runtime download failed. ' + GetExceptionMessage;
      Log(Result);
    end;
  finally
    if not WizardSilent then
      DownloadPage.Hide;
  end;
end;
