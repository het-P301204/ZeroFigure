; ZeroFigure - Inno Setup 6 script
; Per-user install by default (no administrator rights); all-users install available from the
; privileges dialog. Explorer integration is optional, per-user and removed on uninstall.

#define AppName "ZeroFigure"
#ifndef AppVersion
  #define AppVersion "1.1.1"
#endif
#define AppPublisher "Het Patel"
#define AppExe "ZeroFigure.exe"

[Setup]
AppId={{7B3E2F0C-5A9D-4C1E-9F64-2E0A8D71C5B3}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppComments=Less Size. Same Substance. Offline PDF compression, optimisation and security. Made by Het.
AppCopyright=(c) 2026 Het Patel. Free software under the GNU AGPL-3.0.
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} Setup
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern
WizardImageFile=..\assets\branding\installer-wizard-100.bmp,..\assets\branding\installer-wizard-150.bmp,..\assets\branding\installer-wizard-200.bmp
WizardSmallImageFile=..\assets\branding\installer-small-100.bmp,..\assets\branding\installer-small-150.bmp,..\assets\branding\installer-small-200.bmp
SetupIconFile=..\assets\branding\zerofigure.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
LicenseFile=..\LICENSE
; This package is the install/uninstall engine. It is embedded in the animated front-end
; (installer\setup_ui) which ships as dist\installer\ZeroFigure_Setup.exe and runs this silently.
OutputDir=..\build\installer_core
OutputBaseFilename=ZeroFigure_core_setup
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=2
CloseApplications=yes
RestartApplications=no
ChangesAssociations=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked
Name: "contextmenu"; Description: "Add ""Compress / Protect / Open with ZeroFigure"" to the PDF right-click menu"; GroupDescription: "Windows integration (optional, reversible):"; Flags: unchecked
Name: "openwith"; Description: "Show ZeroFigure in ""Open with"" for PDF files (your default PDF app is not changed)"; GroupDescription: "Windows integration (optional, reversible):"; Flags: unchecked

[InstallDelete]
; Clear the previous version's bundled runtime before copying the new one, so files a newer build no longer
; ships (for example an older library's metadata) do not linger after an upgrade. No user data lives here.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\ZeroFigure\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\USER_GUIDE.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\PRIVACY_POLICY.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\TERMS_OF_USE.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; Comment: "Less Size. Same Substance."
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Parameters: "--register-shell"; Flags: runhidden waituntilterminated; Tasks: contextmenu; StatusMsg: "Adding Explorer context menu…"
Filename: "{app}\{#AppExe}"; Parameters: "--register-open-with"; Flags: runhidden waituntilterminated; Tasks: openwith; StatusMsg: "Registering ""Open with""…"
Filename: "{app}\{#AppExe}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\{#AppExe}"; Parameters: "--unregister-shell"; Flags: runhidden waituntilterminated; RunOnceId: "ZFUnregisterShell"

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\ZeroFigure\temp"
Type: filesandordirs; Name: "{localappdata}\ZeroFigure\ui-cache"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\ZeroFigure');
    if DirExists(DataDir) and not UninstallSilent() then
    begin
      if MsgBox('Also remove ZeroFigure settings, processing history and logs?' #13#10#13#10 +
                'Your PDF files are not affected.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
    end;
  end;
end;
