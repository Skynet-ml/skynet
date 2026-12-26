; electron-builder includes this file by its name.
!macro customUnInstall
  ${IfNot} ${isUpdated}
    ; The app writes the skynet:// key at its start. Another Skynet copy can own the key now,
    ; so delete it only when its command starts a program in this install folder.
    ReadRegStr $R0 HKCU "Software\Classes\skynet\shell\open\command" ""
    StrLen $R1 '"$INSTDIR\'
    StrCpy $R0 $R0 $R1
    ${If} $R0 == '"$INSTDIR\'
      DeleteRegKey HKCU "Software\Classes\skynet"
    ${EndIf}
    ; Each install keeps a copy of the whole installer here, for automatic updates.
    RMDir /r "$LOCALAPPDATA\skynet-desktop-updater"
    ; A one-click uninstaller always sets silent mode, so look for the /S of the user.
    ${GetParameters} $R0
    ClearErrors
    ${GetOptions} $R0 "/S" $R1
    ${If} ${Errors}
      MessageBox MB_OK|MB_ICONINFORMATION "Skynet keeps your data in $APPDATA\Skynet and $LOCALAPPDATA\Skynet. To delete the data, delete these folders."
    ${EndIf}
  ${EndIf}
!macroend
