import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setupEngineSwitch } from "../src/main/engine-switch";

const FOUND = { SKYNET_ENGINE_NODE: "/e/node", SKYNET_ENGINE_ENTRY: "/e/engine.mjs", SKYNET_ENGINE_T3_ENTRY: "/e/bin.mjs", SKYNET_ENGINE_DATA_DIR: "/d/engine" };
let stateDir: string;
beforeEach(() => void (stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "engine-switch-"))));
afterEach(() => fs.rmSync(stateDir, { recursive: true, force: true }));

/** One start of the app. */
function start() {
  const handlers = new Map<string, (event: unknown, arg?: unknown) => unknown>();
  const now = { page: true, available: true };
  const restart = vi.fn();
  const engine = setupEngineSwitch({
    ipcMain: { handle: (name: string, run: (event: unknown, arg?: unknown) => unknown) => void handlers.set(name, run) } as never,
    fromAppPage: () => now.page,
    stateDir,
    available: () => now.available,
    restart,
    log: () => {},
  });
  const set = async (on: unknown) => {
    handlers.get("engine-switch:set")!({}, on);
    await new Promise((done) => setImmediate(done));
  };
  return { now, restart, engine, set, get: () => handlers.get("engine-switch:get")!({}) };
}

it("turns the engine off and on with a restart, and keeps the choice", async () => {
  const first = start();
  expect(first.get()).toBe(true);
  expect(first.engine.env(FOUND)).toEqual(FOUND);
  await first.set(true);
  expect(first.restart).not.toHaveBeenCalled();
  await first.set(false);
  expect(first.restart).toHaveBeenCalledOnce();

  const second = start();
  expect(second.get()).toBe(false);
  const off = second.engine.env(FOUND);
  // Each name stays, so the backend does not get a value from the shell.
  expect(Object.keys(off)).toEqual(Object.keys(FOUND));
  expect(Object.values(off).every((value) => value === undefined)).toBe(true);
  await second.set(true);
  expect(second.restart).toHaveBeenCalledOnce();
  expect(start().engine.env(FOUND)).toEqual(FOUND);
});

it("answers only the app's own page, and has no switch without an engine", async () => {
  const app = start();
  app.now.available = false;
  expect(app.get()).toBeNull();
  app.now.available = true;
  app.now.page = false;
  expect(app.get()).toBeNull();
  await app.set(false);
  expect(app.restart).not.toHaveBeenCalled();
  app.now.page = true;
  await app.set("off");
  expect(app.restart).not.toHaveBeenCalled();
});

it("keeps the engine on after a damaged file", () => {
  fs.writeFileSync(path.join(stateDir, "chat-engine.json"), "{");
  expect(start().get()).toBe(true);
});
