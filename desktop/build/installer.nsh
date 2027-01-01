; electron-builder includes this file by its name.
; The app id shows which app this is, as in VARIANTS of scripts/release-mac.mjs.
!if "${APP_ID}" == "com.skynetml.desktop.staging"
  !define LINK_SCHEME "skynet-staging"
  !define OTHER_LINK_SCHEME "skynet"
!else
  !define LINK_SCHEME "skynet"
  !define OTHER_LINK_SCHEME "skynet-staging"
!endif
!macro customUnInstall
  ${IfNot} ${isUpdated}
    ; The app writes the key of its link scheme at its start. Another Skynet copy can own the key now,
    ; so delete it only when its command starts a program in this install folder.
    ReadRegStr $R0 HKCU "Software\Classes\${LINK_SCHEME}\shell\open\command" ""
    StrLen $R1 '"$INSTDIR\'
    StrCpy $R0 $R0 $R1
    ${If} $R0 == '"$INSTDIR\'
      DeleteRegKey HKCU "Software\Classes\${LINK_SCHEME}"
    ${EndIf}
    ; Each install keeps a copy of the whole installer here, for automatic updates.
    ; Production and staging share this folder, so delete it only when the other app is not there.
    ; An old uninstaller can leave the key, so look for the program in its command: "<program>" "%1".
    ReadRegStr $R0 HKCU "Software\Classes\${OTHER_LINK_SCHEME}\shell\open\command" ""
    StrCpy $R0 $R0 -6 1
    ${IfNot} ${FileExists} $R0
      RMDir /r "$LOCALAPPDATA\skynet-desktop-updater"
    ${EndIf}
    ; The settings can give Windows a task that starts the app at each sign-in, and the app keeps a copy of the
    ; task (src/main/background-service.ts). Another Skynet copy can own the task, so delete it only when
    ; the copy starts a program in this install folder. A folder with "&" in its path does not match, and the task stays.
    StrCpy $R2 "$APPDATA\${PRODUCT_NAME}\local\${APP_ID}.background.xml"
    StrCpy $R3 "      <Command>$INSTDIR\"
    StrLen $R1 $R3
    StrCpy $R0 ""
    ClearErrors
    FileOpen $R4 $R2 r
    ${IfNot} ${Errors}
      ${Do}
        FileReadUTF16LE $R4 $R0
        ${If} ${Errors}
          ${ExitDo}
        ${EndIf}
        StrCpy $R0 $R0 $R1
      ${LoopUntil} $R0 == $R3
      FileClose $R4
    ${EndIf}
    ${If} $R0 == $R3
      ReadEnvStr $R3 USERDOMAIN
      ReadEnvStr $R4 USERNAME
      nsExec::Exec '"$SYSDIR\schtasks.exe" /Delete /TN "${APP_ID}.background-$R3-$R4" /F'
      Pop $R0
      ${If} $R0 == 0
        Delete $R2
      ${EndIf}
    ${EndIf}
    ; A one-click uninstaller always sets silent mode, so look for the /S of the user.
    ${GetParameters} $R0
    ClearErrors
    ${GetOptions} $R0 "/S" $R1
    ${If} ${Errors}
      MessageBox MB_OK|MB_ICONINFORMATION "${PRODUCT_NAME} keeps your data in $APPDATA\${PRODUCT_NAME} and $LOCALAPPDATA\${PRODUCT_NAME}. To delete the data, delete these folders."
    ${EndIf}
  ${EndIf}
!macroend
