/** Starts and stops one unmodified T3 server that belongs to this process. */
import { type ChildProcess, spawn } from "node:child_process";
import { createHmac, randomBytes } from "node:crypto";
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { delimiter, join } from "node:path";
import type { Readable, Writable } from "node:stream";
import { parseEnv } from "node:util";
import { connectConfig } from "./connect.ts";
import { powerReader, sendHostPower } from "./host-power.ts";
import { installOpProgram, ONE_PASSWORD_NAMES } from "./op-program.ts";
import { serverName } from "./mcp.ts";
import { installT3Program } from "./t3-program.ts";
import type { DesktopBackendBootstrap } from "./t3.ts";
import { HOME_WIDGETS_ON, type ChatToolServer } from "./types.ts";

/** T3 exit codes after which a restart cannot help. */
export const FATAL_EXIT_CODES: Record<number, string> = {
  76: "This T3 build cannot read the existing database.",
  77: "A managed policy on this computer refused the T3 server.",
  78: "Another T3 server already uses this base folder.",
};

export interface SidecarOptions {
  /** T3's `apps/server/dist/bin.mjs`, or the same file from an official release archive. */
  readonly entry: string;
  /** Skynet's own T3 folder. Never `~/.t3`. */
  readonly baseDir: string;
  /** Node >= 26.15 (or ^24.24). */
  readonly nodePath: string;
  /** The full environment of the server. The CLIs that T3 starts inherit it. */
  readonly env: Readonly<Record<string, string>>;
  readonly port?: number;
  /** Set: `bootstrapTokenOf` makes a new sign-in token from it at any time. Without it the one token ends after 24 hours. */
  readonly bootstrapSecret?: string;
  /** The address that T3 listens on. Default: only this computer. */
  readonly host?: string;
  /** Set: T3 asks Tailscale Serve for an HTTPS address on this port, and gives it back when it stops. */
  readonly tailscaleServePort?: number;
  readonly startTimeoutMs?: number;
  /** Written only when the base folder has no settings yet. */
  readonly initialSettings?: Readonly<Record<string, unknown>>;
  /** The new address and token of Skynet's tools, by chat. T3 continues a cut turn when it starts, so a later call is too late. */
  readonly toolServers?: Readonly<Record<string, ChatToolServer>>;
  /** Set: T3 shows its browser tabs in the desktop app, through `Sidecar.browser`. */
  readonly browserChannel?: boolean;
  /** The file where the desktop app on Windows and Linux writes the lock and the power of the computer. */
  readonly powerFile?: string;
  /** Command placed in front of Node, for example `sandbox-exec -f profile`. Tests use it. */
  readonly wrapper?: ReadonlyArray<string>;
}

export interface Sidecar {
  readonly httpBaseUrl: string;
  readonly port: number;
  readonly pid: number;
  /** Secret. Exchange it with `connect()`; valid for this server start only. */
  readonly bootstrapToken: string;
  readonly logPath: string;
  /** T3 reads events of the pages and writes commands for them. */
  readonly browser?: { readonly events: Writable; readonly commands: Readable };
  readonly exited: Promise<{ readonly code: number | null; readonly signal: NodeJS.Signals | null }>;
  stop(): Promise<void>;
}

/** T3's own token of now (`packages/shared/src/desktopBootstrapToken.ts`), which changes every 12 hours. */
export function bootstrapTokenOf(secret: string): string {
  return createHmac("sha256", secret).update(`t3-desktop-bootstrap:${Math.floor(Date.now() / 43_200_000)}`).digest("hex");
}

/** One earlier log stays, so the logs cannot fill the disk. */
const MOST_LOG_BYTES = 10 * 1024 * 1024;

/** Update checks, update installs and the model manifest download are off. */
export const QUIET_SETTINGS = { autoUpdateProviders: false, enableProviderUpdateChecks: false } as const;

export const QUIET_ENV = {
  T3CODE_TELEMETRY_ENABLED: "false",
  T3CODE_TELEMETRY_TIER: "off",
  T3CODE_OTEL_SDK_DISABLED: "true",
  DO_NOT_TRACK: "1",
} as const;

/**
 * A workflow file reads its functions from a global of the T3 server. Skynet's files call it `Skynet`; files made for T3
 * still say `T3`. T3 sets its global again at each load, so this reads it each time.
 */
const SKYNET_GLOBAL = `data:text/javascript,${encodeURIComponent('Object.defineProperty(globalThis,"Skynet",{configurable:true,get:()=>globalThis.T3})')}`;

/** With an address of the user in T3's settings, T3 exports there. Then no address from the shell may join it. */
function exportEnv(settingsPath: string, env: Readonly<Record<string, string>>): Record<string, string> {
  if (!hasTraceServer(settingsPath)) return { ...env, ...QUIET_ENV };
  const own = Object.entries(env).filter(([name]) => !/^(OTEL_|T3CODE_OTLP_|T3CODE_OTEL_)/i.test(name));
  return { ...Object.fromEntries(own), ...QUIET_ENV, T3CODE_OTEL_SDK_DISABLED: "false" };
}

function hasTraceServer(settingsPath: string): boolean {
  try {
    const { observability } = JSON.parse(readFileSync(settingsPath, "utf8")) as { observability?: Record<string, unknown> };
    return ["otlpTracesUrl", "otlpMetricsUrl", "otlpLogsUrl"].some((name) => {
      const url = observability?.[name];
      return typeof url === "string" && url.trim() !== "";
    });
  } catch {
    // T3 also starts with its defaults when it cannot read the file.
    return false;
  }
}

/** Like T3's own file for its background service. The user writes it. */
export const SERVICE_ENV_FILE = "service.env";

/** Never put a value of this file in a log or in an answer. */
export function readServiceEnv(baseDir: string): { readonly onePassword: Readonly<Record<string, string>>; readonly githubAppClientId: string | null } {
  let values: Record<string, string | undefined> = {};
  try {
    values = parseEnv(readFileSync(join(baseDir, SERVICE_ENV_FILE), "utf8").replace(/^\uFEFF/, ""));
  } catch {
    // Most users have no such file, and T3 must start without it.
  }
  const flag = /(?:^|,)\s*github_app_client_id=([\w.-]+)\s*(?:,|$)/.exec(values["T3CODE_FEATURE_FLAGS"] ?? "");
  return {
    onePassword: Object.fromEntries(ONE_PASSWORD_NAMES.flatMap((name) => (values[name] ? [[name, values[name]]] : []))),
    githubAppClientId: flag?.[1] ?? null,
  };
}

/** T3 hides these features without their flag. One wrong entry turns all of them off. */
export const featureFlags = (githubAppClientId: string | null): string =>
  ["secret_providers", ...(HOME_WIDGETS_ON ? ["home_widgets"] : []), ...(githubAppClientId ? [`github_app_client_id=${githubAppClientId}`] : [])].join(",");

/** What `t3 connect unlink` removes (`cloud/CliState.ts`, `clearPersistedCloudLink`), and the requests for a new link. The key of this computer stays. */
const STORED_LINK = [
  "cloud-cli-desired-link", "cloud-cli-link-requested", "cloud-host-request", "cloud-linked-user-id", "cloud-link-revoked", "cloud-relay-url", "cloud-relay-issuer",
  "cloud-relay-environment-credential", "cloud-mint-ed25519-public-key", "cloud-mint-key-manifest", "cloud-endpoint-runtime-config", "cloud-endpoint-confirmed-origin",
  "cloud-publish-agent-activity", "cloud-agent-activity-pending-removals", "cloud-hold-webhooks-while-offline",
];

/** With a stored link, T3 starts the tunnel and sends to the relay also when it has no address in its environment. An error here stops the start. */
function removeStoredLink(baseDir: string): void {
  for (const name of STORED_LINK) rmSync(join(baseDir, "userdata", "secrets", `${name}.bin`), { force: true });
}

/**
 * Puts Skynet's tools of now into T3's settings. T3 takes a value that stands in the file over its stored one
 * (`mcpServerSecrets.ts`, `materializeMcpServerSecrets`), and moves it to its secret store at its next save.
 */
function moveToolServers(settingsPath: string, toolServers: Readonly<Record<string, ChatToolServer>>): void {
  let settings: { mcpServers?: Record<string, { transport?: unknown } | undefined> };
  try {
    settings = JSON.parse(readFileSync(settingsPath, "utf8"));
  } catch {
    // T3 itself handles a file that it cannot read. Skynet registers the tools again before the next message.
    return;
  }
  let changed = false;
  for (const [chatId, { url, token }] of Object.entries(toolServers)) {
    const server = settings?.mcpServers?.[serverName(chatId)];
    if (!server?.transport) continue;
    server.transport = { type: "http", url, headers: [{ name: "Authorization", value: `Bearer ${token}`, sensitive: true }] };
    changed = true;
  }
  if (changed) writeSettings(settingsPath, settings);
}

function writeSettings(settingsPath: string, settings: unknown): void {
  const temporary = `${settingsPath}.${process.pid}`;
  writeFileSync(temporary, JSON.stringify(settings, null, 2), { mode: 0o600 });
  renameSync(temporary, settingsPath);
}

/** The server ended before it was ready. */
export class SidecarStartError extends Error {
  readonly code: number | null;
  constructor(message: string, code: number | null) {
    super(message);
    this.name = "SidecarStartError";
    this.code = code;
  }
}

export async function startSidecar(options: SidecarOptions): Promise<Sidecar> {
  mkdirSync(join(options.baseDir, "userdata"), { recursive: true, mode: 0o700 });
  const settingsPath = join(options.baseDir, "userdata", "settings.json");
  if (!existsSync(settingsPath)) writeSettings(settingsPath, { ...QUIET_SETTINGS, ...options.initialSettings });
  if (options.toolServers) moveToolServers(settingsPath, options.toolServers);
  if (!connectConfig(options.env)) removeStoredLink(options.baseDir);
  const port = options.port ?? (await freePort());
  const { bootstrapSecret } = options;
  const bootstrapToken = bootstrapSecret ? bootstrapTokenOf(bootstrapSecret) : randomBytes(32).toString("hex");
  const powerOf = powerReader(process.platform, options.powerFile);
  const powerFd = powerOf ? (options.browserChannel ? 6 : 4) : undefined;
  const envelope: DesktopBackendBootstrap = {
    mode: "desktop",
    noBrowser: true,
    port,
    host: options.host ?? "127.0.0.1",
    t3Home: options.baseDir,
    desktopBootstrapToken: bootstrapToken,
    ...(bootstrapSecret ? { desktopBootstrapSecret: bootstrapSecret } : {}),
    ...(options.browserChannel ? { desktopBrowserFd: 4, desktopBrowserControlFd: 5 } : {}),
    ...(powerFd ? { desktopTelemetryFd: powerFd } : {}),
    shellEnvironmentPrepared: true,
    tailscaleServeEnabled: options.tailscaleServePort !== undefined,
    tailscaleServePort: options.tailscaleServePort ?? 443,
  };
  const logPath = join(options.baseDir, "sidecar.log");
  if ((statSync(logPath, { throwIfNoEntry: false })?.size ?? 0) > MOST_LOG_BYTES) renameSync(logPath, `${logPath}.old`);
  const log = openSync(logPath, "a", 0o600);
  const [command, ...args] = [...(options.wrapper ?? []), options.nodePath, "--import", SKYNET_GLOBAL, options.entry, "--bootstrap-fd", "3"];
  const service = readServiceEnv(options.baseDir);
  const hasSignIn = Object.keys(service.onePassword).length > 0;
  // Windows cannot replace a process, so there the server holds the sign-in, as T3's own background service does.
  const op = hasSignIn && process.platform !== "win32" ? installOpProgram(options.baseDir, options.nodePath, join(options.baseDir, SERVICE_ENV_FILE)) : undefined;
  // A Windows command file reads an "&" in an address as a second command, so T3 gives no such program there either.
  const t3 = process.platform === "win32" ? undefined : installT3Program(options.baseDir, options.nodePath, options.entry);
  const path = op || t3 ? { PATH: [op?.folder, t3, options.env["PATH"]].filter(Boolean).join(delimiter) } : {};
  const child = spawn(command!, args, {
    cwd: options.baseDir,
    env: { ...exportEnv(settingsPath, options.env), ...(op ? {} : service.onePassword), ...path, T3CODE_FEATURE_FLAGS: featureFlags(service.githubAppClientId) },
    stdio: ["ignore", log, log, "pipe", ...(options.browserChannel ? (["pipe", "pipe"] as const) : []), ...(powerFd ? (["pipe"] as const) : [])],
  });
  closeSync(log);
  if (child.pid) op?.allow(child.pid);
  const exited = new Promise<{ code: number | null; signal: NodeJS.Signals | null }>((resolve) => {
    child.once("exit", (code, signal) => resolve({ code, signal }));
    child.once("error", () => resolve({ code: null, signal: null }));
  });
  const pipe = child.stdio[3] as Writable;
  pipe.on("error", () => {}); // The exit result below explains a server that died early.
  pipe.end(`${JSON.stringify(envelope)}\n`);
  // Node's type knows five of the pipes only.
  const pipes: ReadonlyArray<unknown> = child.stdio;
  const browser = options.browserChannel ? { events: pipes[4] as Writable, commands: pipes[5] as Readable } : undefined;
  for (const end of browser ? [browser.events, browser.commands] : []) end.on("error", () => {});
  if (powerOf && powerFd) {
    const power = pipes[powerFd] as Writable;
    power.on("error", () => {});
    void exited.then(sendHostPower(power, powerOf));
  }

  const httpBaseUrl = `http://127.0.0.1:${port}`;
  try {
    await waitUntilReady(httpBaseUrl, exited, logPath, options.startTimeoutMs ?? 60_000);
  } catch (error) {
    await stopChild(child, exited);
    throw error;
  }
  return { httpBaseUrl, port, pid: child.pid!, bootstrapToken, logPath, ...(browser ? { browser } : {}), exited, stop: () => stopChild(child, exited) };
}

async function waitUntilReady(base: string, exited: Sidecar["exited"], logPath: string, timeoutMs: number): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  let ended: Awaited<Sidecar["exited"]> | undefined;
  void exited.then((result) => (ended = result));
  while (Date.now() < deadline) {
    if (ended) {
      const reason = FATAL_EXIT_CODES[ended.code ?? -1] ?? readFileSync(logPath, "utf8").slice(-1500);
      throw new SidecarStartError(`T3 server stopped during start (code ${ended.code}). ${reason}`, ended.code);
    }
    try {
      const response = await fetch(`${base}/.well-known/t3/environment`, { signal: AbortSignal.timeout(2000) });
      if (response.ok) return;
    } catch {
      // Not listening yet.
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`T3 server was not ready after ${timeoutMs} ms. Log: ${logPath}`);
}

async function stopChild(child: ChildProcess, exited: Sidecar["exited"]): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) return;
  // After SIGTERM, T3 no longer looks whether its parent is there. So this process must not go before it.
  const kill = () => child.kill("SIGKILL");
  process.once("exit", kill);
  child.kill("SIGTERM");
  const timer = setTimeout(kill, 15_000);
  await exited;
  clearTimeout(timer);
  process.off("exit", kill);
}

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      server.close(() => (typeof address === "object" && address ? resolve(address.port) : reject(new Error("No port"))));
    });
  });
}
