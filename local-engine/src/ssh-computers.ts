/**
 * Other computers of the user, reached by SSH. T3's own launcher installs or reuses its server there, and T3's own tunnel
 * leads to it. The computer then becomes a normal computer link over the tunnel, so chats, moves and previews work the same.
 * A Linux system in WSL is such a computer too, without `ssh` and without a tunnel.
 * A password stays in memory. It is never stored, logged or returned.
 */
import { randomUUID } from "node:crypto";
import { readFileSync, renameSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { T3Connection } from "./connection.ts";
import type { Context } from "./context.ts";
import { iso, postToEngine } from "./engine-http.ts";
import { answersAs, linkedEngines } from "./linked-engine.ts";
import { projectFor } from "./project.ts";
import {
  ChildProcess,
  ChildProcessSpawner,
  Effect,
  Layer,
  Logger,
  ManagedRuntime,
  SshEnvironmentManager,
  SshPasswordPrompt,
  SshPasswordPromptError,
  WS_METHODS,
  discoverSshHosts,
  extractDistroFromUncPath,
  fetchHttpLayer,
  id,
  isSshAuthFailure,
  netLayer,
  nodeCryptoLayer,
  nodeServicesLayer,
  wslUncPathToLinuxPath,
  type SshTarget,
} from "./t3.ts";
import { LocalChatError, type SshComputer, type SshComputersApi, type SshComputersState, type SshFailure, type SshProblem, type WslFolderProblem } from "./types.ts";
import { findWsl, isDistro, WslError, type Wsl } from "./wsl.ts";

const ACCESS = "full-access";
const LONGEST_HOST = 255;
const LONGEST_SECRET = 4_096;
const LONGEST_DETAIL = 600;
const CHECK_MS = 15_000;
/** A timer that comes this late means that this computer slept. */
const SLEPT_MS = 3 * CHECK_MS;
const LONGEST_WAIT_MS = 60_000;
/** T3's own limit for an open password question. */
const PROMPT_MS = 3 * 60_000;
/** `main.ts` ends the process after 14 seconds. */
const CLOSE_MS = 10_000;

/** For WSL, `alias` is the name of the Linux system. */
type Target = SshTarget & { readonly wsl?: true };

interface Saved {
  readonly environmentId: string;
  readonly name: string;
  readonly target: Target;
}

interface Live extends Saved {
  status: SshComputer["status"];
  problem: SshFailure | null;
  running?: { readonly work: Promise<void>; readonly stop: AbortController };
  /** The user waits in the screen, so `ssh` may ask for a password. */
  asks: boolean;
  /** The near end of the tunnel, while it is connected. */
  url?: string;
  failures: number;
  nextTry: number;
}

type Prompt = NonNullable<SshComputersState["prompt"]> & { readonly settle: (secret: string | null) => void };

/** `ssh` must not read it as an option. */
const isHost = (value: unknown): value is string => typeof value === "string" && value.length <= LONGEST_HOST && /^[^\s\p{Cc}@-][^\s\p{Cc}@]*$/u.test(value);
const isPort = (value: unknown): value is number => Number.isInteger(value) && (value as number) >= 1 && (value as number) <= 65_535;

function toTarget(input: unknown): SshTarget {
  const { host, username, port } = (input ?? {}) as { readonly host?: unknown; readonly username?: unknown; readonly port?: unknown };
  const text = typeof host === "string" ? host.trim() : "";
  const at = text.lastIndexOf("@");
  const alias = text.slice(at + 1);
  const user = username ?? (at < 0 ? undefined : text.slice(0, at));
  if (!isHost(alias) || (user !== undefined && !isHost(user)) || (port !== undefined && !isPort(port))) {
    throw new LocalChatError("invalid", "This is not an SSH address.");
  }
  return { alias, hostname: alias, username: user ?? null, port: port ?? null };
}

const toWslTarget = (distro: string): Target => ({ alias: distro, hostname: distro, username: null, port: null, wsl: true });

function readSaved(path: string): Saved[] {
  try {
    const value = JSON.parse(readFileSync(path, "utf8")) as unknown;
    if (!Array.isArray(value)) return [];
    return (value as Array<Partial<Saved> | null>).flatMap((item) => {
      const { environmentId, name, target } = item ?? {};
      if (typeof environmentId !== "string" || !environmentId || typeof name !== "string" || !target) return [];
      const { alias, hostname, username, port } = target;
      if (target.wsl === true) return isDistro(alias) ? [{ environmentId, name, target: toWslTarget(alias) }] : [];
      if (!isHost(alias) || !isHost(hostname) || (username !== null && !isHost(username)) || (port !== null && !isPort(port))) return [];
      return [{ environmentId, name, target: { alias, hostname, username, port } }];
    });
  } catch {
    return [];
  }
}

/** The servers that T3 starts there remember this id as their owner. Without one, T3 cannot know its own server again. */
function launcherId(path: string): string | null {
  try {
    const found = readFileSync(path, "utf8").trim();
    return /^[0-9a-f]{32}$/.test(found) ? found : null;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") return null;
  }
  const made = randomUUID().replaceAll("-", "");
  try {
    writeFileSync(path, made, { mode: 0o600 });
    return made;
  } catch {
    return null;
  }
}

/** The host can come from a file, so the shell must not read it as more than one word. */
const word = (value: string) => (/^[\w.@:%[\]-]+$/.test(value) ? value : `'${value.replaceAll("'", `'\\''`)}'`);
const checkCommand = ({ alias, username, port }: SshTarget) => ["ssh", ...(port === null ? [] : ["-p", String(port)]), word(username === null ? alias : `${username}@${alias}`)].join(" ");

/** T3 logs addresses and the output of `ssh`, and stdout belongs to `main.ts`. */
const silent = Logger.layer([]);

/** T3's tunnel names no address of this computer, so `GatewayPorts` in the user's SSH config could open it to the network. */
const loopbackTunnels = Layer.effect(
  ChildProcessSpawner.ChildProcessSpawner,
  Effect.map(ChildProcessSpawner.ChildProcessSpawner, (spawner) =>
    ChildProcessSpawner.make((command) =>
      spawner.spawn(command._tag === "StandardCommand" && command.args.includes("-L") ? ChildProcess.make(command.command, ["-o", "GatewayPorts=no", ...command.args], command.options) : command),
    ),
  ),
);

const UNREACHABLE = /could not resolve|connection (?:refused|closed|reset|timed out)|operation timed out|no route to host|network is unreachable|host is down|command timed out/i;

function toFailure(error: unknown, target: SshTarget): SshFailure {
  const { _tag: tag, message, stderr } = (error ?? {}) as { readonly _tag?: string; readonly message?: string; readonly stderr?: string };
  const failure = (reason: SshProblem, detail?: string): SshFailure => ({
    reason,
    detail: detail?.trim().replaceAll("T3 Code", "Skynet").slice(-LONGEST_DETAIL) || null,
    command: reason === "host_key" || reason === "host_key_changed" ? checkCommand(target) : null,
  });
  if (error instanceof LocalChatError) {
    if (error.reason === "disabled") return failure("disabled");
    if (error.t3Tag !== "PeerLinkError") return failure("unknown");
    return failure((error.cause as { readonly reason?: unknown }).reason === "self" ? "self" : "link_refused");
  }
  if (tag === "SshPasswordPromptError" || isSshAuthFailure(error)) return failure("password", stderr);
  if (tag === "SshCommandError") {
    if (stderr?.includes("Host key verification failed")) return failure(stderr.includes("REMOTE HOST IDENTIFICATION HAS CHANGED") ? "host_key_changed" : "host_key", stderr);
    return failure(UNREACHABLE.test(`${stderr}\n${message}`) ? "unreachable" : "start_failed", stderr || message);
  }
  if (tag === "WslError") return failure("start_failed", stderr || message);
  // The output of the pairing holds a code, so none of its text goes on.
  if (tag === "SshPairingError") return failure("start_failed");
  if (tag === "SshLaunchError" || tag === "SshReadinessError" || tag === "SshHttpBridgeError") return failure("start_failed", message);
  return failure("unknown");
}

/** Without `folder`, the computers last until the engine stops. */
export function createSshComputers({ connection }: Pick<Context, "connection">, folder?: string, lookForWsl: () => Promise<Wsl | null> = findWsl): { readonly api: SshComputersApi; close(): Promise<void> } {
  const file = folder && join(folder, "skynet-ssh-computers.json");
  const computers = new Map<string, Live>();
  for (const saved of file ? readSaved(file) : []) computers.set(saved.environmentId, { ...saved, status: "offline", problem: null, asks: false, failures: 0, nextTry: 0 });
  const prompts = new Map<string, Prompt>();
  const listeners = new Set<(state: SshComputersState) => void>();
  let adding: { readonly target: Target; readonly stop: AbortController; problem: SshFailure | null } | null = null;
  let closed = false;
  let version = "";
  let foundWsl: Promise<Wsl | null> | undefined;
  const wsl = () => (foundWsl ??= lookForWsl());

  const runtime = ManagedRuntime.make(
    SshEnvironmentManager.layer({
      resolveCliRunner: Effect.sync(() => {
        const releaseBaseUrl = process.env["T3CODE_RELEASE_BASE_URL"]?.trim();
        return { archiveVersion: version, ...(releaseBaseUrl ? { releaseBaseUrl } : {}) };
      }),
      resolveLauncherId: Effect.sync(() => (folder ? launcherId(join(folder, "skynet-ssh-launcher-id")) : null)),
    }).pipe(
      Layer.provideMerge(loopbackTunnels),
      Layer.provideMerge(Layer.mergeAll(nodeServicesLayer, nodeCryptoLayer, fetchHttpLayer, netLayer)),
      Layer.provideMerge(silent),
    ),
  );

  const state = (): SshComputersState => {
    const [prompt] = prompts.values();
    return {
      computers: [...computers.values()].map(({ environmentId, name, target, status, problem }) => ({ environmentId, name, wsl: target.wsl === true, host: target.alias, username: target.username, port: target.port, status, problem })),
      adding: adding && { host: adding.target.alias, wsl: adding.target.wsl === true, problem: adding.problem },
      prompt: prompt ? { id: prompt.id, destination: prompt.destination, username: prompt.username, attempt: prompt.attempt } : null,
    };
  };
  const tell = () => {
    for (const listener of [...listeners]) listener(state());
  };
  const save = () => {
    if (!file) return;
    const saved: Saved[] = [...computers.values()].map(({ environmentId, name, target }) => ({ environmentId, name, target }));
    writeFileSync(`${file}.new`, JSON.stringify(saved), { mode: 0o600 });
    renameSync(`${file}.new`, file);
  };

  /** A refused question is an answer: `ssh` stops, and the screen says that a password is missing. */
  const ask = (request: { readonly destination: string; readonly username: string | null; readonly attempt: number }, signal: AbortSignal): Promise<string | null> =>
    new Promise((resolve) => {
      const promptId = randomUUID();
      const settle = (secret: string | null) => {
        if (!prompts.delete(promptId)) return;
        clearTimeout(timer);
        resolve(secret);
        tell();
      };
      const timer = setTimeout(settle, PROMPT_MS, null);
      prompts.set(promptId, { id: promptId, destination: request.destination, username: request.username, attempt: request.attempt, settle });
      signal.addEventListener("abort", () => settle(null));
      tell();
    });
  const promptFor = (mayAsk: () => boolean) =>
    SshPasswordPrompt.of({
      isAvailable: true,
      request: (request) =>
        Effect.tryPromise({
          try: (signal) => (mayAsk() ? ask(request, signal) : Promise.resolve(null)),
          catch: (cause) => new SshPasswordPromptError({ message: "The password question failed.", cause }),
        }),
    });

  const ensure = async (
    target: Target,
    mayAsk: () => boolean,
    signal: AbortSignal,
    options: { readonly issuePairingToken: boolean; readonly claimTunnel?: boolean },
  ): Promise<{ readonly target: Target; readonly httpBaseUrl: string; readonly pairingToken: string | null; readonly tunnelClaim?: string; readonly remoteServerKind?: "external" | "managed" }> => {
    const { environment, managedPolicy } = await connection.call(WS_METHODS.serverGetConfig, {});
    // T3 refuses the link in the end. Nothing may be installed on the other computer before that.
    if (managedPolicy?.limits?.linkedEnvironments === false) throw new LocalChatError("refused", "Linked computers are off.", { reason: "disabled" });
    version = environment.serverVersion;
    if (target.wsl) {
      // A server in WSL reads the policy of Linux, not of this computer. T3 runs none on a managed computer.
      if (managedPolicy !== undefined) throw new LocalChatError("refused", "WSL is off on a managed computer.", { reason: "disabled" });
      const found = await wsl();
      if (!found) throw new WslError("This computer has no WSL.");
      signal.throwIfAborted();
      return { target, ...(await found.ensure(target.alias, version, options, signal)) };
    }
    return runtime.runPromise(
      Effect.flatMap(SshEnvironmentManager, (manager) => manager.ensureEnvironment(target, options)).pipe(Effect.provideService(SshPasswordPrompt, promptFor(mayAsk))),
      { signal },
    );
  };

  const disconnect = (target: Target) =>
    runtime.runPromise(Effect.flatMap(SshEnvironmentManager, (manager) => manager.disconnectEnvironment(target)).pipe(Effect.provideService(SshPasswordPrompt, promptFor(() => false))));

  /** The code of the launcher opens a session there, and that session makes the code of the link. */
  const link = async (url: string, code: string, signal: AbortSignal): Promise<{ readonly environmentId: string; readonly name: string }> => {
    const there = await T3Connection.connect({ httpBaseUrl: url, credential: code });
    try {
      const { environment } = await there.call(WS_METHODS.serverGetConfig, {});
      const { credential } = await postToEngine<{ readonly credential: string }>(there, "/api/auth/pairing-token", { label: "Computer link", access: ACCESS, purpose: "peer-link" });
      signal.throwIfAborted();
      const { links } = await connection.call(WS_METHODS.peerLinksList, {});
      // T3 refuses a second link to the same computer at another address.
      if (links.some((one) => one.environmentId === environment.environmentId)) await connection.call(WS_METHODS.peerLinksUnlink, { environmentId: environment.environmentId });
      const made = await connection.call(WS_METHODS.peerLinksLink, { url, pairingCode: credential, access: ACCESS });
      linkedEngines(connection).recover();
      return { environmentId: made.environmentId, name: made.label };
    } finally {
      await there.close();
    }
  };

  const linkStands = async (environmentId: string, url: string): Promise<boolean> => {
    const { links } = await connection.call(WS_METHODS.peerLinksList, {});
    const found = links.find((one) => one.environmentId === environmentId);
    return found !== undefined && found.urls.some((one) => new URL(one).origin === new URL(url).origin) && Date.parse(iso(found.expiresAt)) > Date.now() && (await answersAs(url, environmentId));
  };

  const bring = (computer: Live): Promise<void> => {
    if (computer.running) return computer.running.work;
    const stop = new AbortController();
    const isCurrent = () => !closed && !stop.signal.aborted && computers.get(computer.environmentId) === computer;
    const run = async () => {
      try {
        const mayAsk = () => computer.asks;
        let { httpBaseUrl } = await ensure(computer.target, mayAsk, stop.signal, { issuePairingToken: false });
        if (!(await linkStands(computer.environmentId, httpBaseUrl))) {
          const again = await ensure(computer.target, mayAsk, stop.signal, { issuePairingToken: true });
          httpBaseUrl = again.httpBaseUrl;
          // Another computer can have this address now. It must not take the place of the saved one.
          if (!(await answersAs(httpBaseUrl, computer.environmentId))) throw new LocalChatError("refused", "Another computer answers at this address.");
          await link(httpBaseUrl, again.pairingToken!, stop.signal);
        }
        if (!isCurrent()) return;
        Object.assign(computer, { status: "connected", problem: null, url: httpBaseUrl, failures: 0 });
      } catch (error) {
        if (!isCurrent()) return;
        const problem = toFailure(error, computer.target);
        computer.failures += 1;
        Object.assign(computer, { status: problem.reason === "password" ? "needs_password" : "offline", problem, nextTry: Date.now() + Math.min(CHECK_MS * 2 ** (computer.failures - 1), LONGEST_WAIT_MS) });
      } finally {
        computer.asks = false;
        delete computer.running;
        if (isCurrent()) tell();
      }
    };
    computer.status = "connecting";
    // `run` starts in a later step, so its end cannot come before `running` is set.
    computer.running = { stop, work: Promise.resolve().then(run) };
    tell();
    return computer.running.work;
  };

  let lastCheck = Date.now();
  const check = async () => {
    const slept = Date.now() - lastCheck > SLEPT_MS;
    lastCheck = Date.now();
    if (slept) await runtime.runPromise(Effect.flatMap(SshEnvironmentManager, (manager) => manager.markTunnelsUnverified));
    await Promise.all(
      [...computers.values()].map(async (computer) => {
        if (computer.running) return;
        if (computer.status === "offline" && Date.now() >= computer.nextTry) return bring(computer);
        if (computer.status !== "connected") return;
        if (slept || !(await linkStands(computer.environmentId, computer.url!))) {
          if (!closed && computers.get(computer.environmentId) === computer) await bring(computer);
        }
      }),
    );
  };
  // T3 can be away for a moment. The next check asks again.
  const timer = setInterval(() => void check().catch(() => {}), CHECK_MS);
  timer.unref();
  for (const computer of computers.values()) void bring(computer);

  const known = (environmentId: string): Live => {
    const computer = computers.get(environmentId);
    if (!computer) throw new LocalChatError("not_found", "This computer is not in the list.");
    return computer;
  };
  const wslProblem = (reason: WslFolderProblem, cause?: unknown) => new LocalChatError("refused", `The folder in WSL cannot be used: ${reason}.`, { ...(cause === undefined ? {} : { cause }), reason });
  const connectedWsl = async (computer: Live | undefined): Promise<{ readonly computer: Live; readonly found: Wsl }> => {
    const found = await wsl();
    if (!found) throw wslProblem("no_wsl");
    if (!computer?.target.wsl) throw wslProblem("not_added");
    if (computer.status !== "connected") throw wslProblem("wsl_offline");
    return { computer, found };
  };
  const prompted = (promptId: string): Prompt => {
    const prompt = prompts.get(promptId);
    if (!prompt) throw new LocalChatError("not_found", "This question is over.");
    return prompt;
  };

  const runAdd = async (one: NonNullable<typeof adding>) => {
    const { target, stop } = one;
    let claim: string | undefined;
    let kept = false;
    try {
      const there = await ensure(target, () => true, stop.signal, { issuePairingToken: true, claimTunnel: true });
      claim = there.tunnelClaim;
      const { environmentId, name } = await link(there.httpBaseUrl, there.pairingToken!, stop.signal);
      const before = computers.get(environmentId);
      const { alias, hostname, username, port } = there.target;
      try {
        stop.signal.throwIfAborted();
        computers.set(environmentId, { environmentId, name, target: target.wsl ? target : { alias, hostname, username, port }, status: "connected", problem: null, url: there.httpBaseUrl, asks: false, failures: 0, nextTry: 0 });
        save();
      } catch (error) {
        if (before) {
          // The link leads to the new address now. `bring` makes it right again.
          computers.set(environmentId, before);
          if (!closed) void bring(before);
        } else {
          computers.delete(environmentId);
          await connection.call(WS_METHODS.peerLinksUnlink, { environmentId: id(environmentId) });
        }
        throw error;
      }
      before?.running?.stop.abort();
      kept = true;
      if (adding === one) adding = null;
      // T3 has one tunnel for each address. "managed" says that the engine there belongs to the new address now, so this does not stop it.
      if (before && !before.target.wsl && before.target.alias !== alias && there.remoteServerKind === "managed") void disconnect(before.target).catch(() => {});
    } catch (error) {
      if (adding === one && !stop.signal.aborted) one.problem = toFailure(error, target);
    } finally {
      // A Linux system that is not in the list needs to stay awake no longer.
      if (target.wsl && ![...computers.values()].some((other) => other.target.wsl && other.target.alias === target.alias)) (await foundWsl)?.release(target.alias);
      if (claim !== undefined) {
        const settled = claim;
        await runtime.runPromise(Effect.flatMap(SshEnvironmentManager, (manager) => manager.finishTunnelClaim(settled, kept))).catch(() => {});
      }
      tell();
    }
  };

  const begin = (target: Target) => {
    if (adding && !adding.problem) throw new LocalChatError("refused", "Another computer is being added.");
    adding = { target, stop: new AbortController(), problem: null };
    void runAdd(adding);
    tell();
  };

  const api: SshComputersApi = {
    async hosts() {
      const found = await runtime.runPromise(discoverSshHosts({ homeDir: process.env["HOME"] || homedir() })).catch((cause: unknown) => {
        throw new LocalChatError("refused", "The SSH files cannot be read.", { cause });
      });
      return found.flatMap(({ alias, hostname, port, source }) => (isHost(alias) ? [{ alias, hostname, port, source }] : []));
    },
    watch(onState) {
      listeners.add(onState);
      onState(state());
      return () => void listeners.delete(onState);
    },
    async add(input) {
      if ((input as Partial<typeof input> | null)?.agreed !== true) throw new LocalChatError("invalid", "The user must agree to the install on the other computer first.");
      begin(toTarget(input));
    },
    async distros() {
      const found = await wsl();
      return found && found.distros().catch((cause: unknown) => {
        throw new LocalChatError("refused", "WSL cannot be read.", { cause });
      });
    },
    async addWsl(input) {
      const { distro, agreed } = (input ?? {}) as { readonly distro?: unknown; readonly agreed?: unknown };
      if (agreed !== true) throw new LocalChatError("invalid", "The user must agree to the install in the Linux system first.");
      if (!isDistro(distro)) throw new LocalChatError("invalid", "This is not the name of a Linux system.");
      begin(toWslTarget(distro));
    },
    async wslHome(environmentId) {
      const { computer, found } = await connectedWsl(known(environmentId));
      return found.home(computer.target.alias).catch((cause: unknown) => {
        throw wslProblem("wsl_offline", cause);
      });
    },
    async openWslFolder({ folder: picked, environmentId }) {
      // The path names its Linux system, and only the engine in that system can use the folder.
      if (typeof picked !== "string") throw new LocalChatError("invalid", "This folder is not in WSL.");
      const distro = extractDistroFromUncPath(picked)?.toLowerCase();
      if (distro === undefined && environmentId === undefined) throw new LocalChatError("invalid", "This folder is not in WSL.");
      const { computer, found } = await connectedWsl(distro === undefined ? known(environmentId!) : [...computers.values()].find(({ target }) => target.wsl && target.alias.toLowerCase() === distro));
      const there = await found.folder(computer.target.alias, distro === undefined ? picked : wslUncPathToLinuxPath(picked)!).catch((cause: unknown) => {
        throw wslProblem("wsl_offline", cause);
      });
      if (!there) throw wslProblem("no_folder");
      const engine = await linkedEngines(connection).open(computer.environmentId);
      // `computerLinks.start` takes this as the project of that one computer.
      const project = JSON.stringify([computer.environmentId, await projectFor(engine, there.linux)]);
      return { environmentId: computer.environmentId, name: computer.name, project, folder: there.windows };
    },
    async cancelAdd() {
      adding?.stop.abort();
      adding = null;
      tell();
    },
    async answer(promptId, secret) {
      if (typeof secret !== "string" || !secret || secret.length > LONGEST_SECRET || /[\0\r\n]/.test(secret)) throw new LocalChatError("invalid", "This password cannot be used.");
      prompted(promptId).settle(secret);
    },
    async dismissPrompt(promptId) {
      prompted(promptId).settle(null);
    },
    async reconnect(environmentId) {
      const computer = known(environmentId);
      computer.asks = true;
      void bring(computer);
    },
    async remove(environmentId) {
      const computer = known(environmentId);
      computers.delete(environmentId);
      computer.running?.stop.abort();
      tell();
      try {
        // A reconnect can be past its last stop. Its link must be there before the list is read.
        await computer.running?.work;
        await linkedEngines(connection).finishImport(environmentId);
        const { links } = await connection.call(WS_METHODS.peerLinksList, {});
        if (links.some((one) => one.environmentId === environmentId)) await connection.call(WS_METHODS.peerLinksUnlink, { environmentId: id(environmentId) });
        save();
      } catch (error) {
        // The computer stays in the list, so the user can try again.
        if (!computers.has(environmentId)) {
          if (computer.status === "connecting") computer.status = "offline";
          computers.set(environmentId, computer);
        }
        tell();
        throw error;
      }
      const unfinishedImport = linkedEngines(connection).hasUnfinishedImport(environmentId);
      try {
        if (computer.target.wsl) {
          const found = await wsl();
          await found?.stop(computer.target.alias);
          return { stoppedThere: found !== null, unfinishedImport };
        }
        await disconnect(computer.target);
        return { stoppedThere: true, unfinishedImport };
      } catch {
        return { stoppedThere: false, unfinishedImport };
      }
    },
  };

  return {
    api,
    async close() {
      closed = true;
      clearInterval(timer);
      adding?.stop.abort();
      for (const computer of computers.values()) computer.running?.stop.abort();
      for (const prompt of [...prompts.values()]) prompt.settle(null);
      listeners.clear();
      void foundWsl?.then((found) => found?.close());
      const late = Promise.withResolvers<void>();
      const limit = setTimeout(late.resolve, CLOSE_MS);
      await Promise.race([Effect.runPromise(runtime.disposeEffect.pipe(Effect.provide(silent))).catch(() => {}), late.promise]);
      clearTimeout(limit);
    },
  };
}
