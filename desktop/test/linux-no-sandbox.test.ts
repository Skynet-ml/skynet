import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, expect, it, vi } from "vitest";

/** Runs the real `src/main/index.ts` as a packaged Linux app without its sandbox. Electron is a fake. */
const fake = vi.hoisted(() => ({ root: "", steps: [] as string[] }));

vi.mock("electron", () => {
  const anything: unknown = new Proxy(() => undefined, {
    get: (_target, name) => (name === "then" || name === Symbol.toPrimitive ? undefined : anything),
    apply: () => anything,
  });
  const over = (own: Record<string, unknown>) => new Proxy(own, { get: (target, name) => (name in target ? target[name as string] : anything) });
  return {
    app: over({
      isPackaged: true,
      getPath: () => fake.root,
      getVersion: () => "0.0.0",
      commandLine: over({ hasSwitch: (name: string) => name === "no-sandbox" }),
      requestSingleInstanceLock: () => (fake.steps.push("lock"), true),
      whenReady: async () => undefined,
      exit: (code: number) => fake.steps.push(`exit ${code}`),
    }),
    BrowserWindow: class {
      constructor() {
        fake.steps.push("window");
      }
    },
    ClipboardItem: class {},
    dialog: over({ showErrorBox: () => fake.steps.push("message") }),
    ...Object.fromEntries(
      ["autoUpdater", "clipboard", "desktopCapturer", "globalShortcut", "ipcMain", "Menu", "nativeImage", "nativeTheme", "net", "Notification", "powerMonitor", "powerSaveBlocker", "protocol", "safeStorage", "screen", "session", "shell", "systemPreferences", "Tray", "WebContentsView", "webContents"].map((name) => [name, anything]),
    ),
  };
});

const realPlatform = process.platform;
afterAll(() => {
  Object.defineProperty(process, "platform", { value: realPlatform });
  vi.unstubAllEnvs();
  fs.rmSync(fake.root, { recursive: true, force: true });
});

it("the Linux app without a sandbox shows the message and exits, and never starts", async () => {
  Object.defineProperty(process, "platform", { value: "linux" });
  fake.root = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-no-sandbox-"));
  Object.defineProperty(process, "resourcesPath", { value: fake.root, configurable: true });
  vi.stubEnv("SKYNET_DESKTOP_DATA_DIR", path.join(fake.root, "data"));
  vi.stubEnv("SKYNET_DESKTOP_DEV", undefined);
  await import("../src/main/index");
  await vi.waitFor(() => expect(fake.steps).toContain("exit 0"));
  expect(fake.steps).toEqual(["message", "exit 0"]);
  await vi.waitFor(() => expect(fs.readFileSync(path.join(fake.root, "data", "logs", "desktop.log"), "utf8")).toContain("cannot use its sandbox"));
});
