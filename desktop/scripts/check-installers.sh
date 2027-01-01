#!/bin/sh
# Stops a release when an installer is not the file that its build job made. Runs in the folder of
# the installers: check-installers.sh <version>, with the SHA-256 of each file in the environment.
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
