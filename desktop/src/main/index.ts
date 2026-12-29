import fs from "node:fs";
import path from "node:path";
import { app, autoUpdater, BrowserWindow, clipboard, ClipboardItem, dialog, ipcMain, Menu, nativeImage, nativeTheme, powerMonitor, powerSaveBlocker, safeStorage, screen, session, shell, systemPreferences, Tray, type IpcMainInvokeEvent } from "electron";
import { appScheme, appWindowUrl, type ConnectorsCallback, HOSTED_APP_ORIGINS, hostedAppOrigin, hostedDocsUrl, useAppScheme } from "./app-url";
import { type AppLink, appUserModelId, receiveAppLinks, relaunchArgs } from "./deep-link";
import { clearCopiedFiles, fileClipboardData, handleCopyIpc } from "./copy-file";
import { createFolderIn, isAppPageSender, openPickedFile, pickSettingsPath, rememberPickedFolder, revealPickedFolder } from "./folders";
import { setupUsercontent } from "./usercontent";
import { setupAgentBrowser } from "./agent-browser-electron";
import { setupAgentComputer } from "./agent-computer-electron";
import { type EmailResult, HostedLinkClient, type SignInProvider, type LinkCheck, parseEmailVerify, watchLink } from "./hosted-link";
import { parseTheme, pickTheme, type Theme, titleBarOptions, titleBarOverlay } from "./theme";
import { childPath, containerBin, probeDocker, searchDirs, type DockerStatus } from "./cli-detect";
import { bundledContainerBin, ensureRuntime, removeSandboxes, type RuntimeCtx } from "./container-runtime";
import { allocatePorts, canBind, type PortPlan } from "./ports";
import { installPiLauncher, piEnv } from "./pi";
import { installSandboxLauncher } from "./sandbox-runtime";
import { buildLogReport } from "./log-report";
import { holdQuitUntilStopped, stopServices } from "./quit";
import {
  BACKUP_DIR,
  databaseUrl,
  MigrationNoticeError,
  OneTryChoice,
  pgSocketDir,
  setShuttingDown,
  settleFirstInstall,
  startPostgresWithMigration,
  stopPostgres,
  usePostgresNames,
  type CopyChoice,
} from "./postgres";
import { setupMicrophone } from "./microphone";
import { NativePostgres, postgresBinDir, runPostgresProgram, windowsProcessInfo } from "./postgres-native";
import { executableName, installedNames, isWindows } from "./platform";
import { cliFolders, dataFolder, runtimeFolder } from "./platform/paths";
import { killTree, pythonCommand } from "./platform/process-control";
import { watchWindowUse } from "./remote-focus";
import { ensureSandboxImage, ImageMissingError, sandboxImageDir } from "./sandbox-image";
import { type ConsentBackend, createConsent, readRemoteControl } from "./remote-consent";
import { PhoneApproval } from "./phone-approval";
import { createTray, PhoneBackground, trayIcon, trayTexts } from "./phone-background";
import { endTurnsWithPage, handlePowerIpc, KeepAwake, REMOTE_POWER_FILE, RemoteTurns } from "./remote-power";
import { ensurePrivateDir, loadDevSecrets, loadOrCreateSecrets, WEB_SECRETS_FILE, writeStackSecrets } from "./secrets";
import { finishSteps, loadStepTimes, newTimeline, saveStepTimes, startStep, type Timeline } from "./step-timing";
import { queuesRecheck, rerunStep } from "../shared/timeline";
import { clearPids, psStartOf, recordPid, sweepOrphans } from "./stack-pids";
import { buildChildEnv, isLoadedEnvFile, loginShellPath } from "./shell-env";
import {
  computeOnboardingState,
  httpStatus,
  killActiveCommands,
  ManagedProcess,
  runCommand,
  waitFor,
  type OnboardingState,
} from "./supervisor";
import {
  handleUpdateIpc,
  onUpdateProgress,
  onUpdateStatus,
  readStamp,
  removeUpdateDownload,
  openMenuOnAlt,
  startUpdater,
} from "./updater";
import { closeAbout, readBuildInfo, showAbout } from "./about";

const dataDir = dataFolder(app.getPath("userData"));
const runtimeDir = runtimeFolder(dataDir);
const logsDir = path.join(dataDir, "logs");
const localStateDir = path.join(dataDir, "local");
const copiedFilesDir = path.join(dataDir, "copied-files");
ensurePrivateDir(dataDir);
// Before the secrets step creates secrets.json, which would make a failed first start look like an earlier (Docker) install.
// Windows never had a Docker install.
if (!isWindows()) settleFirstInstall(dataDir);
fs.mkdirSync(logsDir, { recursive: true });
fs.mkdirSync(localStateDir, { recursive: true });
const desktopLog = fs.createWriteStream(path.join(logsDir, "desktop.log"), { flags: "a" });

function log(line: string): void {
  desktopLog.write(`${new Date().toISOString()} ${line}\n`);
}

/** Bundled stack: inside the .app when packaged, `desktop/stage` in development. */
const resourcesDir = app.isPackaged ? process.resourcesPath : path.join(__dirname, "..", "..", "stage");
// The staging build (Skynet Staging) runs side by side with Skynet: its own data folder (from its own
// productName), its own Postgres container and volume in the shared container system, and its own
// skynet-staging:// URL scheme (SKY-1303).
const buildStamp = readStamp(resourcesDir);
usePostgresNames(buildStamp?.trim().toLowerCase() === "staging");
useAppScheme(buildStamp);
if (isWindows()) app.setAppUserModelId(appUserModelId());
const uvBin = path.join(resourcesDir, "uv", executableName("uv"));

if (process.env.SKYNET_DESKTOP_THEME === "light" || process.env.SKYNET_DESKTOP_THEME === "dark") {
  nativeTheme.themeSource = process.env.SKYNET_DESKTOP_THEME;
}

// The web app picks its language from Accept-Language, which Chromium takes
// from its own locale (the system language). A forced language must change that
// locale, or the web app stays in the system language.
if (process.env.SKYNET_DESKTOP_LANG === "en" || process.env.SKYNET_DESKTOP_LANG === "he") {
  app.commandLine.appendSwitch("lang", process.env.SKYNET_DESKTOP_LANG);
}

let win: BrowserWindow | null = null;
let state: OnboardingState = { kind: "checking", runtime: null };
let busy = false;
let recheckQueued = false;
// The finished startup timeline. It stays on the state while the stack runs, so a later screen does not show the steps as not started.
let stackTimeline: Timeline | null = null;
let quitting = false;
const launchesInQuit: (readonly string[])[] = [];
let runtimeCtx: RuntimeCtx | null = null;
// Docker is only for the one-time copy of the database of earlier versions.
let dockerStatus: DockerStatus = { path: null, running: false, error: null };
const copyChoice = new OneTryChoice();
let api: ManagedProcess | null = null;
let frontend: ManagedProcess | null = null;
let usercontentHost: ManagedProcess | null = null;
let postgresStarted = false;
// Only on Windows, where Postgres is a normal program and not a container.
let nativePostgres: NativePostgres | null = null;
let frontendUrl: string | null = null;
// The hosted app for this build; replaced from the stamp when the stack starts.
let hostedOrigin: string = HOSTED_APP_ORIGINS.production;
let sweptOrphans = false;
let sweptSandboxes = false;
let hostedLink: HostedLinkClient | null = null;
// Only this process and the backend know the key of the phone control dialogs.
let consentBackend: ConsentBackend | null = null;
const keepAwake = new KeepAwake(
  { start: (type) => powerSaveBlocker.start(type), stop: (id) => powerSaveBlocker.stop(id) },
  path.join(dataDir, REMOTE_POWER_FILE),
);
const readPhoneControl = async () => consentBackend && readRemoteControl(consentBackend);
const remoteTurns = new RemoteTurns(readPhoneControl, keepAwake);
const dockIcon = () => path.join(__dirname, "..", "icons", currentTheme() === "dark" ? "dock-dark.png" : "dock-light.png");
const phoneBackground = new PhoneBackground({
  window: () => win,
  read: readPhoneControl,
  showTray: async (actions) => {
    const texts = trayTexts(await appLocale(), app.name);
    return createTray({ Tray, Menu }, trayIcon(nativeImage, dockIcon()), texts, actions);
  },
  onHide: closeAbout,
  quit: () => app.quit(),
  log,
});
const phoneApproval = new PhoneApproval({
  link: () => hostedLink,
  read: readPhoneControl,
  openBrowser: (url) => shell.openExternal(url),
  onApproved: phoneControlChanged,
  log,
});
/** Phone control or the backend changed, or the computer woke up. */
function phoneControlChanged(): void {
  remoteTurns.poke();
  void phoneBackground.refresh();
}
let stopLinkWatch: (() => void) | null = null;
let signInUrl: string | null = null;
let finishingSignIn = false;
let reconnectTimer: NodeJS.Timeout | null = null;
let checkingLink = false;
const RECONNECT_MS = 10_000;
// Changes when the app opens or loses the link, so a check that started before can see it is stale.
let linkEpoch = 0;

// Setup screens are small; the window grows for the web app. The onboarding
// page reports its content height, so each setup screen has no empty space.
const SETUP_SIZE = { width: 600, height: 120 };
const SETUP_MAX_HEIGHT = 720;
let setupHeight = SETUP_SIZE.height;

const APP_SIZE = { width: 1440, height: 900, minWidth: 960, minHeight: 640 };

// Signed out, the window shows a full page as the Claude app does, not a setup
// card. The page asks for its height: the welcome step is shorter than the sign-in step.
const SIGN_IN_SIZE = { width: 600, height: 590, minHeight: 300 };
const RESIZE_MS = 280;
let resizeTimer: NodeJS.Timeout | null = null;

function stopResize(): void {
  if (resizeTimer) clearInterval(resizeTimer);
  resizeTimer = null;
}

/** Ease the content height to `target` around the window's own middle. */
function animateHeight(target: number): void {
  stopResize();
  if (!win) return;
  const start = win.getContentBounds();
  if (start.height === target) return;
  const startedAt = Date.now();
  const duration = systemPreferences.getAnimationSettings().prefersReducedMotion ? 0 : RESIZE_MS;
  const frame = () => {
    if (!win || win.isDestroyed()) return stopResize();
    const t = duration ? Math.min(1, (Date.now() - startedAt) / duration) : 1;
    const height = Math.round(start.height + (target - start.height) * (1 - (1 - t) ** 4));
    // A programmatic move skips the macOS on-screen constraint, so growing must not pass the work area.
    const area = screen.getDisplayMatching(start).workArea;
    const centered = Math.round(start.y - (height - start.height) / 2);
    const y = Math.max(area.y, Math.min(centered, area.y + area.height - height));
    win.setContentBounds({ x: start.x, y, width: start.width, height });
    if (t === 1) stopResize();
  };
  resizeTimer = setInterval(frame, 16);
}

/**
 * The window shows the sign-in screen. The first hosted check at startup is
 * "waiting" too, but it keeps the startup timeline; a browser sign-in that
 * the user started (signInUrl) keeps the sign-in screen.
 */
const onSignInScreen = () => state.kind === "sign_in" && (state.signIn !== "waiting" || signInUrl !== null);

function setState(next: OnboardingState): void {
  const wasSignIn = onSignInScreen();
  state = next;
  if (onSignInScreen() && !wasSignIn) useSignInSize();
  // openApp sizes the window for the web app itself.
  else if (wasSignIn && !onSignInScreen() && next.kind !== "ready") useSetupSize();
  log(`state ${next.kind}${next.step ? ` (${next.step})` : ""}${next.error ? `: ${next.error}` : ""}`);
  win?.webContents.send("onboarding:state", state);
  // Each other state is a screen on which the start stopped, and a hidden window would not show it.
  if (!["checking", "starting", "sign_in", "ready"].includes(next.kind)) phoneBackground.stackFailed();
}

function useSetupSize(): void {
  if (!win) return;
  stopResize();
  win.setMinimumSize(SETUP_SIZE.width, SETUP_SIZE.height);
  win.setContentSize(SETUP_SIZE.width, setupHeight);
  win.setResizable(false);
  win.setMaximizable(false);
  win.setFullScreenable(false);
  win.center();
}

function useSignInSize(): void {
  if (!win) return;
  stopResize();
  // Coming from setup the window already has this width: the page eases the height.
  const fromSetup = win.getContentBounds().width === SIGN_IN_SIZE.width;
  if (!fromSetup) win.setContentSize(SIGN_IN_SIZE.width, SIGN_IN_SIZE.height);
  win.setMinimumSize(SIGN_IN_SIZE.width, SETUP_SIZE.height);
  win.setResizable(false);
  win.setMaximizable(false);
  win.setFullScreenable(false);
  if (!fromSetup) win.center();
}

/**
 * Grow the window to fill the screen before the web app loads. The startup page
 * fades out first, so it never stretches, and the app's own opening animation
 * starts at the final size.
 */
async function expandToApp(): Promise<void> {
  if (!win || win.isDestroyed()) return;
  const reduce = systemPreferences.getAnimationSettings().prefersReducedMotion;
  const contents = win.webContents;
  await contents.insertCSS("body { opacity: 0 !important; transition: opacity 160ms ease-out; }").catch(() => undefined);
  if (!reduce) await new Promise((resolve) => setTimeout(resolve, 160));
  if (!win || win.isDestroyed()) return;
  useAppSize();
  if (!win.isFullScreen()) win.setBounds(screen.getDisplayMatching(win.getBounds()).workArea, !reduce);
  // After the move: a minimum above the startup size would jump the window first.
  win.setMinimumSize(APP_SIZE.minWidth, APP_SIZE.minHeight);
}

function useAppSize(): void {
  if (!win) return;
  stopResize();
  win.setResizable(true);
  win.setMaximizable(true);
  win.setFullScreenable(true);
}

/**
 * The theme the web app reports from its own setting. The setup page reports
 * none, so the system appearance decides there. nativeTheme.themeSource stays
 * untouched: it would change prefers-color-scheme and break the web app's
 * "system" mode.
 */
let reportedTheme: Theme | null = null;

const currentTheme = () => pickTheme(reportedTheme, nativeTheme.shouldUseDarkColors);

// Matches --bg in onboarding.css and the web app, so no light flash shows in dark mode.
const windowBackground = () => (currentTheme() === "dark" ? "#1d1b1b" : "#ffffff");

/**
 * The Helper binary runs Node without a Dock icon (its bundle sets LSUIElement);
 * the main binary in Node mode still shows up as a second app in the Dock.
 */
function nodeBinary(): string {
  const name = path.basename(process.execPath);
  const helper = path.join(path.dirname(process.execPath), "..", "Frameworks", `${name} Helper.app`, "Contents", "MacOS", `${name} Helper`);
  return fs.existsSync(helper) ? helper : process.execPath;
}

/** The Dock icon follows the app theme; the .icns in Finder stays light. */
function applyTheme(): void {
  app.dock?.setIcon(dockIcon());
  win?.setBackgroundColor(windowBackground());
  if (isWindows()) win?.setTitleBarOverlay(titleBarOverlay(currentTheme()));
}

/** `npm run dev`: reload the onboarding page or relaunch on a rebuild of out/. */
function watchOwnBuild(): void {
  const outDir = path.join(__dirname, "..");
  let timer: NodeJS.Timeout | null = null;
  const debounce = (fn: () => void) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(fn, 200);
  };
  fs.watch(path.join(outDir, "renderer"), () =>
    debounce(() => {
      if (win?.webContents.getURL().startsWith("file:")) win.webContents.reload();
    }),
  );
  for (const dir of ["main", "preload"]) {
    fs.watch(path.join(outDir, dir), () =>
      debounce(() => {
        log("dev: rebuilt, relaunching");
        app.relaunch();
        app.quit();
      }),
    );
  }
}

/** Set the state first: the window size follows it, and getURL() still has the old page. */
function showOnboarding(next?: OnboardingState): void {
  if (next) setState(next);
  reportedTheme = null;
  applyTheme();
  useSetupSize();
  void win?.loadFile(path.join(__dirname, "..", "renderer", "index.html"));
}

/**
 * Copy the bundled backend and frontend into Application Support once per
 * bundle. uv writes build metadata next to pyproject.toml and Next writes its
 * cache under .next, and neither may write inside the signed .app.
 */
function stageRuntime(): { backendDir: string; frontendDir: string; bundleId: string } {
  const bundleId = fs.readFileSync(path.join(resourcesDir, "bundle-id.txt"), "utf8").trim();
  const runtimeRoot = path.join(runtimeDir, "runtime");
  const target = path.join(runtimeRoot, bundleId);
  const marker = path.join(target, ".complete");
  if (!fs.existsSync(marker)) {
    fs.rmSync(target, { recursive: true, force: true });
    fs.mkdirSync(target, { recursive: true });
    fs.cpSync(path.join(resourcesDir, "backend"), path.join(target, "backend"), { recursive: true });
    fs.cpSync(path.join(resourcesDir, "frontend"), path.join(target, "frontend"), { recursive: true, verbatimSymlinks: true });
    fs.writeFileSync(marker, bundleId);
  }
  for (const old of fs.readdirSync(runtimeRoot)) {
    if (old !== bundleId) fs.rmSync(path.join(runtimeRoot, old), { recursive: true, force: true });
  }
  return { backendDir: path.join(target, "backend"), frontendDir: path.join(target, "frontend"), bundleId };
}

async function check(): Promise<void> {
  if (busy) return;
  // The copy_ask answer counts for this try only, also when the try stops before the postgres step.
  const choice = copyChoice.take();
  busy = true;
  try {
    if (!sweptOrphans) {
      // Before stopStack, which deletes the pid file. Ports held by a crashed session are freed before allocatePorts.
      sweptOrphans = true;
      await sweepOrphans(dataDir, {
        startOf: psStartOf,
        kill: killTree,
        sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
        log,
      });
    }
    await stopStack();
    recheckQueued = false;
    setState({ kind: "checking", runtime: null });
    const login = await loginShellPath();
    // Python packages come from Git, and a Windows computer can have none. The user's own Git stays first.
    const loginPath = isWindows() ? `${childPath(login.path)}${path.delimiter}${path.join(resourcesDir, "git", "cmd")}` : childPath(login.path);
    if (isWindows()) {
      // Only a run needs Docker, so the app opens without it. The API checks Docker when a run starts.
      const next = computeOnboardingState({ runtime: null });
      setState(next);
      await startStack(next, loginPath, choice);
      return;
    }
    const env = buildChildEnv(process.env, { PATH: loginPath });
    const dirs = searchDirs(login.path);
    const bin = containerBin(bundledContainerBin(resourcesDir));
    const [runtime, docker] = await Promise.all([
      ensureRuntime(bin, process.getSystemVersion(), env),
      probeDocker(dirs, env),
    ]);
    if (runtime.error) log(`container runtime: ${runtime.error}`);
    dockerStatus = docker;
    const next = computeOnboardingState({ runtime });
    setState(next);
    if (next.kind !== "starting") return;
    runtimeCtx = { bin: runtime.path as string, env, log };
    if (!sweptSandboxes) {
      // Job VMs from a crashed session are not removed by its quit path.
      sweptSandboxes = true;
      await removeSandboxes(runtimeCtx);
    }
    await startStack(next, loginPath, choice);
  } catch (err) {
    if (quitting) return;
    const message = err instanceof Error ? err.message : String(err);
    const kind = err instanceof ImageMissingError ? "image_missing" : err instanceof MigrationNoticeError ? err.kind : "error";
    setState({ ...state, kind, error: message, backupDir: path.join(dataDir, BACKUP_DIR) });
    await stopStack();
  } finally {
    busy = false;
    if (recheckQueued) {
      recheckQueued = false;
      if (!quitting) void check();
    }
  }
}

async function startStack(base: OnboardingState, loginPath: string, choice: CopyChoice | null): Promise<void> {
  let timeline: Timeline = newTimeline(loadStepTimes(dataDir));
  if (isWindows()) timeline = { ...timeline, steps: timeline.steps.filter((s) => s.name !== "sandbox") };
  const step = (name: string) => {
    // A quit during first-launch setup must not start the next service after shutdown ran.
    if (quitting) throw new Error("Skynet is quitting");
    timeline = startStep(timeline, name, Date.now());
    setState({ ...base, kind: "starting", step: name, timeline });
  };

  step("secrets");
  const { secrets, created, replacedLegacy } = loadOrCreateSecrets(dataDir, isWindows() ? safeStorage : null);
  log(created ? "created new local secrets" : "reused local secrets");
  if (replacedLegacy) log("replaced the keychain-encrypted secrets.bin; Postgres gets the new password");
  const ports: PortPlan = await allocatePorts();
  log(`ports api=${ports.api} frontend=${ports.frontend}`);

  step("runtime");
  const staged = stageRuntime();
  const stampFile = path.join(staged.backendDir, "core", "hosted_target.txt");
  // `npm run dev` runs the checkout's backend and frontend with reload on save,
  // so a change shows in the app without a new bundle:stack.
  const sourceMode = process.env.SKYNET_DESKTOP_DEV === "1" && !app.isPackaged;
  const repoRoot = path.join(__dirname, "..", "..", "..");
  const backendDir = sourceMode ? path.join(repoRoot, "backend") : staged.backendDir;
  const frontendDir = sourceMode ? path.join(repoRoot, "frontend") : staged.frontendDir;
  if (sourceMode) {
    // The staged copy drops .env files on purpose. The checkout's would load
    // into the API and next dev, with other vault keys, providers and cookies
    // than the installed app that shares this data folder.
    const envFiles = [backendDir, frontendDir].flatMap((dir) =>
      fs.readdirSync(dir).filter(isLoadedEnvFile).map((name) => path.join(dir, name)),
    );
    if (envFiles.length > 0) throw new Error(`Dev mode does not run with ${envFiles.join(", ")}. Run it from a checkout without them.`);
    log(`source mode: ${repoRoot}`);
  }
  const stamp = fs.existsSync(stampFile) ? fs.readFileSync(stampFile, "utf8") : null;
  hostedOrigin = hostedAppOrigin(stamp);
  log(`hosted app ${hostedOrigin}`);

  step("postgres");
  let dbUrl: string;
  // The backend finds the user's own CLIs itself, so no CLI path goes to it.
  let sandboxEnv: Record<string, string>;
  if (isWindows()) {
    nativePostgres = new NativePostgres(
      {
        binDir: postgresBinDir(resourcesDir, app.isPackaged, process.env),
        env: buildChildEnv(process.env, { PATH: loginPath }),
        logFile: path.join(logsDir, "postgres.log"),
        run: runPostgresProgram,
        processInfo: windowsProcessInfo,
        log,
      },
      // Not the roaming profile: Windows could copy the database there while the server changes it.
      runtimeDir,
    );
    dbUrl = await nativePostgres.start(secrets.pgPassword);
    sandboxEnv = { APP_LOCAL_SANDBOX_PROVIDER: "docker", APP_LOCAL_SANDBOX_IMAGE_DIR: sandboxImageDir(resourcesDir) };
  } else {
    const ctx = runtimeCtx as RuntimeCtx;
    const socketDir = pgSocketDir(dataDir);
    ensurePrivateDir(socketDir);
    postgresStarted = true;
    await startPostgresWithMigration(ctx, { status: dockerStatus, env: ctx.env }, dataDir, socketDir, secrets.pgPassword, choice);
    dbUrl = databaseUrl(secrets.pgPassword, socketDir);

    step("sandbox");
    const sandboxImage = await ensureSandboxImage(ctx, sandboxImageDir(resourcesDir), path.join(logsDir, "sandbox-build.log"));
    sandboxEnv = { APP_LOCAL_SANDBOX_PROVIDER: "apple_container", APP_CONTAINER_BIN: ctx.bin, APP_LOCAL_SANDBOX_IMAGE: sandboxImage };
  }

  const feOrigin = `http://127.0.0.1:${ports.frontend}`;
  const apiOrigin = `http://127.0.0.1:${ports.api}`;
  agentBrowserBlocked = [feOrigin, apiOrigin];
  const sessionSecrets = { BACKEND_AUTH_SECRET: secrets.backendAuthSecret, AUTH_SECRET: secrets.authSecret };
  const secretsFile = writeStackSecrets(runtimeDir, {
    REMOTE_DB_URL: dbUrl,
    ...sessionSecrets,
    REMOTE_CONSENT_SECRET: secrets.remoteConsentSecret,
    ...(sourceMode ? loadDevSecrets(dataDir) : {}),
  });
  const webSecretsFile = writeStackSecrets(runtimeDir, sessionSecrets, WEB_SECRETS_FILE);
  const piBin = installPiLauncher(resourcesDir, path.join(dataDir, "bin"), nodeBinary());
  log(piBin ? `bundled pi ${piBin}` : "no bundled pi; the API looks up pi on PATH");
  const sandboxBin = installSandboxLauncher(resourcesDir, path.join(dataDir, "bin"), nodeBinary());
  log(sandboxBin ? `bundled sandbox runtime ${sandboxBin}` : "no bundled sandbox runtime; sandboxed commands are refused");
  const uvEnv = buildChildEnv(process.env, {
    ...piEnv(piBin, loginPath),
    APP_SANDBOX_RUNTIME: sandboxBin ?? undefined,
    UV_PROJECT_ENVIRONMENT: path.join(runtimeDir, "venv"),
    UV_NO_PROGRESS: "1",
    // The version of the server image and CI. Without it uv takes the newest Python, and some packages have no build for it.
    UV_PYTHON: "3.12",
    PYTHONPYCACHEPREFIX: path.join(runtimeDir, "pycache"),
    APP_LOCAL_MODE: "1",
    // The checkout has no stamp of its own, so in dev mode the API gets the
    // same hosted target as the desktop.
    ...(sourceMode ? { APP_HOSTED_TARGET: stamp?.trim().toLowerCase() === "staging" ? "staging" : "production" } : {}),
    API_HOST: "127.0.0.1",
    API_PORT: String(ports.api),
    // The backend reads API_PORT first and falls back to PORT. buildChildEnv
    // drops an inherited PORT, and this pins it to the same port, so the two
    // never disagree.
    PORT: String(ports.api),
    WORKER_ENABLED: "true",
    APP_SECRETS_FILE: secretsFile,
    ALLOWED_ORIGINS: feOrigin,
    // The MCP OAuth authorize step sends the browser to this origin's
    // /mcp/authorize consent page, so outside agents connect as on the web.
    APP_PUBLIC_URL: feOrigin,
    APP_LOCAL_STATE_DIR: localStateDir,
    // A paired phone shows it, and says which side must update.
    APP_DESKTOP_VERSION: app.getVersion(),
    ...sandboxEnv,
  });

  step("python");
  const migrateLog = fs.createWriteStream(path.join(logsDir, "migrate.log"), { flags: "a" });
  try {
    const sync = await runCommand(uvBin, ["sync", "--frozen"], { env: uvEnv, cwd: backendDir, timeoutMs: 45 * 60_000, log: migrateLog });
    if (sync.code !== 0) throw new Error(`uv sync failed; see ${path.join(logsDir, "migrate.log")}`);
    step("migrations");
    const migrate = await runCommand(uvBin, ["run", "--frozen", "alembic", "upgrade", "head"], {
      env: uvEnv,
      cwd: backendDir,
      timeoutMs: 10 * 60_000,
      log: migrateLog,
    });
    if (migrate.code !== 0) throw new Error(`Database migrations failed; see ${path.join(logsDir, "migrate.log")}`);
  } finally {
    migrateLog.end();
  }

  step("api");
  const apiArgs = sourceMode
    ? // A reload drops every open chat stream, so test edits must not trigger one.
      ["run", "--frozen", "uvicorn", "main:app", "--reload", "--reload-exclude", "tests/*", "--reload-exclude", "test_*.py", "--host", "127.0.0.1", "--port", String(ports.api)]
    : ["run", "--frozen", ...pythonCommand("main.py")];
  api = new ManagedProcess("api", uvBin, apiArgs, {
    env: uvEnv,
    cwd: backendDir,
    logFile: path.join(logsDir, "api.log"),
  });
  api.start();
  recordStarted("api", api.pid);
  const apiProc = api;
  await waitFor("The API", async () => (await httpStatus(`${apiOrigin}/health`)) === 200, {
    timeoutMs: 180_000,
    alive: () => !apiProc.exited,
  });

  step("frontend");
  const feArgs = sourceMode
    ? [path.join(frontendDir, "node_modules", "next", "dist", "bin", "next"), "dev", "-p", String(ports.frontend), "-H", "127.0.0.1"]
    : ["server.js"];
  frontend = new ManagedProcess("frontend", nodeBinary(), feArgs, {
    env: buildChildEnv(process.env, {
      PATH: loginPath,
      ELECTRON_RUN_AS_NODE: "1",
      NODE_ENV: sourceMode ? "development" : "production",
      // next dev forks its server and reads the heap size only from NODE_OPTIONS.
      NODE_OPTIONS: sourceMode ? "--max-old-space-size=8192" : undefined,
      PORT: String(ports.frontend),
      HOSTNAME: "127.0.0.1",
      APP_LOCAL_MODE: "1",
      API_URL: apiOrigin,
      APP_SECRETS_FILE: webSecretsFile,
      AUTH_URL: feOrigin,
      APP_HOSTED_APP_URL: hostedOrigin,
      // The web app names this app's scheme when it starts a connector sign-in.
      APP_URL_SCHEME: appScheme(),
    }),
    cwd: frontendDir,
    logFile: path.join(logsDir, "frontend.log"),
  });
  frontend.start();
  recordStarted("frontend", frontend.pid);
  // Charts load from the sandbox host page. A packaged build uses the hosted
  // domain; dev mode has no NEXT_PUBLIC_USERCONTENT_BASE, so the web app points
  // at the local host page server, which nothing else starts.
  if (sourceMode && (await canBind(3100, "127.0.0.1"))) {
    usercontentHost = new ManagedProcess("usercontent", nodeBinary(), [path.join(repoRoot, "usercontent", "serve.mjs"), "3100"], {
      env: buildChildEnv(process.env, { PATH: loginPath, ELECTRON_RUN_AS_NODE: "1" }),
      cwd: repoRoot,
      logFile: path.join(logsDir, "usercontent.log"),
    });
    usercontentHost.start();
    recordStarted("usercontent", usercontentHost.pid);
  }
  const feProc = frontend;
  await waitFor("The web app", async () => (await httpStatus(`${feOrigin}/api/auth/session`)) === 200, {
    timeoutMs: 120_000,
    alive: () => !feProc.exited,
  });

  if (quitting) return;
  stackTimeline = finishSteps(timeline, Date.now());
  try {
    saveStepTimes(dataDir, stackTimeline);
  } catch (err) {
    log(`could not save step times: ${err instanceof Error ? err.message : String(err)}`);
  }
  frontendUrl = feOrigin;
  // Every step is done now: a failure after this point must not show under the last one.
  setState({ ...state, timeline: stackTimeline });
  watchForCrash(apiProc, "The API", "api");
  watchForCrash(feProc, "The web app", "frontend");

  // The app opens only for a Mac linked to a Skynet account. Hosted confirms
  // the link, because the local link row can outlive a revoked link (SKY-329).
  hostedLink = new HostedLinkClient(apiOrigin, secrets.backendAuthSecret);
  consentBackend = { origin: apiOrigin, authSecret: secrets.backendAuthSecret, consentSecret: secrets.remoteConsentSecret };
  phoneControlChanged();
  await hostedLink.ensureLocalUser();
  let result: LinkCheck = "unreachable";
  try {
    result = await hostedLink.verified();
  } catch (err) {
    log(`account status check failed: ${err instanceof Error ? err.message : String(err)}`);
  }
  // The crash watcher can show the error step while the check waits; keep it.
  if (quitting || state.kind !== "starting") return;
  setState({ ...base, kind: "sign_in", signIn: "waiting", timeline: stackTimeline ?? undefined });
  await applyLinkCheck(result);
}

/**
 * Act on a link check while the window shows the sign-in step. The Mac app
 * works only with hosted: when hosted does not answer, the window stays
 * blocked and the check runs again until hosted answers.
 */
async function applyLinkCheck(result: LinkCheck): Promise<void> {
  if (quitting || state.kind !== "sign_in") return;
  if (result === "linked") return openApp();
  if (result === "signed_out") {
    // As in the Claude app, a signed-out window shows only the sign-in step.
    // The browser opens when the user asks for it, not on its own.
    return setState({ ...state, signIn: "signed_out", error: undefined });
  }
  if (result === "failed") {
    // Hosted answered but did not confirm the link: "Try again" starts a new
    // sign-in, and the timer below still clears a short hosted error.
    log("hosted did not confirm the account link; the app stays blocked");
    setState({ ...state, signIn: "failed", error: undefined });
  } else {
    log("hosted does not answer; the app stays blocked until it does");
    setState({ ...state, signIn: "unreachable", error: undefined });
  }
  scheduleRecheck();
}

function scheduleRecheck(): void {
  stopReconnect();
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    void recheckLink();
  }, RECONNECT_MS);
}

function stopReconnect(): void {
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = null;
}

/** The window is blocked because hosted did not answer or did not confirm the link. */
function blockedOnHosted(): boolean {
  return state.kind === "sign_in" && (state.signIn === "unreachable" || state.signIn === "failed");
}

/** Check the link again while the window is blocked on hosted. */
async function recheckLink(): Promise<void> {
  if (quitting || !blockedOnHosted() || !hostedLink) return;
  // A check that still runs can belong to an old step and be dropped, so a
  // tick that meets it waits for the next tick instead of ending the retries.
  if (checkingLink) return scheduleRecheck();
  stopReconnect();
  checkingLink = true;
  const epoch = linkEpoch;
  let result: LinkCheck = "unreachable";
  try {
    result = await hostedLink.verified();
  } catch (err) {
    log(`account status check failed: ${err instanceof Error ? err.message : String(err)}`);
  } finally {
    checkingLink = false;
  }
  // stopStack, a sign-in callback or a later link loss can change the step while the check runs.
  if (!blockedOnHosted() || !hostedLink || epoch !== linkEpoch) return;
  await applyLinkCheck(result);
}

async function openApp(): Promise<void> {
  linkEpoch += 1;
  signInUrl = null;
  stopReconnect();
  if (quitting || !frontendUrl || (state.kind !== "starting" && state.kind !== "sign_in")) return;
  const epoch = linkEpoch;
  await expandToApp();
  // A link change or a crash during the expansion owns the window now.
  if (quitting || epoch !== linkEpoch || !frontendUrl || (state.kind !== "starting" && state.kind !== "sign_in")) return;
  setState({ ...state, kind: "ready", url: frontendUrl, signIn: undefined });
  stopLinkWatch?.();
  const client = hostedLink;
  // Each check asks hosted, so the app is blocked within one interval when
  // hosted revokes the link or stops answering.
  if (client) stopLinkWatch = watchLink(() => client.verified(), (result) => void linkLost(result));
  // The app opens on the chat, as Claude Code and Codex do.
  await loadAppUrl(new URL("/chat", frontendUrl).toString());
}

/**
 * The link is gone or hosted does not answer while the app runs: block the
 * window with the sign-in step. Local processes, such as running sandbox
 * jobs, keep running.
 */
async function linkLost(result: Exclude<LinkCheck, "linked">): Promise<void> {
  if (quitting || state.kind !== "ready") return;
  linkEpoch += 1;
  // A sign-out from the web app comes while the watcher still runs.
  stopLinkWatch?.();
  stopLinkWatch = null;
  if (result === "signed_out") log("the account link is gone; asking for a sign-in again");
  showOnboarding({ ...state, kind: "sign_in", url: undefined, signIn: "waiting", error: undefined });
  await applyLinkCheck(result);
}

/**
 * Open the hosted sign-in (skynetml.com) in the default browser. The page
 * links the account and opens <scheme>://link/callback, which brings the result
 * back to handleAppLink. Without a hosted link (or on an error) the onboarding
 * card offers a retry.
 */
async function signIn(provider?: SignInProvider): Promise<void> {
  if (state.kind !== "sign_in" || !hostedLink) return;
  // "Try again" on the unreachable step first asks hosted again; a Mac that is
  // still linked then opens without a new sign-in.
  if (state.signIn === "unreachable" && !provider) return recheckLink();
  // A new sign-in replaces the timed check and drops a check that still runs;
  // a second start() would open a second browser tab.
  stopReconnect();
  linkEpoch += 1;
  let result;
  try {
    result = await hostedLink.start(provider);
  } catch (err) {
    log(`sign-in start failed: ${err instanceof Error ? err.message : String(err)}`);
    if (state.kind === "sign_in") setState({ ...state, signIn: "failed", error: undefined });
    return;
  }
  if (state.kind !== "sign_in") return;
  if (!result.ok) {
    log(`sign-in start failed (${result.reason}): ${result.detail}`);
    setState({ ...state, signIn: result.reason, error: result.detail || undefined });
    return;
  }
  signInUrl = result.url;
  setState({ ...state, signIn: "waiting", error: undefined });
  await openSignInPage();
}

async function openSignInPage(): Promise<void> {
  if (!signInUrl) return;
  try {
    await shell.openExternal(signInUrl);
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    log(`could not open the browser: ${detail}`);
    // Without an error text the card shows its own message, and not the system's.
    if (state.kind === "sign_in") setState({ ...state, signIn: "failed", error: undefined });
  }
}

/** True when the window shows the local web app (not the onboarding page). */
function showsWebApp(): boolean {
  const current = win?.webContents.getURL();
  return !!current && frontendUrl !== null && appWindowUrl(current, frontendUrl) === current;
}

/**
 * The last connector result that the web app did not get yet. A cold start
 * shows the onboarding page first, so the result waits for the web app.
 */
let pendingConnectorsChange: Omit<ConnectorsCallback, "kind"> | null = null;

function sendConnectorsChanged(): void {
  if (!pendingConnectorsChange || !showsWebApp()) return;
  win?.webContents.send("connectors:changed", pendingConnectorsChange);
  pendingConnectorsChange = null;
}

/**
 * The browser opened a URL of this app's scheme: finish the account link, show the
 * window, or tell the web app that a connector sign-in ended.
 */
async function handleAppLink(link: AppLink): Promise<void> {
  if (link.kind === "connectors-callback") {
    log(`connector sign-in ended: ${link.status}`);
    pendingConnectorsChange = { status: link.status, connection: link.connection, handle: link.handle, error: link.error };
    return sendConnectorsChanged();
  }
  if (link.kind === "open") {
    // skynet://open only asks to show the window. No Skynet page sends it
    // since the local callback page went away (SKY-1193); a typed URL still works.
    // A sign-in started in the web app ends on that page, not on
    // skynet://link/callback, so the sign-in step checks the link here.
    // A slow check must not open the app after a later link loss.
    const epoch = linkEpoch;
    if (state.kind === "sign_in" && hostedLink && !finishingSignIn && (await hostedLink.verified().catch(() => "unreachable")) === "linked" && epoch === linkEpoch) {
      await openApp();
    }
    return;
  }
  if (state.kind === "ready" && (await phoneApproval.take(link))) return;
  if (state.kind !== "sign_in" || state.signIn !== "waiting" || !hostedLink || finishingSignIn) {
    return log(`ignored a sign-in callback (state ${state.kind})`);
  }
  // Only the browser tab this sign-in opened may end it; a stale or forged
  // callback would otherwise leave "waiting" and drop the real one.
  if (!signInUrl || link.state !== new URL(signInUrl).searchParams.get("state")) {
    return log("ignored a sign-in callback for another sign-in");
  }
  if (link.kind === "denied") {
    log("sign-in declined in the browser");
    return setState({ ...state, signIn: "declined", error: undefined });
  }
  if (link.kind === "error") {
    log(`sign-in failed in the browser: ${link.error}`);
    return setState({ ...state, signIn: "failed", error: undefined });
  }
  finishingSignIn = true;
  try {
    const result = await hostedLink.finish(link.code, link.state);
    if (result.ok) return void (await openApp());
    log(`sign-in finish failed: ${result.detail}`);
    if (state.kind === "sign_in") setState({ ...state, signIn: result.reason, error: result.reason === "failed" ? result.detail : undefined });
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    log(`sign-in finish failed: ${detail}`);
    if (state.kind === "sign_in") setState({ ...state, signIn: "failed", error: undefined });
  } finally {
    finishingSignIn = false;
  }
}

function watchForCrash(proc: ManagedProcess, label: string, step: string): void {
  const timer = setInterval(() => {
    // "starting" too: startStack checks the account after it starts the watchers.
    if (quitting || (state.kind !== "starting" && state.kind !== "ready" && state.kind !== "sign_in")) return clearInterval(timer);
    if (!proc.exited) return;
    clearInterval(timer);
    frontendUrl = null;
    // The renderer puts the error under the first running step, so the crashed step runs again here.
    const timeline = stackTimeline && rerunStep(stackTimeline, step, Date.now());
    showOnboarding({ ...state, kind: "error", timeline: timeline ?? state.timeline, error: `${label} stopped unexpectedly (exit ${proc.exitCode}). See ${logsDir}.` });
  }, 1_000);
}

async function recordStarted(role: string, pid: number | undefined): Promise<void> {
  const started = pid ? await psStartOf(pid) : null;
  // stopStack can run during the wait, and it clears the pid file.
  if (!pid || !started || ![api, frontend, usercontentHost].some((proc) => proc?.pid === pid && !proc.exited)) return;
  try {
    recordPid(dataDir, { role, pgid: pid, started });
  } catch (err) {
    log(`could not record the ${role} process: ${err instanceof Error ? err.message : String(err)}`);
  }
}

// The web server keeps no state, so it gets a short grace period. On Windows it cannot see the stop request.
const FRONTEND_STOP_GRACE_MS = isWindows() ? 0 : 2_000;

/** Stop the web server and the API, then Postgres and the sandbox VMs. The container system keeps running. */
async function stopStack(): Promise<void> {
  killActiveCommands();
  stopLinkWatch?.();
  stopLinkWatch = null;
  stopReconnect();
  hostedLink = null;
  consentBackend = null;
  phoneControlChanged();
  signInUrl = null;
  const fe = frontend;
  const be = api;
  const host = usercontentHost;
  usercontentHost = null;
  const ctx = postgresStarted ? runtimeCtx : null;
  const native = nativePostgres;
  nativePostgres = null;
  frontend = null;
  api = null;
  frontendUrl = null;
  await stopServices({
    frontend: async () => {
      await Promise.all([fe?.stop(FRONTEND_STOP_GRACE_MS), host?.stop(FRONTEND_STOP_GRACE_MS)]);
    },
    api: async () => be?.stop(),
    postgres: async () => {
      if (ctx) await stopPostgres(ctx);
      // A server that stays is stopped by the next start, so the quit goes on.
      await native?.stop().catch((err: unknown) => log(`could not stop Postgres: ${err instanceof Error ? err.message : String(err)}`));
    },
    sandboxes: async () => {
      if (ctx) await removeSandboxes(ctx);
    },
  });
  postgresStarted = false;
  clearPids(dataDir);
}

/**
 * Close the window and hide the Dock icon at once. Closing the window also
 * ends its open requests, so the web server does not wait for them to stop.
 */
function hideForQuit(): void {
  phoneBackground.end();
  for (const w of BrowserWindow.getAllWindows()) {
    // The main window takes the About window with it, and a second destroy() throws.
    if (!w.isDestroyed()) w.destroy();
  }
  win = null;
  app.dock?.hide();
}

function isAllowedUrl(target: string): boolean {
  if (target.startsWith("file://")) return true;
  return frontendUrl !== null && appWindowUrl(target, frontendUrl) !== null;
}

function guardNavigation(event: Electron.Event, url: string): void {
  if (url.startsWith("file://")) return;
  const docsUrl = frontendUrl === null ? null : hostedDocsUrl(url, frontendUrl, hostedOrigin);
  if (docsUrl !== null) {
    event.preventDefault();
    void shell.openExternal(docsUrl);
    return;
  }
  const appUrl = frontendUrl === null ? null : appWindowUrl(url, frontendUrl);
  if (appUrl === url) return;
  event.preventDefault();
  if (appUrl !== null) {
    loadAppUrl(appUrl).catch((err) => log(`app page load failed: ${err instanceof Error ? err.message : String(err)}`));
  } else if (/^https?:\/\//.test(url)) void shell.openExternal(url);
}

/**
 * Load a page in the app window. guardNavigation can stop a redirect of this
 * load and start its own; Electron then rejects this load with ERR_ABORTED,
 * which is not a failure.
 */
async function loadAppUrl(url: string): Promise<void> {
  try {
    await win?.loadURL(url);
  } catch (err) {
    if ((err as { code?: string }).code !== "ERR_ABORTED") throw err;
  }
}

// The agent browser may not open the app's own web app or API.
let agentBrowserBlocked: string[] = [];
let stopAgentBrowser: (() => Promise<void>) | null = null;
let stopAgentComputer: (() => Promise<void>) | null = null;

function createWindow(): void {
  win = new BrowserWindow({
    ...SETUP_SIZE,
    useContentSize: true,
    resizable: false,
    maximizable: false,
    fullscreenable: false,
    show: false,
    title: "Skynet",
    // No native title bar: the window buttons sit inside the page, and the
    // page marks its own drag regions.
    ...titleBarOptions(currentTheme()),
    trafficLightPosition: { x: 18, y: 20 },
    backgroundColor: windowBackground(),
    webPreferences: {
      preload: path.join(__dirname, "..", "preload", "index.js"),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      // Charts run in a <webview>; setupUsercontent decides which ones attach.
      webviewTag: true,
    },
  });
  if (isWindows()) openMenuOnAlt(win);
  win.once("ready-to-show", () => win?.show());
  // Full screen hides the traffic lights, so the page needs no room for them.
  const sendInset = () => win?.webContents.send("titlebar:inset", process.platform === "darwin" && !win.isFullScreen());
  win.webContents.on("dom-ready", sendInset);
  win.webContents.on("did-finish-load", sendConnectorsChanged);
  endTurnsWithPage(win.webContents, keepAwake);
  // The page from a cross-origin load, or a window that comes back from the
  // browser, does not get the keyboard by itself: arrows would do nothing until a click.
  win.webContents.on("did-finish-load", () => {
    if (win?.isFocused()) win.webContents.focus();
  });
  win.on("focus", () => win?.webContents.focus());
  watchWindowUse(win, localStateDir, log);
  win.on("enter-full-screen", sendInset);
  win.on("leave-full-screen", sendInset);
  win.webContents.setWindowOpenHandler(({ url }) => {
    const docsUrl = frontendUrl === null ? null : hostedDocsUrl(url, frontendUrl, hostedOrigin);
    if (docsUrl !== null) {
      void shell.openExternal(docsUrl);
    } else if (/^https?:\/\//.test(url) && !isAllowedUrl(url)) void shell.openExternal(url);
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", guardNavigation);
  // Frames (for example the sandboxed iframe of model-written HTML) keep their own redirects.
  win.webContents.on("will-redirect", (event) => {
    if (event.isMainFrame) guardNavigation(event, event.url);
  });
  win.on("close", (event) => phoneBackground.onClose(event));
  // Windows ends the session: the app must not hold it with a window that only hides.
  win.on("session-end", () => phoneBackground.end());
  win.on("closed", () => {
    win = null;
    // An open About window would keep the app running without its main window.
    closeAbout();
  });
  showOnboarding();
}

ipcMain.handle("onboarding:get-state", () => state);
ipcMain.handle("onboarding:recheck", () => {
  // A failed check stays busy while it stops the stack. The retry runs after that.
  if (!busy) void check();
  // A check that still starts the stack answers this click itself; a queued one would restart it.
  else if (queuesRecheck(state.kind)) recheckQueued = true;
});
ipcMain.handle("onboarding:copy-choice", (_event, choice: unknown) => {
  if (copyChoice.offer(state.kind, busy, choice)) void check();
});
ipcMain.handle("onboarding:fit", (_event, height: unknown) => {
  if (typeof height !== "number" || !Number.isFinite(height)) return;
  // openApp sends "ready" to this page before loadURL replaces it; a fit from that
  // last render would shrink the app window back to the setup size.
  if (state.kind === "ready" || !win?.webContents.getURL().startsWith("file:")) return;
  if (onSignInScreen()) return animateHeight(Math.min(SIGN_IN_SIZE.height, Math.max(SIGN_IN_SIZE.minHeight, Math.ceil(height))));
  const before = win.getBounds();
  // A programmatic move or resize skips the macOS on-screen constrain, so keep the
  // window inside the work area (below the menu bar, above the Dock). The page
  // scrolls when its content is taller than the window.
  const area = screen.getDisplayMatching(before).workArea;
  const frame = before.height - win.getContentBounds().height;
  const next = Math.min(SETUP_MAX_HEIGHT, area.height - frame, Math.max(SETUP_SIZE.height, Math.ceil(height)));
  if (next === setupHeight) return;
  setupHeight = next;
  // Grow or shrink around the window's own middle instead of centering it again,
  // so a window the user dragged aside stays where they put it.
  win.setContentSize(SETUP_SIZE.width, setupHeight);
  const after = win.getBounds();
  const centered = Math.round(before.y - (after.height - before.height) / 2);
  const y = Math.max(area.y, Math.min(centered, area.y + area.height - after.height));
  win.setPosition(before.x, y);
});
ipcMain.handle("onboarding:open-logs", () => shell.openPath(logsDir));
// The main process reads the logs and writes the clipboard, so the page never
// gets file access and the report is masked before it leaves the app.
ipcMain.handle("onboarding:copy-logs", () => {
  clipboard.writeText(
    buildLogReport({
      logsDir,
      version: app.getVersion(),
      platform: `${process.platform} ${process.getSystemVersion()} ${process.arch}`,
      step: state.step,
      error: state.error ?? state.runtime?.error ?? undefined,
    }),
  );
});
ipcMain.handle("onboarding:sign-in", (_event, provider: unknown) => {
  void signIn(provider === "google" || provider === "github" ? provider : undefined);
});
ipcMain.handle("onboarding:email-start", async (event, email: unknown): Promise<EmailResult> => {
  if (!fromOnboardingPage(event) || state.kind !== "sign_in" || !hostedLink) return { ok: false, code: "desktop.not_ready" };
  if (typeof email !== "string" || email.length > 320) return { ok: false, code: "accounts.invalid_email" };
  return hostedLink.emailStart(email);
});
ipcMain.handle("onboarding:email-verify", async (event, input: unknown): Promise<EmailResult> => {
  if (!fromOnboardingPage(event) || state.kind !== "sign_in" || !hostedLink || finishingSignIn) {
    return { ok: false, code: "desktop.not_ready" };
  }
  const verify = parseEmailVerify(input);
  if (!verify) return { ok: false, code: "desktop.invalid_code" };
  // The same guard as the skynet:// finish: one sign-in ends at a time.
  finishingSignIn = true;
  try {
    const result = await hostedLink.emailVerify(verify);
    if (result.ok) await openApp();
    return result;
  } finally {
    finishingSignIn = false;
  }
});
ipcMain.on("theme:changed", (event, value: unknown) => {
  const theme = parseTheme(value);
  if (event.sender !== win?.webContents || !theme || theme === reportedTheme) return;
  reportedTheme = theme;
  applyTheme();
});

/** True when a call comes from the bundled onboarding page in the main frame of the app window. */
function fromOnboardingPage(event: IpcMainInvokeEvent): boolean {
  const frame = event.senderFrame;
  return win !== null && event.sender === win.webContents && frame === event.sender.mainFrame && frame.url.startsWith("file:");
}

/** True when a folder call comes from the local web app page in the app window. */
function fromAppPage(event: Pick<IpcMainInvokeEvent, "sender" | "senderFrame">): boolean {
  const frame = event.senderFrame;
  return isAppPageSender(
    {
      fromAppWindow: win !== null && event.sender === win.webContents,
      fromMainFrame: frame !== null && frame === event.sender.mainFrame,
      frameUrl: frame?.url,
    },
    frontendUrl,
  );
}

// The web app's "Log out" removes the link. Block the window at once instead
// of after the next link check, so the app is not usable while signed out.
ipcMain.handle("account:signed-out", async (event) => {
  if (!fromAppPage(event) || !hostedLink) return;
  const linked = await hostedLink.linked().catch(() => true);
  if (!linked) await linkLost("signed_out");
});
// Only whether each binary exists, so the sign-in can say the user has the CLI. Nothing runs and no login is read.
ipcMain.handle("clis:on-host", (event) => {
  if (!fromAppPage(event)) return [];
  const dirs = cliFolders(app.getPath("home"));
  const binaries = { claude: "claude", codex: "codex", antigravity: "agy" };
  return Object.entries(binaries)
    .filter(([, binary]) => installedNames(binary).some((name) => dirs.some((dir) => fs.existsSync(path.join(dir, name)))))
    .map(([cli]) => cli);
});
handleUpdateIpc(ipcMain, fromAppPage);
onUpdateProgress((progress) => {
  if (showsWebApp()) win?.webContents.send("updates:progress", progress);
});
onUpdateStatus((status) => {
  if (showsWebApp()) win?.webContents.send("updates:status", status);
});
/** The language of the web app: its saved choice, or Chromium's language, which the web app uses with no choice. */
async function appLocale(): Promise<string> {
  const saved = win && frontendUrl ? await win.webContents.session.cookies.get({ url: frontendUrl, name: "app_locale" }) : [];
  return saved[0]?.value || app.getLocale();
}
const confirmRemoteChange = createConsent({
  backend: () => consentBackend,
  language: async () => ((await appLocale()).toLowerCase().startsWith("he") ? "he" : "en"),
  show: (options) => {
    // On a Mac the dialog is a part of the window, so nobody would see it on a hidden one.
    phoneBackground.open();
    return win ? dialog.showMessageBox(win, options) : Promise.reject(new Error("the window is closed"));
  },
  log,
  onTurnOn: () => void phoneApproval.ask(),
});
// The button of the settings for an approval that is missing.
ipcMain.handle("remote:approve", (event) => fromAppPage(event) && phoneApproval.ask());
// The page sends only the id of the change. The main process reads the change from the backend.
ipcMain.handle("remote:confirm", async (event, id: unknown) => {
  if (!fromAppPage(event)) return "failed";
  const result = await confirmRemoteChange(id);
  if (result === "confirmed") phoneControlChanged();
  return result;
});
handlePowerIpc(ipcMain, fromAppPage, keepAwake, remoteTurns, app);
ipcMain.handle("folders:pick", async (event) => {
  if (!win || !fromAppPage(event)) return null;
  const result = await dialog.showOpenDialog(win, { properties: ["openDirectory", "createDirectory"] });
  return rememberPickedFolder(localStateDir, result.canceled ? null : (result.filePaths[0] ?? null));
});
ipcMain.handle("paths:pick", (event, kind: unknown) => {
  const parent = win;
  if (!parent) return null;
  return pickSettingsPath(fromAppPage(event), kind, (options) => dialog.showOpenDialog(parent, options));
});
ipcMain.handle("folders:create", (event, name: unknown) => {
  if (!fromAppPage(event)) return null;
  return rememberPickedFolder(localStateDir, createFolderIn(path.join(app.getPath("documents"), "Skynet"), name));
});
// A file link in a chat bound to a picked folder. A runnable file only shows in Finder.
ipcMain.handle("files:open", (event, folder: unknown, file: unknown, reveal: unknown) => {
  if (!fromAppPage(event)) return false;
  return openPickedFile(localStateDir, folder, file, reveal, shell);
});
// "Copy file" on a chat file link.
const stopCopies = handleCopyIpc(ipcMain, fromAppPage, {
  stateDir: localStateDir,
  dir: copiedFilesDir,
  copy: (file) => clipboard.write([new ClipboardItem(fileClipboardData(file))]),
});
// A chat's "Open in > Finder": only a folder the user picked opens.
ipcMain.handle("folders:reveal", (event, folder: unknown) => {
  if (!fromAppPage(event)) return false;
  return revealPickedFolder(localStateDir, folder, shell);
});

/**
 * Make this app the handler of its URL scheme (skynet://, or skynet-staging://
 * in the staging app). macOS takes the scheme from
 * CFBundleURLTypes in Info.plist (electron-builder.yml `protocols`; the dev
 * copy gets it in scripts/bundle-resources.mjs). In `electron .` the app path
 * is an argument, which the Windows and Linux handlers need.
 */
function registerAppScheme(): void {
  const ok = process.defaultApp && process.argv[1]
    ? app.setAsDefaultProtocolClient(appScheme(), process.execPath, [path.resolve(process.argv[1])])
    : app.setAsDefaultProtocolClient(appScheme());
  log(`${appScheme()}:// handler ${ok ? "registered" : "not registered"}`);
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  // Registered before ready: macOS sends the URL of a cold launch early.
  receiveAppLinks({
    app,
    appWindow: () => {
      phoneBackground.open();
      return win;
    },
    onLink: (link) => void handleAppLink(link),
    onSecondLaunch: (secondArgv) => {
      // The window is already gone while the stack stops. Open a new app after
      // the exit instead of dropping the launch.
      if (!quitting) return false;
      launchesInQuit.push(secondArgv);
      return true;
    },
    log,
  });
  app.whenReady().then(() => {
    log(`Skynet desktop ${app.getVersion()} starting`);
    registerAppScheme();
    powerMonitor.on("resume", phoneControlChanged);
    app.on("activate", () => phoneBackground.open());
    // An update closes the windows before the app hears that it quits. Windows has no such updates.
    if (!isWindows()) autoUpdater.on("before-quit-for-update", () => phoneBackground.end());
    clearCopiedFiles(copiedFilesDir);
    // Secure DNS first, the system resolver as fallback: some networks fail to
    // resolve the hosted sign-in page through the system resolver.
    app.configureHostResolver({ secureDnsMode: "automatic", secureDnsServers: ["https://cloudflare-dns.com/dns-query"] });
    setupUsercontent({
      appWindow: () => win?.webContents ?? null,
      isAppSender: fromAppPage,
      preload: path.join(__dirname, "..", "preload", "usercontent.js"),
      dev: !app.isPackaged,
    });
    setupAgentBrowser({
      appWindow: () => win,
      isAppSender: fromAppPage,
      localStateDir,
      blockedOrigins: () => agentBrowserBlocked,
      log,
    }).then(
      (stop) => (stopAgentBrowser = stop),
      (err: Error) => log(`agent browser did not start: ${err.message}`),
    );
    setupAgentComputer({ appWindow: () => win, isAppSender: fromAppPage, localStateDir, log }).then(
      (stop) => (stopAgentComputer = stop),
      (err: Error) => log(`computer use did not start: ${err.message}`),
    );
    if (process.platform === "darwin") {
      const access = {
        status: () => systemPreferences.getMediaAccessStatus("microphone"),
        ask: () => systemPreferences.askForMediaAccess("microphone"),
      };
      setupMicrophone(session.defaultSession, access, log);
    }
    createWindow();
    applyTheme();
    nativeTheme.on("updated", applyTheme);
    if (process.env.SKYNET_DESKTOP_DEV === "1" && !app.isPackaged) watchOwnBuild();
    win?.webContents.once("did-finish-load", () => void check());
    const build = readBuildInfo(path.join(resourcesDir, "bundle-id.txt"), app.getVersion());
    void startUpdater(log, resourcesDir, () => showAbout(build, `${hostedAppOrigin(buildStamp)}/docs`));
  });
  app.on("window-all-closed", () => app.quit());
  app.on(
    "before-quit",
    holdQuitUntilStopped(
      () => {
        quitting = true;
        setShuttingDown(true);
        void stopAgentBrowser?.().catch((err: Error) => log(`agent browser stop error: ${err.message}`));
        void stopAgentComputer?.().catch((err: Error) => log(`computer use stop error: ${err.message}`));
        removeUpdateDownload();
        const copiesStopped = stopCopies();
        const started = Date.now();
        stopStack()
          .catch((err: Error) => log(`shutdown error: ${err.message}`))
          .then(() => copiesStopped)
          .finally(() => {
            log(`stopped in ${Date.now() - started} ms`);
            desktopLog.end(() => {
              // As late as possible: a link can come after a launch without one.
              if (launchesInQuit.length > 0) {
                if (isWindows()) app.relaunch({ args: relaunchArgs(process.argv, launchesInQuit) });
                else app.relaunch();
              }
              app.exit(0);
            });
          });
      },
      hideForQuit,
    ),
  );
}
