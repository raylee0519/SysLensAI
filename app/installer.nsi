; Makes dist\SysLens_setup.exe from build\out\SysLens; run through build_exe.bat
Unicode true
ManifestDPIAware true
!include MUI2.nsh
!include x64.nsh
!include FileFunc.nsh

!define NAME "SysLens AI"
!define OLDNAME "detect_ai"  ; name until version 0.1.0
!define VERSION "0.5.0"
!define UNROOT "Software\Microsoft\Windows\CurrentVersion\Uninstall"
!define UNKEY "${UNROOT}\${NAME}"

Name "${NAME} ${VERSION}"
OutFile "..\dist\SysLens_setup.exe"
InstallDir "$PROGRAMFILES64\${NAME}"
RequestExecutionLevel admin
SetCompressor /SOLID lzma
BrandingText " "

!define MUI_ICON "syslens.ico"
!define MUI_UNICON "syslens.ico"
!define MUI_WELCOMEFINISHPAGE_BITMAP "installer_side.bmp"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "installer_side.bmp"
!define MUI_ABORTWARNING

!define MUI_WELCOMEPAGE_TITLE "Welcome to the ${NAME} setup"
!define MUI_WELCOMEPAGE_TEXT "This will install ${NAME} ${VERSION} on your computer.$\r$\n$\r$\n${NAME} watches Run keys, services and scheduled tasks, and explains each change with a model that runs on your own PC.$\r$\n$\r$\nThe model (2.8 GB) is not part of this setup. ${NAME} offers to download it when you first open it.$\r$\n$\r$\nClick Next to continue."
!insertmacro MUI_PAGE_WELCOME
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE FolderChosen
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "${NAME} is installed"
!define MUI_FINISHPAGE_TEXT "You can open it from the Start menu at any time.$\r$\n$\r$\nClick Finish to close this setup."
!define MUI_FINISHPAGE_RUN "$INSTDIR\SysLens.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Open ${NAME} now"
!define MUI_FINISHPAGE_SHOWREADME ""
!define MUI_FINISHPAGE_SHOWREADME_TEXT "Create a desktop shortcut"
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION DesktopShortcut
!insertmacro MUI_PAGE_FINISH

!define MUI_UNCONFIRMPAGE_TEXT_TOP "This removes ${NAME}, the downloaded model and the list of past changes."
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

!macro CheckClosed MUTEX
  System::Call 'kernel32::OpenMutex(i 0x100000, i 0, t "Local\${MUTEX}") p .r0'
  ${If} $0 P<> 0
    System::Call 'kernel32::CloseHandle(p r0)'
    MessageBox MB_OK|MB_ICONEXCLAMATION "The program is still running. Right-click its icon next to the clock and choose Quit (or close its window), then start this again." /SD IDOK
    Abort
  ${EndIf}
!macroend

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_OK|MB_ICONSTOP "${NAME} needs 64-bit Windows." /SD IDOK
    Abort
  ${EndIf}
  !insertmacro CheckClosed "SysLensAI_window"
  !insertmacro CheckClosed "detect_ai_window"
  SetRegView 64
  ReadRegStr $0 HKLM "${UNKEY}" "InstallLocation"  ; an update goes where the old version is
  ${If} $0 != ""
    StrCpy $INSTDIR $0
  ${EndIf}
FunctionEnd

Function un.onInit
  !insertmacro CheckClosed "SysLensAI_window"
  SetRegView 64
FunctionEnd

; Always use a folder of our own, because uninstalling removes folders inside it
Function FolderChosen
  ${GetFileName} "$INSTDIR" $0
  ${If} $0 != "${NAME}"
    StrCpy $INSTDIR "$INSTDIR\${NAME}"
  ${EndIf}
FunctionEnd

Function DesktopShortcut
  SetShellVarContext all
  CreateShortcut "$DESKTOP\${NAME}.lnk" "$INSTDIR\SysLens.exe"
FunctionEnd

; The program used to be called detect_ai: keep its model and past changes, remove the rest
!macro TakeOver FOLDER
  ${If} ${FileExists} "$1\${FOLDER}\*.*"
  ${AndIfNot} ${FileExists} "$INSTDIR\${FOLDER}\*.*"
    Rename "$1\${FOLDER}" "$INSTDIR\${FOLDER}"
    ${If} ${Errors}  ; on another drive
      ClearErrors
      CopyFiles /SILENT "$1\${FOLDER}" "$INSTDIR"
      ${IfNot} ${Errors}
        RMDir /r "$1\${FOLDER}"
      ${EndIf}
    ${EndIf}
  ${EndIf}
!macroend

Function TakeOverOldVersion
  ReadRegStr $1 HKLM "${UNROOT}\${OLDNAME}" "InstallLocation"
  ${If} $1 == ""
  ${OrIfNot} ${FileExists} "$1\detect_ai.exe"
    Return
  ${EndIf}
  CreateDirectory "$INSTDIR"
  ClearErrors
  !insertmacro TakeOver "models"
  !insertmacro TakeOver "llama"
  !insertmacro TakeOver "data"
  RMDir /r "$1\_internal"
  Delete "$1\detect_ai.exe"
  Delete "$1\uninstall.exe"
  RMDir "$1"  ; only if nothing else is left in it
  Delete "$SMPROGRAMS\${OLDNAME}.lnk"
  Delete "$DESKTOP\${OLDNAME}.lnk"
  DeleteRegKey HKLM "${UNROOT}\${OLDNAME}"
  ClearErrors
FunctionEnd

Section
  SetShellVarContext all
  SetRegView 64
  RMDir /r "$INSTDIR\_internal"  ; files of an older version; the model and past changes stay
  Call TakeOverOldVersion
  SetOutPath "$INSTDIR"
  File /r "..\build\out\SysLens\*.*"
  WriteUninstaller "$INSTDIR\uninstall.exe"
  CreateShortcut "$SMPROGRAMS\${NAME}.lnk" "$INSTDIR\SysLens.exe"
  WriteRegStr HKLM "${UNKEY}" "DisplayName" "${NAME}"
  WriteRegStr HKLM "${UNKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKLM "${UNKEY}" "DisplayIcon" "$INSTDIR\SysLens.exe"
  WriteRegStr HKLM "${UNKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "${UNKEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegDWORD HKLM "${UNKEY}" "NoModify" 1
  WriteRegDWORD HKLM "${UNKEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR\_internal" "/S=0K" $0 $1 $2
  WriteRegDWORD HKLM "${UNKEY}" "EstimatedSize" $0
SectionEnd

Section "Uninstall"
  SetShellVarContext all
  ${If} ${FileExists} "$INSTDIR\data\sysmon_turned_on"
    MessageBox MB_YESNO|MB_ICONQUESTION "${NAME} turned on Sysmon, which keeps recording. Turn it off as well?" /SD IDNO IDNO keep
    ${DisableX64FSRedirection}
    nsExec::ExecToLog '"$WINDIR\System32\sysmon.exe" -u'
    Pop $0
    nsExec::ExecToLog '"$WINDIR\System32\dism.exe" /Online /Disable-Feature /FeatureName:Sysmon /NoRestart'
    Pop $0
    ${EnableX64FSRedirection}
    keep:
  ${EndIf}
  RMDir /r "$INSTDIR\_internal"
  RMDir /r "$INSTDIR\llama"
  RMDir /r "$INSTDIR\models"
  RMDir /r "$INSTDIR\data"
  Delete "$INSTDIR\SysLens.exe"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"  ; only if nothing else is left in it
  Delete "$SMPROGRAMS\${NAME}.lnk"
  Delete "$DESKTOP\${NAME}.lnk"
  DeleteRegKey HKLM "${UNKEY}"
SectionEnd
