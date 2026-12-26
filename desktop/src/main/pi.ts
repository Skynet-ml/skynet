import fs from "node:fs";
import path from "node:path";
import { isWindows, pathOf, type Platform } from "./platform";

/** The CLI entry of the Pi package that scripts/bundle-resources.mjs stages into stage/pi. */
const PI_CLI = path.join("pi", "node_modules", "@earendil-works", "pi-coding-agent", "dist", "bundle", "cli.js");

/** Quote one word for /bin/sh: the app's paths contain spaces ("Application Support", "Skynet Helper"). */
function shellQuote(word: string): string {
  return `'${word.replaceAll("'", `'\\''`)}'`;
}

/** Quote one word for a .cmd file. A Windows path has no quote character, and a doubled % is a plain one. */
function cmdQuote(word: string): string {
  if (word.includes('"')) throw new Error(`A Windows launcher cannot hold a quote character: ${word}`);
  return `"${word.replaceAll("%", "%%")}"`;
}

// Pi's tools run the user's commands. An inherited ELECTRON_RUN_AS_NODE would
// turn any Electron app that such a command starts into plain Node, so Pi
// deletes it before its own code runs.
export const DROP_NODE_MODE = "data:text/javascript,delete process.env.ELECTRON_RUN_AS_NODE";

/**
 * The `pi` launcher script. The bundle has no Node of its own, so the
 * launcher runs Pi's CLI with the app's Electron in Node mode. Electron 45
 * has Node 24, and Pi 1.10.0 needs Node 22.19 or later.
 *
 * On Windows it is a .cmd file. cmd.exe reads the arguments again, so callers
 * must pass only fixed flags and paths, never text from a user or a model. Also
 * a path with & breaks the line, because Python quotes only a word with a space.
 * chcp 65001 makes cmd.exe read the rest of the file as UTF-8 (a Hebrew user name).
 */
export function piLauncher(node: string, cli: string, prelude: string = DROP_NODE_MODE, platform?: Platform): string {
  if (isWindows(platform)) {
    return `@echo off\r\nsetlocal DisableDelayedExpansion\r\n"%SystemRoot%\\System32\\chcp.com" 65001 >nul\r\nset "ELECTRON_RUN_AS_NODE=1"\r\n${cmdQuote(node)} --import ${cmdQuote(prelude)} ${cmdQuote(cli)} %*\r\n`;
  }
  return `#!/bin/sh\nELECTRON_RUN_AS_NODE=1 exec ${shellQuote(node)} --import ${shellQuote(prelude)} ${shellQuote(cli)} "$@"\n`;
}

/**
 * Write `<binDir>/pi` (`pi.cmd` on Windows) for the bundled Pi and return its path. The backend
 * allow-lists the environment of each `pi` process, so the launcher holds
 * absolute paths and needs no variable. Without a bundle (a dev run before
 * `npm run bundle:pi`), it deletes an old launcher and returns null, so the
 * backend finds `pi` on PATH. The same applies on Windows to a folder with a
 * character that ends a word for cmd.exe: C:\Users\R&D\... would run C:\Users\R.
 */
export function installPiLauncher(resourcesDir: string, binDir: string, node: string, platform?: Platform): string | null {
  const launcher = path.join(binDir, isWindows(platform) ? "pi.cmd" : "pi");
  if (isWindows(platform) && /[&^,;=]/.test(launcher)) {
    fs.rmSync(launcher, { force: true });
    return null;
  }
  return installLauncher(launcher, node, path.join(resourcesDir, PI_CLI), DROP_NODE_MODE);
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
export function piEnv(launcher: string | null, loginPath: string, platform?: Platform): { PATH: string; PI_BINARY: string | undefined } {
  if (!launcher) return { PATH: loginPath, PI_BINARY: undefined };
  const { delimiter, dirname } = pathOf(platform);
  const dir = dirname(launcher);
  const rest = loginPath.split(delimiter).filter((entry) => entry && entry !== dir);
  return { PATH: [dir, ...rest].join(delimiter), PI_BINARY: launcher };
}
