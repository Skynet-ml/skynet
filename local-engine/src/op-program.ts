/**
 * T3 starts `op` by its name and gives it the server's environment, which every agent, terminal and script also gets.
 * So the 1Password sign-in stays out of the server. A program with the name `op`, first in the server's PATH, reads the
 * sign-in from the file and starts the real `op` with it, only when the T3 server itself asks for a secret.
 */
import { chmodSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

/** The names that `op` reads. */
export const ONE_PASSWORD_NAMES = ["OP_SERVICE_ACCOUNT_TOKEN", "OP_CONNECT_HOST", "OP_CONNECT_TOKEN"] as const;

/** A text as one word of a shell script. */
export const quote = (text: string): string => `'${text.replaceAll("'", `'\\''`)}'`;

// `execve` keeps the process, so T3's time limit and its stop reach the real program.
const script = (environmentFile: string): string => `import { accessSync, constants, readFileSync, statSync } from "node:fs";
import { delimiter, isAbsolute, join } from "node:path";
import { parseEnv } from "node:util";

const own = import.meta.dirname;
const args = process.argv.slice(2);
const env = { ...process.env };
delete env.ELECTRON_RUN_AS_NODE;
const real = (env.PATH ?? "").split(delimiter).filter((folder) => isAbsolute(folder) && folder !== own).map((folder) => join(folder, "op")).find((file) => {
  try {
    accessSync(file, constants.X_OK);
    return statSync(file).isFile();
  } catch {
    return false;
  }
});
if (!real) {
  console.error("The program op is not installed.");
  process.exit(127);
}
const read = (file) => {
  try {
    return readFileSync(file, "utf8").replace(/^\\uFEFF/, "");
  } catch {
    return "";
  }
};
// An agent, a terminal or a script that starts "op" is not the server, and gets no sign-in.
if (String(process.ppid) === read(join(own, "server.pid")) && args[0] === "--cache=false" && (args[1] === "read" || args[1] === "inject")) {
  const values = parseEnv(read(${JSON.stringify(environmentFile)}));
  for (const name of ${JSON.stringify(ONE_PASSWORD_NAMES)}) if (values[name]) env[name] = values[name];
}
process.execve(real, [real, ...args], env);
`;

/** Writes the program. `allow` names the T3 server that gets the sign-in. */
export function installOpProgram(baseDir: string, nodePath: string, environmentFile: string): { readonly folder: string; allow(pid: number): void } {
  const folder = join(baseDir, "op-program");
  mkdirSync(folder, { recursive: true, mode: 0o700 });
  chmodSync(folder, 0o700);
  // The process of an earlier server can have the same number now.
  rmSync(join(folder, "server.pid"), { force: true });
  const main = join(folder, "op.mjs");
  writeFileSync(main, script(environmentFile), { mode: 0o600 });
  const program = join(folder, "op");
  writeFileSync(program, `#!/bin/sh\nELECTRON_RUN_AS_NODE=1 exec ${quote(nodePath)} --no-warnings ${quote(main)} "$@"\n`, { mode: 0o700 });
  chmodSync(program, 0o700);
  return { folder, allow: (pid) => writeFileSync(join(folder, "server.pid"), String(pid), { mode: 0o600 }) };
}
