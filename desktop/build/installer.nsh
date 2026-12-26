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
    ${IfNot} ${Silent}
      MessageBox MB_OK|MB_ICONINFORMATION "Skynet keeps your data in $APPDATA\Skynet and $LOCALAPPDATA\Skynet. To delete the data, delete these folders."
    ${EndIf}
  ${EndIf}
!macroend
