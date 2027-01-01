import { execFile } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { type BackgroundServiceOptions, setupBackgroundService } from "../src/main/background-service";
import { afterExitArgs, loginUnit, runsInOwnUnit, unitCanStart } from "../src/main/background-unit-linux";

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

it("follows an AppImage that an update gave a new name, before the app asks whether it may start hidden", async () => {
  const [old, fresh, other] = ["Skynet 100%-1.2.3.AppImage", "Skynet 100%-1.2.4.AppImage", "Other.AppImage"].map((name) => path.join(home, name));
  for (const program of [old, fresh, other]) fs.writeFileSync(program, "");
  await start({ execPath: old }).act("install");
  // A second copy does not take the unit of a program that is still there.
  expect(await start({ execPath: other }).state()).toMatchObject({ status: "broken" });
  fs.rmSync(old);
  const app = start({ execPath: fresh });
  expect(app.service.on()).toBe(true);
  expect(fs.readFileSync(app.file, "utf8")).toContain(`ExecStart="${fresh.replace("%", "%%")}" --background-service\n`);
  await vi.waitFor(() => expect(calls().filter((call) => call === "--user daemon-reload")).toHaveLength(2));
  expect(await app.state()).toMatchObject({ status: "running" });
});

it("turns no unit on for a program that moved while the unit was off", async () => {
  const old = path.join(home, "old");
  fs.writeFileSync(old, "");
  const first = start({ execPath: old });
  await first.act("install");
  await first.act("remove");
  fs.rmSync(old);
  const app = start({ execPath: path.join(home, "new") });
  expect(await app.state()).toEqual({ status: "off" });
  expect(fs.existsSync(app.file)).toBe(false);
});

it("knows that systemd started this copy, and not a copy from the desktop or of another app", () => {
  const group = (unit: string) => `0::/user.slice/user-1000.slice/user@1000.service/app.slice/${unit}\n`;
  expect(runsInOwnUnit(group(UNIT), "com.example.app")).toBe(true);
  expect(runsInOwnUnit(`12:cpu:/\n1:name=systemd:/user.slice/app.slice/${UNIT}\n0::/\n`, "com.example.app")).toBe(true);
  expect(runsInOwnUnit(group("com.example.app.relaunch-12.service"), "com.example.app")).toBe(true);
  expect(runsInOwnUnit(group("com.example.app.staging.background.service"), "com.example.app")).toBe(false);
  expect(runsInOwnUnit(group("app-gnome-skynet-12.scope"), "com.example.app")).toBe(false);
  expect(runsInOwnUnit(group("gnome-terminal-server.service"), "com.example.app")).toBe(false);
});

it("starts the new copy from a unit of its own, which waits for the end of this one", async () => {
  const args = afterExitArgs({ appId: "com.example.app", pid: 4242, program: "/home/u/$HOME/App.AppImage", args: ["app://open?x=$y"] });
  const command = args.indexOf("/bin/sh");
  expect(args.slice(0, command)).toEqual(expect.arrayContaining(["--user", "--collect", "--unit=com.example.app.relaunch-4242", "--property=KillMode=mixed"]));
  // Without a description systemd writes the full command, with a link of the user, to the journal.
  expect(args.slice(0, command)).toContain("--description=Open com.example.app again");
  expect(args.slice(0, command).join(" ")).not.toContain("app://");
  // systemd reads `$$` as one `$`.
  expect(args.slice(command).join(" ").replaceAll("$$", "")).not.toContain("$");

  const waits = execFile("/bin/sleep", ["0.5"]);
  const out = path.join(home, "out");
  const real = afterExitArgs({ appId: "a", pid: waits.pid!, program: "/bin/sh", args: ["-c", 'echo "$1" > "$2"', "sh", "a $b", out] });
  const line = real.slice(real.indexOf("/bin/sh")).map((arg) => arg.replaceAll("$$", "$"));
  const ended = new Promise((resolve) => execFile(line[0], line.slice(1), resolve));
  await new Promise((resolve) => setTimeout(resolve, 200));
  expect(fs.existsSync(out)).toBe(false);
  await ended;
  expect(fs.readFileSync(out, "utf8")).toBe("a $b\n");
});
