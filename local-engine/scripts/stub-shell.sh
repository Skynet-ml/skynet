#!/bin/sh
# T3 asks the login shell for PATH with `-ilc`, which could add real vendor CLIs.
# No output means "PATH unchanged". Every other call is a normal shell.
case "$1" in -ilc|-lc|-ic) exit 0;; esac
exec /bin/sh "$@"
