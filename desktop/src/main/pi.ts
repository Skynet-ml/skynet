import fs from "node:fs";
import path from "node:path";

/** The CLI entry of the Pi package that scripts/bundle-resources.mjs stages into stage/pi. */
const PI_CLI = path.join("pi", "node_modules", "@earendil-works", "pi-coding-agent", "dist", "bundle", "cli.js");

/** Quote one word for /bin/sh: the app's paths contain spaces ("Application Support", "Skynet Helper"). */
function shellQuote(word: string): string {
  return `'${word.replaceAll("'", `'\\''`)}'`;
}

// Pi's tools run the user's commands. An inherited ELECTRON_RUN_AS_NODE would
// turn any Electron app that such a command starts into plain Node, so Pi
// deletes it before its own code runs.
export const DROP_NODE_MODE = "data:text/javascript,delete process.env.ELECTRON_RUN_AS_NODE";

/**
 * The `pi` launcher script. The bundle has no Node of its own, so the
 * launcher runs Pi's CLI with the app's Electron in Node mode. Electron 45
 * has Node 24, and Pi 1.10.0 needs Node 22.19 or later.
 */
export function piLauncher(node: string, cli: string, prelude: string = DROP_NODE_MODE): string {
  return `#!/bin/sh\nELECTRON_RUN_AS_NODE=1 exec ${shellQuote(node)} --import ${shellQuote(prelude)} ${shellQuote(cli)} "$@"\n`;
}

/**
 * Write `<binDir>/pi` for the bundled Pi and return its path. The backend
 * allow-lists the environment of each `pi` process, so the launcher holds
 * absolute paths and needs no variable. Without a bundle (a dev run before
 * `npm run bundle:pi`), it deletes an old launcher and returns null, so the
 * backend finds `pi` on PATH.
 */
export function installPiLauncher(resourcesDir: string, binDir: string, node: string): string | null {
  return installLauncher(path.join(binDir, "pi"), node, path.join(resourcesDir, PI_CLI), DROP_NODE_MODE);
}

/** Write the launcher of one bundled CLI and return its path, or delete an old one and return null without the CLI. */
export function installLauncher(launcher: string, node: string, cli: string, prelude: string): string | null {
  if (!fs.existsSync(cli)) {
    fs.rmSync(launcher, { force: true });
    return null;
  }
  fs.mkdirSync(path.dirname(launcher), { recursive: true });
  fs.writeFileSync(launcher, piLauncher(node, cli, prelude), { mode: 0o755 });
  fs.chmodSync(launcher, 0o755);
  return launcher;
}

/**
 * The PATH and PI_BINARY of the API for one launcher. The local chat provider
 * looks up `pi` on PATH and other Pi callers read PI_BINARY, so both point at
 * the bundled Pi. The launcher folder goes first and only once, so no other
 * `pi` wins. Without a launcher, PATH stays as it is and PI_BINARY is unset.
 */
export function piEnv(launcher: string | null, loginPath: string): { PATH: string; PI_BINARY: string | undefined } {
  if (!launcher) return { PATH: loginPath, PI_BINARY: undefined };
  const dir = path.dirname(launcher);
  const rest = loginPath.split(path.delimiter).filter((entry) => entry && entry !== dir);
  return { PATH: [dir, ...rest].join(path.delimiter), PI_BINARY: launcher };
}
