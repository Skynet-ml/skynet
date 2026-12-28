import { EventEmitter } from "node:events";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { PassThrough } from "node:stream";
import { nativeTheme } from "electron";
import { afterAll, beforeAll, expect, it, vi } from "vitest";

/**
 * Runs the real `src/main/index.ts` as an installed Windows app, on every
 * system. Electron and each child process are fakes, and the only network is
 * 127.0.0.1. No real program starts.
 */
const fake = vi.hoisted(() => ({
  realPlatform: process.platform,
  root: "",
  /** Each program that the app starts, in order: its name and arguments. */
  programs: [] as { name: string; args: string[]; env: Record<string, string> }[],
  spawn: (_file: string, _args: string[], _opts: unknown): unknown => undefined,
  answer: (_file: string, _args: string[]): string => "",
  handlers: new Map<string, (...args: unknown[]) => unknown>(),
  appEvents: new Map<string, (...args: unknown[]) => unknown>(),
  pageLoaded: () => {},
  appUserModelId: "",
  windowOptions: {} as Record<string, unknown>,
  altMenus: 0,
  overlays: [] as { symbolColor: string }[],
  shown: 0,
  hidden: 0,
  trays: 0,
  windowEvents: new Map<string, (...args: unknown[]) => unknown>(),
  themeUpdated: () => {},
  relaunches: [] as unknown[],
  exited: () => {},
}));

vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  spawn: (file: string, args: string[], opts: unknown) => fake.spawn(file, args, opts),
  execFileSync: (file: string, args: string[]) => fake.answer(file, args),
  execFile: (file: string, args: string[], _opts: unknown, done: (err: Error | null, stdout: string, stderr: string) => void) =>
    done(null, fake.answer(file, args), ""),
}));

vi.mock("electron", () => {
  // Every property is a function that returns the same object. It is not a promise.
  const anything: unknown = new Proxy(() => undefined, {
    get: (_target, name) => (name === "then" || name === Symbol.toPrimitive ? undefined : anything),
    apply: () => anything,
  });
  const over = (own: Record<string, unknown>) => new Proxy(own, { get: (target, name) => (name in target ? target[name as string] : anything) });
  const webContents = over({
    once: (event: string, run: () => void) => {
      if (event === "did-finish-load") fake.pageLoaded = run;
    },
  });
  class BrowserWindow {
    static getAllWindows = () => [];
    constructor(options: Record<string, unknown>) {
      fake.windowOptions = options;
      return over({
        webContents,
        isDestroyed: () => false,
        isMinimized: () => false,
        isVisible: () => false,
        isFullScreen: () => false,
        on: (event: string, run: (...args: unknown[]) => unknown) => fake.windowEvents.set(event, run),
        show: () => fake.shown++,
        hide: () => fake.hidden++,
        setTitleBarOverlay: (overlay: { symbolColor: string }) => fake.overlays.push(overlay),
      }) as unknown as BrowserWindow;
    }
  }
  class Tray {
    constructor() {
      fake.trays++;
      // Not a promise: the app waits for a function that returns it.
      return over({ destroy: () => fake.trays--, then: undefined }) as unknown as Tray;
    }
  }
  return {
    Tray,
    Menu: anything,
    nativeImage: anything,
    app: over({
      name: "Skynet",
      isPackaged: true,
      dock: undefined,
      getPath: () => fake.root,
      getVersion: () => "0.0.0",
      setAppUserModelId: (id: string) => (fake.appUserModelId = id),
      requestSingleInstanceLock: () => true,
      whenReady: async () => undefined,
      on: (event: string, run: (...args: unknown[]) => unknown) => fake.appEvents.set(event, run),
      exit: () => fake.exited(),
      relaunch: (options: unknown) => fake.relaunches.push(options),
    }),
    BrowserWindow,
    ClipboardItem: class {},
    clipboard: anything,
    dialog: anything,
    ipcMain: over({ handle: (name: string, run: (...args: unknown[]) => unknown) => fake.handlers.set(name, run) }),
    nativeTheme: over({ shouldUseDarkColors: false, themeSource: "system", on: (_event: string, run: () => void) => (fake.themeUpdated = run) }),
    safeStorage: { encryptString: (text: string) => Buffer.from(text), decryptString: (data: Buffer) => data.toString() },
    powerMonitor: anything,
    screen: anything,
    session: anything,
    shell: anything,
    systemPreferences: anything,
  };
});
vi.mock("../src/main/platform/paths", async (original) => ({
  ...(await original<typeof import("../src/main/platform/paths")>()),
  runtimeFolder: () => path.join(fake.root, "local-profile"),
}));
vi.mock("../src/main/usercontent", () => ({ setupUsercontent: () => undefined }));
vi.mock("../src/main/agent-browser-electron", () => ({ setupAgentBrowser: async () => async () => undefined }));
vi.mock("../src/main/agent-computer-electron", () => ({ setupAgentComputer: async () => async () => undefined }));
vi.mock("../src/main/updater", () => ({
  handleUpdateIpc: () => undefined,
  onUpdateProgress: () => undefined,
  onUpdateStatus: () => undefined,
  openMenuOnAlt: () => fake.altMenus++,
  readStamp: () => null,
  removeUpdateDownload: () => undefined,
  startUpdater: async () => undefined,
}));

const TICKS_1970 = 621355968000000000n;
const servers: http.Server[] = [];
const children = new Map<number, FakeChild>();
let nextPid = 50_000;
let serverPid: number | null = null;
let serverStartedAt = 0;

class FakeChild extends EventEmitter {
  readonly pid = nextPid++;
  readonly stdin = new PassThrough();
  readonly stdout = new PassThrough();
  readonly stderr = new PassThrough();
  exitCode: number | null = null;
  constructor() {
    super();
    children.set(this.pid, this);
  }
  end(code: number): void {
    if (this.exitCode !== null) return;
    this.exitCode = code;
    children.delete(this.pid);
    this.emit("exit", code);
    this.emit("close", code);
  }
  kill(): boolean {
    this.end(1);
    return true;
  }
}

/** The Windows name of a program, also when a path of this system holds it. */
const nameOf = (file: string) => file.split(/[\\/]/).pop() as string;
const ran = (name: string, first?: string) => fake.programs.filter((p) => p.name === name && (!first || p.args[0] === first));

function serve(port: string, answers: Record<string, unknown>): void {
  const server = http.createServer((req, res) => {
    const answer = answers[req.url ?? ""];
    res.writeHead(answer === undefined ? 404 : 200, { "content-type": "application/json" }).end(JSON.stringify(answer ?? {}));
  });
  servers.push(server.listen(Number(port), "127.0.0.1"));
}

/** What each program does. An unknown program fails the start. */
function runProgram(child: FakeChild, name: string, args: string[], env: Record<string, string>): void {
  const dataDir = args[args.indexOf("-D") + 1];
  if (name === "initdb.exe") {
    fs.mkdirSync(dataDir);
    fs.writeFileSync(path.join(dataDir, "PG_VERSION"), "16\n");
    child.end(0);
  } else if (name === "pg_ctl.exe" && args[0] === "start") {
    serverPid = nextPid++;
    serverStartedAt = Date.now();
    fs.writeFileSync(path.join(dataDir, "postmaster.pid"), `${serverPid}\n${dataDir}\n${Math.floor(serverStartedAt / 1000)}\n`);
    child.end(0);
  } else if (name === "pg_ctl.exe" && args[0] === "stop") {
    serverPid = null;
    fs.rmSync(path.join(dataDir, "postmaster.pid"));
    child.end(0);
  } else if (name === "uv.exe" && (args[0] === "sync" || args.includes("alembic"))) {
    child.end(0);
  } else if (name === "uv.exe") {
    serve(env.API_PORT, { "/health": {}, "/auth/local/session": {}, "/local/hosted-link/status": { linked: false }, "/local/remote-control": { enabled: true, turn_running: false } });
    // The API stops when its input closes.
    child.stdin.on("finish", () => child.end(0));
  } else if (args[0] === "server.js") {
    serve(env.PORT, { "/api/auth/session": {} });
  } else {
    child.end(1);
  }
}

beforeAll(async () => {
  Object.defineProperty(process, "platform", { value: "win32" });
  fake.root = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-win-start-"));
  const resources = path.join(fake.root, "resources");
  for (const dir of ["backend", "frontend"]) fs.mkdirSync(path.join(resources, dir), { recursive: true });
  fs.writeFileSync(path.join(resources, "bundle-id.txt"), "test-bundle\n");
  Object.defineProperty(process, "resourcesPath", { value: resources, configurable: true });
  vi.stubEnv("SKYNET_DESKTOP_DATA_DIR", path.join(fake.root, "data"));
  vi.stubEnv("SKYNET_DESKTOP_DEV", undefined);

  fake.spawn = (file, args, opts) => {
    const { env } = opts as { env: Record<string, string> };
    const child = new FakeChild();
    fake.programs.push({ name: nameOf(file), args, env });
    setImmediate(() => runProgram(child, nameOf(file), args, env));
    return child;
  };
  fake.answer = (file, args) => {
    fake.programs.push({ name: nameOf(file), args, env: {} });
    if (nameOf(file) === "taskkill.exe") {
      children.get(Number(args[1]))?.end(1);
      return "";
    }
    if (nameOf(file) !== "powershell.exe") throw new Error(`unexpected program ${file}`);
    const asked = Number(/ProcessId=(\d+)/.exec(args.at(-1) as string)?.[1]);
    // The other question is the start time of the API and the web server; every answer is good.
    if (!asked) return "1";
    return asked === serverPid ? `${BigInt(serverStartedAt) * 10_000n + TICKS_1970} postgres.exe\r\n` : "none\r\n";
  };
  const argv = process.argv;
  process.argv = ["Skynet.exe", "--flag", "skynet://connectors/callback?status=failed"];
  await import("../src/main/index");
  process.argv = argv;
});

afterAll(() => {
  Object.defineProperty(process, "platform", { value: fake.realPlatform });
  vi.unstubAllEnvs();
  for (const server of servers) server.close();
  fs.rmSync(fake.root, { recursive: true, force: true, maxRetries: 5 });
});

const currentState = () => fake.handlers.get("onboarding:get-state")?.() as { kind: string; error?: string; timeline?: { steps: { name: string }[] } };

it("the Windows app sets its id, title bar and Alt menu, and reads the link of a cold start and of a second launch", async () => {
  await vi.waitFor(() => expect(fake.altMenus).toBe(1));
  expect(fake.appUserModelId).toBe("com.skynetml.desktop");
  expect(fake.windowOptions).toMatchObject({ titleBarStyle: "hidden", titleBarOverlay: { symbolColor: "#1d1b1b", height: 40 } });
  const ended = () => fs.readFileSync(path.join(fake.root, "data", "logs", "desktop.log"), "utf8").split("connector sign-in ended: failed").length - 1;
  await vi.waitFor(() => expect(ended()).toBe(1));
  fake.appEvents.get("second-instance")?.({}, ["Skynet.exe", "--flag", "skynet://connectors/callback?status=failed"]);
  await vi.waitFor(() => expect(ended()).toBe(2));
  // The window did not send ready-to-show yet, so an empty window must not show.
  expect(fake.shown).toBe(0);
});

it("the Windows app draws its window buttons in the color of a new theme", async () => {
  await vi.waitFor(() => expect(fake.overlays.at(-1)).toMatchObject({ symbolColor: "#1d1b1b" }));
  Object.assign(nativeTheme, { shouldUseDarkColors: true });
  fake.themeUpdated();
  Object.assign(nativeTheme, { shouldUseDarkColors: false });
  expect(fake.overlays.at(-1)).toMatchObject({ symbolColor: "#f5ecea" });
});

it("the Windows app opens with no Docker, and a quit stops its Postgres after the API", { timeout: 30_000 }, async () => {
  await vi.waitFor(() => expect(fake.appEvents.has("before-quit")).toBe(true));
  await new Promise((r) => setImmediate(r));
  fake.pageLoaded();
  await vi.waitFor(() => expect(["sign_in", "error"]).toContain(currentState().kind), { timeout: 20_000 });
  expect(currentState()).toMatchObject({ kind: "sign_in", signIn: "signed_out" });
  expect(currentState().timeline?.steps.map((s) => s.name)).not.toContain("sandbox");

  // The whole start uses only these programs, so nothing asked for Docker or a container runtime.
  expect([...new Set(fake.programs.map((p) => p.name))].sort()).toEqual(
    ["initdb.exe", "pg_ctl.exe", "powershell.exe", "uv.exe", nameOf(process.execPath)].sort(),
  );
  const api = ran("uv.exe", "run").at(-1);
  expect(api?.env).toMatchObject({
    APP_LOCAL_SANDBOX_PROVIDER: "docker",
    APP_LOCAL_SANDBOX_IMAGE_DIR: path.join(fake.root, "resources", "sandbox-image"),
  });
  // The included Git comes after every Git of the user, for the package install and for the API.
  for (const { env } of ran("uv.exe")) expect(env.PATH.endsWith(path.join(fake.root, "resources", "git", "cmd"))).toBe(true);
  expect(api?.env).not.toHaveProperty("APP_CONTAINER_BIN");
  expect(api?.env).not.toHaveProperty("APP_LOCAL_SANDBOX_IMAGE");
  const stack = JSON.parse(fs.readFileSync(api?.env.APP_SECRETS_FILE as string, "utf8")) as { REMOTE_DB_URL: string };
  expect(stack.REMOTE_DB_URL).toMatch(/^postgresql:\/\/skynet:[^@]+@127\.0\.0\.1:481\d\d\/postgres$/);

  // The database is in the local profile, not in the roaming one.
  expect(fs.existsSync(path.join(fake.root, "local-profile", "postgres", "PG_VERSION"))).toBe(true);
  expect(fs.existsSync(path.join(fake.root, "data", "postgres"))).toBe(false);

  // Phone control is on, so a closed window only hides, and the app goes on in the tray.
  const close = () => {
    const event = { preventDefault: vi.fn() };
    fake.windowEvents.get("close")?.(event);
    return event.preventDefault.mock.calls.length > 0;
  };
  await vi.waitFor(() => expect(close()).toBe(true));
  await vi.waitFor(() => expect([fake.hidden, fake.trays]).toEqual([1, 1]));

  // The processes stop by themselves: the window comes back with the error, and no tray says "on" any more.
  const shown = fake.shown;
  for (const child of children.values()) child.end(1);
  await vi.waitFor(() => expect(currentState().kind).toBe("error"), { timeout: 5_000 });
  expect([fake.shown, fake.trays]).toEqual([shown + 1, 0]);
  expect(close()).toBe(false);

  let apiRanAtStop: boolean | null = null;
  const before = fake.spawn;
  fake.spawn = (file, args, opts) => {
    if (args[0] === "stop") apiRanAtStop = children.size > 0;
    return before(file, args, opts);
  };
  const exited = new Promise<void>((r) => (fake.exited = r));
  fake.appEvents.get("before-quit")?.({ preventDefault: () => undefined });
  // A Quit really quits: the tray goes away, and no window holds the app.
  expect([fake.trays, close()]).toEqual([0, false]);
  const argv = process.argv;
  process.argv = ["Skynet.exe", "--flag", "skynet://connectors/callback?status=failed"];
  for (const link of [[], ["skynet://open"], []]) fake.appEvents.get("second-instance")?.({}, ["Skynet.exe", ...link]);
  await exited;
  process.argv = argv;
  expect(fake.relaunches).toEqual([{ args: ["--flag", "skynet://open"] }]);
  expect(ran("pg_ctl.exe", "stop")).toHaveLength(1);
  expect(apiRanAtStop).toBe(false);
  expect(serverPid).toBeNull();
});
