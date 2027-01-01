/**
 * The engine process that the desktop app starts: `node main.ts` or the bundled file, without arguments.
 *
 * stdin: one line of JSON (`EngineSettings`). The app then keeps the pipe open. Its end stops the engine,
 * so the engine also ends when the app dies.
 * stdout: one line, `{"event":"ready","port":N}`. stderr: messages for the log.
 * Exit codes: 0 after a stop, 76, 77 or 78 when T3 cannot run (see FATAL_EXIT_CODES), 1 for other failures.
 */
import { randomBytes } from "node:crypto";
import { join } from "node:path";
import { Exposure } from "./exposure.ts";
import { startHeadless, type Headless } from "./headless.ts";
import { createToolRelay, type ToolRelay } from "./tool-relay.ts";
import type { ChatToolServer } from "./types.ts";
import { BrowserHost, bootstrapTokenOf, FATAL_EXIT_CODES, SidecarStartError, openLocalChat, startSidecar, connectConfig, type LocalChat, type Sidecar, type SidecarOptions } from "./index.ts";
import { openWebScreens, type WebTarget } from "./web-access.ts";

export interface EngineSettings {
  /** The bearer token of the API. At least 32 characters. */
  readonly token: string;
  /** Port of the API. Default: a free port. */
  readonly port?: number;
  readonly t3: SidecarOptions;
  /** The file where the desktop app writes the address of its browser. */
  readonly browserFile?: string;
  /** Skynet's tools, by chat, when their address or token changed since T3 stored them. */
  readonly toolServers?: Readonly<Record<string, ChatToolServer>>;
  /** In WSL this process itself has the address of Skynet's tools. The tokens are new for this start. */
  readonly toolRelay?: { readonly port: number; readonly chats: Readonly<Record<string, { readonly path: string; readonly token: string }>> };
  /** The file where the desktop app writes the lock and the power of the computer. */
  readonly powerFile?: string;
  /** T3 gets the environment of this process too. The app on Windows cannot know the variables of a Linux system. */
  readonly inheritEnv?: boolean;
  /** The app's own screens, for a browser that signed in with a pairing link. */
  readonly web?: WebTarget;
}

const FIRST_WAIT_MS = 500;
const LONGEST_WAIT_MS = 30_000;
/** A server that ran this long was healthy, so the next wait is short again. */
const HEALTHY_MS = 60_000;
/** A T3 server whose engine was killed needs up to 7 s to see it and to free the base folder. */
const FOLDER_GRACE_MS = 15_000;
/** The desktop app kills the process group after 15 s. */
const STOP_LIMIT_MS = 14_000;

const log = (message: string) => console.error(`engine: ${message}`);
const stop = Promise.withResolvers<void>();
let stopping = false;

function requestStop(reason: string): void {
  if (stopping) return;
  stopping = true;
  log(`stops (${reason})`);
  // A T3 that already stops is killed with this process, and any other T3 sees that its parent is gone.
  setTimeout(() => process.exit(1), STOP_LIMIT_MS).unref();
  stop.resolve();
}

function readSettings(): Promise<EngineSettings> {
  return new Promise((resolve, reject) => {
    let text = "";
    let done = false;
    process.stdin.setEncoding("utf8");
    process.stdin.on("data", (chunk: string) => {
      if (done) return;
      text += chunk;
      const end = text.indexOf("\n");
      if (end < 0) return;
      done = true;
      try {
        const settings = JSON.parse(text.slice(0, end)) as EngineSettings;
        if (typeof settings.token !== "string" || settings.token.length < 32) throw new Error("token");
        if (!settings.t3?.entry || !settings.t3.baseDir || !settings.t3.nodePath || !settings.t3.env) throw new Error("t3");
        resolve(settings.inheritEnv === true ? { ...settings, t3: { ...settings.t3, env: { ...(process.env as Record<string, string>), ...settings.t3.env } } } : settings);
      } catch {
        // The parser's message can quote the input, which holds the token.
        reject(new Error("The settings line on stdin is not valid."));
      }
    });
    process.stdin.once("end", () => (done ? requestStop("the app closed stdin") : reject(new Error("stdin ended before the settings line."))));
    process.stdin.once("error", () => requestStop("stdin failed"));
  });
}

async function relayed(relay: ToolRelay, { port, chats }: NonNullable<EngineSettings["toolRelay"]>): Promise<Record<string, ChatToolServer>> {
  const bound = await relay.prepare(port, Object.values(chats).map(({ token }) => token));
  return Object.fromEntries(Object.entries(chats).map(([chatId, { path, token }]) => [chatId, { url: `http://127.0.0.1:${bound}${path}`, token }]));
}

async function run(settings: EngineSettings): Promise<number> {
  const started = Date.now();
  const exposure = new Exposure(settings.t3.baseDir);
  const browserHost = settings.browserFile ? new BrowserHost(settings.browserFile) : undefined;
  const connect = connectConfig(settings.t3.env);
  // The chat connection signs in again when T3 forgot its session, also days after the start.
  const bootstrapSecret = randomBytes(32).toString("hex");
  let port = settings.t3.port;
  let wait = FIRST_WAIT_MS;
  let sidecar: Sidecar | undefined;
  let chat: LocalChat | undefined;
  let headless: Headless | undefined;
  const toolRelay = createToolRelay();
  let { toolServers } = settings;
  try {
    if (settings.toolRelay) toolServers = await relayed(toolRelay, settings.toolRelay);
    while (!stopping) {
      const attempt = Date.now();
      let code: number | null | undefined;
      let reason: string;
      port ??= await exposure.choosePort();
      exposure.starting();
      const starting = startSidecar({ ...settings.t3, bootstrapSecret, ...exposure.sidecarOptions, browserChannel: browserHost !== undefined, ...(settings.powerFile ? { powerFile: settings.powerFile } : {}), ...(port === undefined ? {} : { port }), ...(toolServers ? { toolServers } : {}) });
      try {
        await Promise.race([starting, stop.promise]);
        if (stopping) {
          sidecar = await starting.catch(() => undefined);
          break;
        }
        sidecar = await starting;
        // The same port and folder let the open LocalChat connect again after a restart.
        port = sidecar.port;
        // From here T3 has them, and Skynet can change them through T3.
        toolServers = undefined;
        if (sidecar.browser) browserHost?.attach(sidecar.browser);
        if (!headless) {
          chat ??= await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: () => bootstrapTokenOf(bootstrapSecret), stateFile: join(settings.t3.baseDir, "skynet-pending-imports.json"), exposure, toolRelay, server: settings.t3, ...(connect ? { connect } : {}), ...(browserHost ? { browserHost } : {}) });
          headless = await startHeadless({ chat, token: settings.token, ...(settings.port === undefined ? {} : { port: settings.port }) });
          process.stdout.write(`${JSON.stringify({ event: "ready", port: Number(new URL(headless.url).port) })}\n`);
        }
        const screens = settings.web && chat ? await openWebScreens({ target: settings.web, engine: sidecar.httpBaseUrl, access: exposure.sidecarOptions, phoneAccess: chat.phoneAccess, tell: (state) => exposure.setBrowser(state), log }) : undefined;
        exposure.started();
        const exit = await Promise.race([sidecar.exited, stop.promise, exposure.restartAsked.then(() => "restart" as const)]);
        await screens?.close();
        if (!exit) break;
        if (exit === "restart") {
          log("T3 starts again with another network access.");
          await sidecar.stop();
          sidecar = undefined;
          continue;
        }
        code = exit.code;
        reason = `T3 server ended (code ${exit.code}, signal ${exit.signal})`;
      } catch (error) {
        reason = error instanceof Error ? error.message : String(error);
        code = error instanceof SidecarStartError ? error.code : undefined;
        await sidecar?.stop();
      }
      sidecar = undefined;
      if (exposure.failed(code === 77)) {
        log(`${reason} T3 starts again with less network access.`);
        continue;
      }
      // Another program can take the port between the check and the start. A connected chat needs the same port.
      if (!chat && settings.t3.port === undefined) port = undefined;
      const fatal = FATAL_EXIT_CODES[code ?? -1];
      if (fatal && !(code === 78 && Date.now() - started < FOLDER_GRACE_MS)) {
        log(`${fatal} The engine stops (code ${code}).`);
        return code!;
      }
      if (Date.now() - attempt >= HEALTHY_MS) wait = FIRST_WAIT_MS;
      log(`${reason} Next start in ${wait} ms.`);
      await Promise.race([new Promise((resolve) => setTimeout(resolve, wait)), stop.promise]);
      wait = Math.min(wait * 2, LONGEST_WAIT_MS);
    }
    return 0;
  } finally {
    exposure.close();
    browserHost?.close();
    toolRelay.close();
    await headless?.close();
    await chat?.close();
    await sidecar?.stop();
  }
}

process.on("SIGTERM", () => requestStop("SIGTERM"));
process.on("SIGINT", () => requestStop("SIGINT"));
// The app can be gone while the engine still writes.
process.stdout.on("error", () => {});
process.stderr.on("error", () => {});

try {
  process.exit(await run(await readSettings()));
} catch (error) {
  log(error instanceof Error ? error.message : String(error));
  process.exit(1);
}
