; Inno Setup script for Podbye — https://jrsoftware.org/isinfo.php
;
; Build the app first, then compile this, handing it the version that
; app/version.py holds (PowerShell, from the repository root):
;   .venv\Scripts\python.exe -m PyInstaller --noconfirm podbye.spec
;   iscc "/DAppVersion=$(.venv\Scripts\python.exe tools\release_version.py)" installer\Podbye.iss
; Output: installer\Output\PodbyeSetup-<version>.exe
;
; This installs the whole dist\Podbye FOLDER, not a repacked single file.
; That is deliberate and is a licensing requirement, not a packaging habit:
; Podbye links Qt under the LGPL v3, whose section 4(d) requires that whoever
; receives the program can replace the Qt libraries with their own build. The
; DLLs must therefore land on disk as ordinary, replaceable files. Do not
; "improve" this by compressing them into the installer executable itself.

#define AppName        "Podbye"
; No version is written here. app/version.py is the single source of truth and
; the build passes it in with /DAppVersion=...; a second copy in this file is
; a second number to forget to bump, and it did drift.
#ifndef AppVersion
  #error AppVersion is not defined. Compile with /DAppVersion=<version>, using the value printed by: python tools\release_version.py
#endif
#define AppPublisher   "Nazar Hetman"
; The COPYRIGHT of app/version.py; a test keeps the two equal.
#define AppCopyright   "Copyright (c) 2026 Nazar Hetman"
; The version resource's fixed part holds numbers only, so "1.0.0-beta.7"
; is written there as 1.0.0. The full version, label included, goes in the
; text fields, which are the ones Windows displays.
#if Pos("-", AppVersion) > 0
  #define AppVersionNumbers Copy(AppVersion, 1, Pos("-", AppVersion) - 1)
#else
  #define AppVersionNumbers AppVersion
#endif
#define AppExeName     "Podbye.exe"
; PyInstaller's own output folder, exactly as podbye.spec and release.yml
; produce it. Packaging a renamed copy kept aside by hand made the release
; workflow compile against a folder no build creates.
#define SourceDir      "..\dist\Podbye"
; Must stay identical to the string app/main.py passes to
; SetCurrentProcessExplicitAppUserModelID. See the [Icons] note below.
#define AppUserModelID "Podbye.App"

[Setup]
AppId={{8F3C1A62-4D77-4B21-9E4E-7A1D0C5B9E10}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppCopyright={#AppCopyright}
; Version resource of the setup program itself (Properties > Details).
VersionInfoVersion={#AppVersionNumbers}
VersionInfoTextVersion={#AppVersion}
VersionInfoProductVersion={#AppVersionNumbers}
VersionInfoProductTextVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
VersionInfoCompany={#AppPublisher}
VersionInfoCopyright={#AppCopyright}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
; Per-user by default: {autopf} resolves to %LOCALAPPDATA%\Programs\Podbye
; and no elevation is asked for. Podbye never needs elevation to do its
; own work — the scanner records permission-denied paths and moves on — so
; the only thing admin would buy is the folder name.
;
; That trade is worse than it looks for this build. The executable is
; unsigned, so a first run already costs a SmartScreen warning; a UAC
; prompt on top of it makes two alarming dialogs before the program
; opens, to install a cleanup tool. Per-user is also what the tools this
; sits beside do — VS Code, Discord, Ollama, LM Studio all land in
; %LOCALAPPDATA%\Programs.
;
; Anyone who wants C:\Program Files\Podbye still gets it from the
; install-mode page, or with /ALLUSERS.
PrivilegesRequired=lowest
; 'commandline' as well as 'dialog' so /ALLUSERS and /CURRENTUSER work:
; an unattended deployment can pick a mode without a human at the
; wizard, and the install can be verified in both modes. Neither switch
; skips elevation — /ALLUSERS still prompts for it.
PrivilegesRequiredOverridesAllowed=dialog commandline
OutputDir=Output
OutputBaseFilename=PodbyeSetup-{#AppVersion}
SetupIconFile=..\app\assets\podbye.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Shown before install: Podbye's own license, the GNU GPL v3. The bundled
; third-party licenses are installed alongside and linked from the app.
LicenseFile=..\LICENSE
InfoBeforeFile=Readme-before-install.txt
UninstallDisplayIcon={app}\{#AppExeName}
; An upgrade replaces Podbye.exe in place, and Windows keeps showing the icon
; it cached for that path: the taskbar went on drawing the previous version's
; icon for Podbye.App after the new one was installed. Podbye registers no
; file types; this setting is what makes Setup and the uninstaller send
; SHCNE_ASSOCCHANGED when they finish, the notice that makes the shell drop
; those cached icons.
ChangesAssociations=yes
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
MinVersion=10.0.17763

[Languages]
; One entry per language the application itself ships (app/locales/, and
; i18n.LANGUAGES). An installer that speaks fewer languages than the
; program it installs greets someone in English and then switches on them.
Name: "english";   MessagesFile: "compiler:Default.isl"
Name: "ukrainian"; MessagesFile: "compiler:Languages\Ukrainian.isl"; InfoBeforeFile: "Readme-before-install.uk.txt"
Name: "german";    MessagesFile: "compiler:Languages\German.isl"; InfoBeforeFile: "Readme-before-install.de.txt"
Name: "spanish";   MessagesFile: "compiler:Languages\Spanish.isl"; InfoBeforeFile: "Readme-before-install.es.txt"
Name: "french";    MessagesFile: "compiler:Languages\French.isl"; InfoBeforeFile: "Readme-before-install.fr.txt"
Name: "polish";    MessagesFile: "compiler:Languages\Polish.isl"; InfoBeforeFile: "Readme-before-install.pl.txt"

[CustomMessages]
; Podbye's own texts. This file starts with a UTF-8 mark so that Inno Setup reads
; them as Unicode.
english.LicenseShortcut=License
english.NoticesShortcut=Third-party notices
english.DeleteData=Also delete Podbye's saved scan results and settings?
english.KeepData=Choose No to keep them for a future reinstall.
ukrainian.LicenseShortcut=Ліцензія
ukrainian.NoticesShortcut=Ліцензії сторонніх компонентів
ukrainian.DeleteData=Видалити також збережені результати сканувань і налаштування Podbye?
ukrainian.KeepData=Виберіть «Ні», щоб залишити їх на випадок повторного встановлення.
german.LicenseShortcut=Lizenz
german.NoticesShortcut=Hinweise zu Drittanbietern
german.DeleteData=Auch die gespeicherten Scanergebnisse und Einstellungen von Podbye löschen?
german.KeepData=Wählen Sie „Nein“, um sie für eine spätere Neuinstallation zu behalten.
spanish.LicenseShortcut=Licencia
spanish.NoticesShortcut=Avisos de terceros
spanish.DeleteData=¿Eliminar también los resultados de análisis y los ajustes guardados de Podbye?
spanish.KeepData=Elige «No» para conservarlos por si vuelves a instalarlo.
french.LicenseShortcut=Licence
french.NoticesShortcut=Mentions des composants tiers
french.DeleteData=Supprimer aussi les résultats d’analyse et les réglages enregistrés de Podbye ?
french.KeepData=Choisissez « Non » pour les conserver en vue d’une réinstallation.
polish.LicenseShortcut=Licencja
polish.NoticesShortcut=Informacje o składnikach innych firm
polish.DeleteData=Usunąć także zapisane wyniki skanowania i ustawienia Podbye?
polish.KeepData=Wybierz „Nie”, aby zachować je na wypadek ponownej instalacji.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; recursesubdirs picks up _internal\ — including the replaceable Qt DLLs and
; the bundled license texts.
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Installing over an older version only adds and overwrites files; it never
; removes one the new build no longer ships. Those leftovers are not inert:
; Qt loads every plugin it finds, and Windows prefers a DLL beside the
; program, so an upgraded install ran 1.0.0-beta.5's ucrtbase.dll and image
; plugin instead of the payload that was tested.
;
; Each line names one file that 1.0.0-beta.5 installed and this build does
; not ship - the difference between the two builds' file lists, nothing
; guessed and no wildcards. Only {app}\_internal is touched; user data lives
; in %APPDATA%\Podbye and is never named here. A file listed here that a
; build ships again is harmless: these deletions run before [Files] copies.
;
; The app-local universal C runtime: the build now relies on Windows' own.
Type: files; Name: "{app}\_internal\api-ms-win-core-console-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-datetime-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-debug-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-errorhandling-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-fibers-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-file-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-file-l1-2-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-file-l2-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-handle-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-heap-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-interlocked-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-libraryloader-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-localization-l1-2-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-memory-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-namedpipe-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-processenvironment-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-processthreads-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-processthreads-l1-1-1.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-profile-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-rtlsupport-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-string-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-synch-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-synch-l1-2-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-sysinfo-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-timezone-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-core-util-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-conio-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-convert-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-environment-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-filesystem-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-heap-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-locale-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-math-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-process-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-runtime-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-stdio-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-string-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-time-l1-1-0.dll"
Type: files; Name: "{app}\_internal\api-ms-win-crt-utility-l1-1-0.dll"
Type: files; Name: "{app}\_internal\ucrtbase.dll"
; Qt modules and plugins the build stopped collecting (see podbye.spec).
Type: files; Name: "{app}\_internal\PySide6\Qt6OpenGL.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6Pdf.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6Qml.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6QmlMeta.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6QmlModels.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6QmlWorkerScript.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6Quick.dll"
Type: files; Name: "{app}\_internal\PySide6\Qt6VirtualKeyboard.dll"
Type: files; Name: "{app}\_internal\PySide6\opengl32sw.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\generic\qtuiotouchplugin.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\imageformats\qgif.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\imageformats\qicns.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\imageformats\qjpeg.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\imageformats\qpdf.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\imageformats\qtga.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\imageformats\qtiff.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\imageformats\qwbmp.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\imageformats\qwebp.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\networkinformation\qnetworklistmanager.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\platforminputcontexts\qtvirtualkeyboardplugin.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\platforms\qdirect2d.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\platforms\qminimal.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\platforms\qoffscreen.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\tls\qcertonlybackend.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\tls\qopensslbackend.dll"
Type: files; Name: "{app}\_internal\PySide6\plugins\tls\qschannelbackend.dll"
; Shortcuts that have a translated name now. Without this an upgrade would leave
; the English one beside it.
Type: files; Name: "{group}\License.lnk"
Type: files; Name: "{group}\Third-party notices.lnk"
; The plugin folders those files leave empty. dirifempty removes a folder
; only when nothing is left in it.
Type: dirifempty; Name: "{app}\_internal\PySide6\plugins\generic"
Type: dirifempty; Name: "{app}\_internal\PySide6\plugins\networkinformation"
Type: dirifempty; Name: "{app}\_internal\PySide6\plugins\platforminputcontexts"
Type: dirifempty; Name: "{app}\_internal\PySide6\plugins\tls"

[Icons]
; The two shortcuts that launch the program carry the same AppUserModelID the
; process sets for itself. Windows treats that ID as the app's taskbar
; identity, then looks for a shortcut declaring it to find the icon and name
; for that identity — with none, the running window had a taskbar button and
; no icon. The other three entries open a document or the uninstaller, so they
; are not this application and must not claim its identity.
Name: "{group}\{#AppName}";                 Filename: "{app}\{#AppExeName}"; AppUserModelID: "{#AppUserModelID}"
Name: "{group}\{cm:LicenseShortcut}";         Filename: "{app}\_internal\LICENSE"
Name: "{group}\{cm:NoticesShortcut}";         Filename: "{app}\_internal\THIRD-PARTY-NOTICES.md"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}";           Filename: "{app}\{#AppExeName}"; Tasks: desktopicon; AppUserModelID: "{#AppUserModelID}"

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Scan sessions and settings live in %APPDATA%\Podbye. They are NOT removed
; automatically — a user reinstalling should not silently lose their history.
; The uninstaller offers it instead (see [Code] below).
Type: filesandordirs; Name: "{app}\_internal\__pycache__"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{userappdata}\Podbye');
    // Never during a silent uninstall. There is nobody to ask, and the
    // value this box returns when it cannot be shown was Yes — so
    // `unins000.exe /VERYSILENT /SUPPRESSMSGBOXES`, the form an unattended
    // deployment or an upgrade script uses, destroyed every scan record and
    // setting the user had, without asking and without saying so. Not being
    // able to ask now means not deleting, which is what the note above
    // always intended.
    //
    // MB_DEFBUTTON2 makes No the default for the interactive case as well,
    // so leaning on Enter keeps the data rather than removing it.
    if DirExists(DataDir) and (not UninstallSilent) then
      if MsgBox(CustomMessage('DeleteData') + #13#10 + #13#10 +
                DataDir + #13#10 + #13#10 +
                CustomMessage('KeepData'),
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
