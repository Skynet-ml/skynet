#!/bin/sh
# Stops a release when a file is not the one that its job made. Runs in the folder of the files:
# check-installers.sh <version> [all], with the SHA-256 of each file in the environment.
# "all" adds the Mac files and the signed feeds to the Windows and Linux installers.
check() {
  got=$(shasum -a 256 < "$1")
  if [ "${got%% *}" != "$2" ]; then
    echo "::error::$1 is not the file that its build job made: ${got%% *}, expected $2."
    exit 1
  fi
}
check "Skynet-$1-win-x64.exe" "$EXE_SHA256"
check "Skynet-$1-linux-x86_64.AppImage" "$APPIMAGE_SHA256"
check "Skynet-$1-linux-amd64.deb" "$DEB_SHA256"
if [ "${2:-}" = all ]; then
  check "Skynet-$1-mac-arm64.dmg" "$DMG_SHA256"
  check "Skynet-$1-mac-arm64.zip" "$ZIP_SHA256"
  check latest-win32-x64.json "$WIN32_FEED_SHA256"
  check latest-linux-appimage-x64.json "$APPIMAGE_FEED_SHA256"
  check latest-linux-deb-x64.json "$DEB_FEED_SHA256"
fi
