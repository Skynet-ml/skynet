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
    ; A one-click uninstaller always sets silent mode, so look for the /S of the user.
    ${GetParameters} $R0
    ClearErrors
    ${GetOptions} $R0 "/S" $R1
    ${If} ${Errors}
      MessageBox MB_OK|MB_ICONINFORMATION "${PRODUCT_NAME} keeps your data in $APPDATA\${PRODUCT_NAME} and $LOCALAPPDATA\${PRODUCT_NAME}. To delete the data, delete these folders."
    ${EndIf}
  ${EndIf}
!macroend
