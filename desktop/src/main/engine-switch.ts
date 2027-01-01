import fs from "node:fs";
import path from "node:path";
import type { IpcMain, IpcMainInvokeEvent } from "electron";
import type { EngineEnv } from "./engine";

const SETTINGS_FILE = "chat-engine.json";

export interface EngineSwitchOptions {
  ipcMain: Pick<IpcMain, "handle">;
  fromAppPage: (event: IpcMainInvokeEvent) => boolean;
  stateDir: string;
  /** Whether this app holds the files of the engine. */
  available: () => boolean;
  /** Quit and open the app again. */
  restart: () => void;
  log: (line: string) => void;
}

export interface EngineSwitch {
  /** The engine's variables for the backend: each one is empty while the user keeps the engine off. */
  env(found: EngineEnv): EngineEnv;
}

/** The user's switch for the chat engine on this computer. The app reads it at its start, so a change restarts the app. */
export function setupEngineSwitch(options: EngineSwitchOptions): EngineSwitch {
  const file = path.join(options.stateDir, SETTINGS_FILE);
  let enabled = true;
  try {
    enabled = (JSON.parse(fs.readFileSync(file, "utf8")) as { enabled?: unknown } | null)?.enabled !== false;
  } catch {
    // No file yet, or a damaged one: the engine is on.
  }

  options.ipcMain.handle("engine-switch:get", (event) => (options.fromAppPage(event) && options.available() ? enabled : null));
  options.ipcMain.handle("engine-switch:set", (event, on: unknown) => {
    if (!options.fromAppPage(event) || typeof on !== "boolean" || on === enabled) return;
    fs.mkdirSync(options.stateDir, { recursive: true });
    // A stop in the middle of a write must not leave half a file.
    const part = `${file}.${process.pid}.tmp`;
    fs.writeFileSync(part, JSON.stringify({ enabled: on }), { mode: 0o600 });
    fs.renameSync(part, file);
    options.log(`chat engine: turned ${on ? "on" : "off"}, restarting`);
    // After the answer to the page: the restart closes the page that asks.
    setImmediate(options.restart);
  });

  return {
    env: (found) => (enabled ? found : (Object.fromEntries(Object.keys(found).map((name) => [name, undefined])) as unknown as EngineEnv)),
  };
}
