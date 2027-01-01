import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { type BackgroundServiceOptions, setupBackgroundService } from "../src/main/background-service";
import { loginUnit, unitCanStart } from "../src/main/background-unit-linux";

/** A fake `systemctl` on PATH. It keeps its calls, and the units that are enabled, in the folder of the test. */
const SYSTEMCTL = `#!/bin/sh
home=$(dirname "$0")
echo "$*" >> "$home/calls"
[ -e "$home/refuse" ] && { echo "Failed to connect to bus" >&2; exit 1; }
case "$2" in
  enable) touch "$home/enabled.$3" ;;
  disable) rm -f "$home/enabled.$3" ;;
  is-enabled) if [ -e "$home/enabled.$3" ]; then echo enabled; else echo disabled; exit 1; fi ;;
esac
`;

let home: string;
beforeEach(() => {
  home = fs.mkdtempSync(path.join(os.tmpdir(), "background-unit-"));
  fs.writeFileSync(path.join(home, "systemctl"), SYSTEMCTL, { mode: 0o755 });
  vi.stubEnv("PATH", `${home}:/usr/bin:/bin`);
});
afterEach(() => {
  vi.unstubAllEnvs();
  fs.rmSync(home, { recursive: true, force: true });
});

const UNIT = "com.example.app.background.service";
const calls = () => fs.readFileSync(path.join(home, "calls"), "utf8").trim().split("\n");

function start(change: Partial<BackgroundServiceOptions> = {}) {
  const handlers = new Map<string, (event: unknown, arg?: unknown) => Promise<unknown>>();
  const unitDir = path.join(home, "systemd", "user");
  const service = setupBackgroundService({
    ipcMain: { handle: (name: string, run: never) => handlers.set(name, run) },
    fromAppPage: () => true,
    platform: "linux",
    packaged: true,
    execPath: "/opt/Skynet/skynet",
    appId: "com.example.app",
    version: "1.2.3",
    homeDir: home,
    agentsDir: unitDir,
    windowsUser: "",
    logPath: path.join(home, "background.log"),
    updateReady: () => false,
    restart: () => {},
    log: () => {},
    ...change,
  } as unknown as BackgroundServiceOptions);
  return {
    service,
    file: path.join(unitDir, UNIT),
    state: () => handlers.get("background-service:state")!({}),
    act: (action: string) => handlers.get("background-service:act")!({}, action),
  };
}

it("turns the unit on for the next login, and never starts or stops the app that runs", async () => {
  const app = start();
  expect(await app.state()).toEqual({ status: "off" });
  expect(app.service.on()).toBe(false);
  expect(await app.act("install")).toEqual({ status: "running", version: "1.2.3", updateReady: false });
  expect(app.service.on()).toBe(true);
  expect(fs.readFileSync(app.file, "utf8")).toContain("ExecStart=/opt/Skynet/skynet --background-service\n");
  expect(calls()).toEqual(["--user daemon-reload", `--user enable ${UNIT}`, `--user is-enabled ${UNIT}`]);
  expect(await app.act("remove")).toEqual({ status: "off" });
  expect(fs.existsSync(app.file)).toBe(false);
  expect(calls().slice(3)).toEqual([`--user disable ${UNIT}`, "--user daemon-reload"]);
  expect(calls().join("\n")).not.toMatch(/--now|start|stop/);
});

it("needs a repair when systemd does not answer, and a quit then stops for real", async () => {
  const app = start();
  fs.writeFileSync(path.join(home, "refuse"), "");
  const broken = { status: "broken", logPath: path.join(home, "background.log") };
  expect(await app.act("install")).toEqual(broken);
  expect(app.service.on()).toBe(false);
  fs.rmSync(path.join(home, "refuse"));
  expect(await app.act("repair")).toMatchObject({ status: "running" });
  expect(app.service.on()).toBe(true);
});

it("keeps the unit when systemd does not turn it off", async () => {
  const app = start();
  await app.act("install");
  // `disable` fails, and the unit is still enabled.
  fs.writeFileSync(path.join(home, "systemctl"), '#!/bin/sh\n[ "$2" = is-enabled ] && { echo enabled; exit 0; }\nexit 1\n', { mode: 0o755 });
  await expect(app.act("remove")).rejects.toThrow("systemctl disable");
  expect(fs.existsSync(app.file)).toBe(true);
});

it("writes a path as systemd reads it", () => {
  const unit = loginUnit({ execPath: "/home/u/My Apps/100%.AppImage", flag: "--x", name: "app", logPath: "/home/u/50%/a b.log" });
  expect(unit).toContain('ExecStart="/home/u/My Apps/100%%.AppImage" --x\n');
  expect(unit).toContain("StandardOutput=append:/home/u/50%%/a b.log\n");
  expect(unit).toContain("WantedBy=graphical-session.target\n");
});

it("is not available for a path that systemd refuses, or for a copy that is not installed", async () => {
  expect(unitCanStart('/home/u/a"b')).toBe(false);
  expect(unitCanStart("/home/u/a b")).toBe(true);
  const unavailable = { status: "unavailable", reason: "unsupported" };
  expect(await start({ execPath: "/home/u/it's/Skynet.AppImage" }).state()).toEqual(unavailable);
  expect(await start({ packaged: false }).state()).toEqual(unavailable);
});
