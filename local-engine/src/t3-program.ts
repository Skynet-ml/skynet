/**
 * An agent or a terminal opens a page in the browser of its chat with `t3 browser open <address>`. T3's own command looks for the
 * server in the user's `~/.t3`. A program with the name `t3`, first in the server's PATH, gives that command Skynet's folder. All
 * other commands go to the user's own `t3`, so nothing else changes for the user.
 */
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { quote } from "./op-program.ts";

/** Writes the program and gives its folder. */
export function installT3Program(baseDir: string, nodePath: string, entry: string): string {
  const folder = join(baseDir, "t3-program");
  mkdirSync(folder, { recursive: true, mode: 0o700 });
  chmodSync(folder, 0o700);
  const program = join(folder, "t3");
  const script = `#!/bin/sh
if [ "$1" = browser ] && [ "$2" = open ]; then
  shift 2
  ELECTRON_RUN_AS_NODE=1 exec ${quote(nodePath)} --no-warnings ${quote(entry)} browser open --base-dir ${quote(baseDir)} "$@"
fi
set -f
IFS=:
for folder in $PATH; do
  if [ "$folder" != ${quote(folder)} ] && [ -f "$folder/t3" ] && [ -x "$folder/t3" ]; then exec "$folder/t3" "$@"; fi
done
echo "Only \\"t3 browser open <address>\\" works here. The program t3 is not installed." >&2
exit 127
`;
  writeFileSync(program, script, { mode: 0o700 });
  chmodSync(program, 0o700);
  return folder;
}
