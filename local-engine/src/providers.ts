/** CLI accounts and sign-in. */
import { createHash, randomUUID } from "node:crypto";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import type { Context } from "./context.ts";
import { inOrder } from "./in-order.ts";
import { openPty, type PtyOutput } from "./pty.ts";
import { id, normalizeProviderAccentColor, WS_METHODS, type RpcStreamValue, type ServerConfig, type ServerProvider } from "./t3.ts";
import { LocalChatError, type AccountInfo, type CliInstall, type CliUpdate, type ProvidersApi, type SignInSession, type SignInStep, type TerminalSession } from "./types.ts";

interface Login {
  readonly binary: string;
  readonly login: string;
  /** Absent: T3 signs this CLI out itself. */
  readonly logout?: string;
  readonly env?: Readonly<Record<string, string>>;
  /** The CLI waits for Enter before it opens the browser. */
  readonly pressEnter?: true;
  /** Typed into the CLI's own screen, because it has no login command. */
  readonly typed?: string;
}

/**
 * Each CLI's own login command. T3's `provider.auth.*` offers these CLIs a browser page, a code or a form, and
 * nothing at all for the last five, so their sign-in never uses it. ACP agents have T3's terminal sign-in.
 */
const LOGINS: Readonly<Record<string, Login>> = {
  claudeAgent: { binary: "claude", login: "auth login" },
  codex: { binary: "codex", login: "login" },
  githubCopilot: { binary: "copilot", login: "login" },
  antigravity: { binary: "agy", login: "" },
  opencode: { binary: "opencode", login: "auth login" },
  fx: { binary: "fx", login: "login", logout: "logout", pressEnter: true },
  kiro: { binary: "kiro-cli", login: "login --use-device-flow", logout: "logout", env: { KIRO_NO_AUTO_UPDATE: "1" } },
  muse: { binary: "muse", login: "login", logout: "logout", env: { MUSE_NO_AUTO_UPDATE: "1" }, pressEnter: true },
  pi: { binary: "pi", login: "", typed: "/login\r", pressEnter: true },
};
const CURSOR_KEY = "CURSOR_API_KEY";

/** T3 loads the SDK from its own folder in the same way (`provider-cursor/src/server/sdk.ts:4`). */
export function hasCursorSdk(entry: string): boolean {
  try {
    createRequire(entry).resolve("@cursor/sdk");
    return true;
  } catch {
    return false;
  }
}

/** T3 takes back its own sign-out only while a key is set (`provider-cursor/src/server/driver.ts:189`). */
const usesCursorKey = ({ driver, auth }: ServerProvider) => driver === "cursor" && auth.canLogout === false;
const NEEDS_VENDOR_NAME = new Set(["opencode", "pi"]);
const AGENT_CHECK_MS = 20_000;
/** T3 reports the agent as ready first, and what it can do after a check in the background. */
const asksAgent = (provider: ServerProvider) =>
  provider.driver === "acpRegistry" && provider.enabled && provider.installed && provider.status === "ready" && provider.configurableProviders === undefined;
/** The CLIs that T3 can keep in a folder of its own. For the other CLIs it only runs the vendor's script. */
const T3_INSTALLS = new Set(["antigravity", "codex"]);

const SIGN_IN_MS = 300_000;
const SIGN_OUT_MS = 30_000;
const METHODS_MS = 35_000;
const SHELL_QUIET_MS = 300;
const SHELL_START_MS = 5_000;
const TYPED_AFTER_MS = 1_500;
const COLUMNS = 120;
const ROWS = 32;
const ENTER_PROMPT = /enter\s+to\s+open\s+(?:(?:it|this)\s+in\s+)?(?:your\s+)?browser/i;

const quote = (value: string) => `'${value.replaceAll("'", `'\\''`)}'`;

/** An ACP agent must take `logout`, or T3 ran its sign-in: only then T3 reports it as signed in. */
const canSignOut = (provider: ServerProvider) => {
  const { driver, auth } = provider;
  if (driver === "acpRegistry") return auth.canLogout === true || auth.status === "authenticated";
  if (driver === "cursor") return usesCursorKey(provider) || auth.status === "authenticated";
  return !NEEDS_VENDOR_NAME.has(driver);
};

/** T3's rule for its notice in the chat (`ProviderStatusBanner.tsx:26`). A signed-out CLI shows its sign-in instead. */
function incompatible({ compatibilityAdvisory: advisory, status, auth }: ServerProvider): AccountInfo["incompatible"] {
  if (status === "error" && auth.status === "unauthenticated") return null;
  if (advisory?.status !== "broken" && !(advisory?.status === "unsupported" && status === "ready")) return null;
  return { status: advisory.status, recommended: advisory.recommendedVersion ?? advisory.recommendedRange };
}

export function toAccount(provider: ServerProvider, cursor = { sdkMissing: false, usageAllowed: false }): AccountInfo {
  return {
    account: provider.instanceId,
    driver: provider.driver,
    name: provider.displayName ?? provider.instanceId,
    enabled: provider.enabled,
    installed: provider.installed,
    version: provider.version,
    installedVersion: provider.installedVersion === undefined ? provider.version : provider.installedVersion,
    latestVersion: provider.versionAdvisory?.latestVersion ?? null,
    canUpdate: provider.versionAdvisory?.canUpdate === true,
    updateCommand: provider.versionAdvisory?.updateCommand ?? null,
    folders: provider.runtimePaths ? { home: provider.runtimePaths.homePath, shadowHome: provider.runtimePaths.shadowHomePath } : null,
    setup: provider.setup
      ? { canSignIn: provider.setup.canAuthenticate, canInstall: provider.setup.canInstall, help: provider.setup.documentationUrl ?? null }
      : null,
    icon: provider.iconUrl ?? null,
    signIn: provider.auth.status === "authenticated" ? "signed_in" : provider.auth.status === "unauthenticated" ? "signed_out" : "unknown",
    email: provider.auth.email ?? null,
    status: provider.status,
    message: provider.message ?? null,
    permissionModes: provider.supportedRuntimeModes ?? ["approval-required", "auto-accept-edits", "auto", "full-access"],
    canSignOut: canSignOut(provider),
    readsFolder: provider.investigatesCheckout !== false,
    rollsBack: provider.supportsConversationRollback !== false,
    color: normalizeProviderAccentColor(provider.accentColor) ?? null,
    mark: provider.badgeLabel ?? null,
    incompatible: incompatible(provider),
    takesModelServers: asksAgent(provider) ? null : provider.configurableProviders === true,
    signInAddress: provider.auth.action
      ? { id: provider.auth.action.elicitationId, url: provider.auth.action.url, message: provider.auth.action.message, expiresAt: provider.auth.action.expiresAt ?? null }
      : null,
    cursor: provider.driver === "cursor" ? { ...cursor, usesKey: usesCursorKey(provider) } : null,
  };
}

/** `providerMaintenanceRunner.ts:58` and `:459`: T3 has no other sign of an update that could not begin. */
const UPDATE_BUSY = /^Active turns or a running server|An update is already running/;

/** T3 names itself in some of its update texts. */
const updateText = (message: string) => message.replaceAll("T3 Code", "Skynet");

/** T3's setup calls name T3 in their errors. */
function setupError(error: LocalChatError): never {
  throw new LocalChatError(error.code, updateText(error.message), { cause: error, ...(error.t3Tag ? { t3Tag: error.t3Tag } : {}), ...(error.reason ? { reason: error.reason } : {}) });
}

const toInstall = (state: RpcStreamValue<typeof WS_METHODS.providerInstallSubscribe>): CliInstall => ({
  phase: state.phase,
  operation: state.operationId,
  downloadedBytes: state.downloadedBytes,
  totalBytes: state.totalBytes,
  message: state.message === null ? null : updateText(state.message),
});

function toUpdate(provider: ServerProvider | undefined): CliUpdate {
  const state = provider?.updateState;
  const message = state?.message ? updateText(state.message) : null;
  switch (state?.status) {
    case "queued":
    case "running":
      return { status: "running", message };
    case "succeeded":
      return { status: "updated", message };
    case "unchanged":
      return { status: "unchanged", message };
    case "failed":
      return { status: message !== null && UPDATE_BUSY.test(message) ? "busy" : "failed", message };
    default:
      return { status: "failed", message: "The result of the update is not known." };
  }
}

/**
 * T3 keeps each Antigravity sign-in in a private profile and gives it only to its own processes, not to its
 * terminals (`antigravityAuthSupport.ts:206-262`, `terminal/Manager.ts:2272`). A login without it signs in elsewhere.
 */
function antigravity(config: ServerConfig, account: string): { login: string; env: Record<string, string> } {
  const profile = join(dirname(config.keybindingsConfigPath), "providers", "antigravity", createHash("sha256").update(account).digest("hex"));
  return {
    login: `acp --gemini-dir ${quote(profile)} --app-data-dir antigravity-acp --login`,
    env: {
      GEMINI_HOME: profile,
      AGY_CLI_FORCE_FILE_TOKEN_STORAGE: "1",
      AGY_ACP_FORCE_FILE_STORAGE: "1",
      AGY_CLI_DISABLE_AUTO_UPDATE: "true",
      SSH_CONNECTION: "127.0.0.1 0 127.0.0.1 0",
    },
  };
}

/** The registry's id of an ACP agent that T3 installed itself, else null. */
function registryAgent(config: ServerConfig, account: string): string | null {
  const saved = config.settings.providerInstances[id<never>(account)]?.config as { source?: unknown; agentId?: unknown; commandPath?: unknown } | undefined;
  return saved?.source === "registry" && typeof saved.agentId === "string" && !saved.commandPath ? saved.agentId : null;
}

export function createProviders(context: Context): ProvidersApi {
  const { connection } = context;
  const ordered = inOrder();
  const updates = new Map<string, CliUpdate>();
  const readConfig = () => connection.call(WS_METHODS.serverGetConfig, {});
  const list = async () => {
    const { providers, settings } = await readConfig();
    return providers.map((provider) =>
      toAccount(provider, {
        sdkMissing: context.cursorSdkMissing ?? false,
        usageAllowed: settings.providerInstances[provider.instanceId]?.usageAccess === "allowed",
      }),
    );
  };
  const refresh = async (account?: string) => {
    await connection.call(WS_METHODS.serverRefreshProviders, { fresh: true, ...(account === undefined ? {} : { instanceId: id(account) }) });
  };
  /** T3 asks an agent in a project. The agent keeps its model servers for itself, so T3's folder for no project is enough. */
  const agentInput = async (account: string) => {
    let provider = find(await readConfig(), account);
    // T3 checks the agent for some seconds after each change of it, and refuses the question until then.
    for (const limit = Date.now() + AGENT_CHECK_MS; asksAgent(provider) && Date.now() < limit; provider = find(await readConfig(), account)) {
      await new Promise((resolve) => setTimeout(resolve, 300));
    }
    const { projectId } = await connection.call(WS_METHODS.projectsEnsureScratch, {});
    return { instanceId: id<never>(account), projectId };
  };
  const find = (config: ServerConfig, account: string) => {
    const provider = config.providers.find((entry) => entry.instanceId === account);
    if (!provider) throw new LocalChatError("not_found", `There is no account ${account}.`);
    return provider;
  };

  /**
   * T3 has no update for an ACP agent. Its "prepare" installs the version that the registry lists now, and does
   * nothing when that version is there. T3 does not say which one was there, so the result is always "updated".
   */
  async function updateAgent(account: string, agentId: string): Promise<CliUpdate> {
    await connection.call(WS_METHODS.serverPrepareAcpRegistryAgent, { agentId: id(agentId) });
    await refresh(account);
    return { status: "updated", message: null };
  }

  /** Types one CLI command into the user's login shell, which has the user's PATH, and reports how it ended. */
  async function runInShell(
    config: ServerConfig,
    account: string,
    cli: Login,
    args: string,
    limitMs: number,
    onData: (data: string) => void,
    onEnd: (error: string | null) => void,
  ): Promise<TerminalSession> {
    const settings = config.settings.providerInstances[id<never>(account)]?.config as { binaryPath?: unknown } | undefined;
    const binary = typeof settings?.binaryPath === "string" && settings.binaryPath !== "" ? settings.binaryPath : cli.binary;
    let pty: TerminalSession | undefined;
    let ended = false;
    let userTyped = false;
    let started = false;
    let printed = "";
    const timers = new Set<NodeJS.Timeout>();
    const after = (ms: number, run: () => void) => {
      const timer = setTimeout(run, ms);
      timers.add(timer);
      return timer;
    };
    const end = (error: string | null) => {
      if (ended) return;
      ended = true;
      for (const timer of timers) clearTimeout(timer);
      pty?.detach();
      // Also removes T3's copy of the output: it can hold a sign-in link or a code.
      void pty?.close().catch(() => {});
      onEnd(error);
    };
    const type = (data: string) => void pty?.write(data).catch((cause: unknown) => end(cause instanceof Error ? cause.message : String(cause)));
    const start = () => {
      if (started || ended || !pty) return;
      started = true;
      type(`${quote(binary)}${args === "" ? "" : ` ${args}`}; exit\r`);
      if (cli.typed !== undefined && args === cli.login) after(TYPED_AFTER_MS, () => !userTyped && type(cli.typed!));
    };
    let quiet: NodeJS.Timeout | undefined;
    const onOutput = (output: PtyOutput) => {
      if (ended || output.type === "activity") return;
      if (output.type === "exit") {
        end(output.code === 0 ? null : output.code === null ? "The terminal closed before the command ended." : `The command ended with code ${output.code}.`);
        return;
      }
      if (!started) {
        clearTimeout(quiet);
        quiet = after(SHELL_QUIET_MS, start);
      } else if (cli.pressEnter && !userTyped && ENTER_PROMPT.test((printed = (printed + output.data).slice(-2_000)))) {
        userTyped = true;
        after(SHELL_QUIET_MS, () => type("\r"));
      }
      onData(output.data);
    };
    pty = await openPty(
      connection,
      { threadId: `skynet-sign-in:${account}`, terminalId: randomUUID(), cwd: config.cwd, columns: COLUMNS, rows: ROWS, account, ...(cli.env ? { env: cli.env } : {}) },
      onOutput,
    );
    after(SHELL_START_MS, start);
    after(limitMs, () => end("The command took too long."));
    return {
      ...pty,
      async write(data) {
        userTyped = true;
        await pty.write(data);
      },
      async close() {
        end("Cancelled.");
      },
    };
  }

  async function signInWithCommand(config: ServerConfig, provider: ServerProvider, cli: Login, onStep: (step: SignInStep) => void): Promise<SignInSession> {
    const account = provider.instanceId;
    const finish = async (error: string | null) => {
      if (error !== null) return onStep({ type: "failed", message: error });
      await refresh(account);
      // Some CLIs end without an error when the user leaves the login.
      const signedOut = find(await readConfig(), account).auth.status === "unauthenticated";
      onStep(signedOut ? { type: "failed", message: "The CLI is still signed out." } : { type: "done" });
    };
    const pty = await runInShell(config, account, cli, cli.login, SIGN_IN_MS, (output) => onStep({ type: "terminal", output }), (error) => {
      finish(error).catch((cause: unknown) => onStep({ type: "failed", message: cause instanceof Error ? cause.message : String(cause) }));
    });
    return {
      async reply({ terminal }) {
        if (terminal === undefined) throw new LocalChatError("invalid", "A sign-in takes terminal text only.");
        await pty.write(terminal);
      },
      cancel: () => pty.close(),
    };
  }

  /** Null removes the key. T3 keeps the value of each other secret, which comes back redacted. */
  async function writeCursorKey(account: string, key: string | null): Promise<void> {
    const config = await readConfig();
    const { driver } = find(config, account);
    if (driver !== "cursor") throw new LocalChatError("unsupported", `${account} is not a Cursor account.`);
    const stored = config.settings.providerInstances[id<never>(account)];
    const others = (stored?.environment ?? []).filter(({ name }) => name !== CURSOR_KEY);
    await connection.call(WS_METHODS.serverUpdateSettings, {
      patch: {},
      providerInstanceMutation: {
        operation: "upsert",
        instanceId: id(account),
        instance: {
          ...(stored ?? { driver }),
          ...(key === null ? {} : { enabled: true }),
          environment: key === null ? others : [...others, { name: id(CURSOR_KEY), value: key, sensitive: true }],
        },
      },
    });
  }

  /** An ACP agent names its own terminal login, and T3 runs it. Cursor's SDK gives an address, and waits for the browser. */
  async function signInWithAgent(account: string, onStep: (step: SignInStep) => void): Promise<SignInSession> {
    type AuthState = RpcStreamValue<typeof WS_METHODS.providerAuthSubscribe>;
    const instanceId = id<never>(account);
    let flowId: string | null = null;
    let interactionId: string | null = null;
    let inBrowser = false;
    let seen = 0;
    let ended = false;
    let stop = () => {};
    const end = (step: SignInStep) => {
      if (ended) return;
      ended = true;
      stop();
      onStep(step);
    };
    const cancel = async () => {
      if (ended || flowId === null) return;
      const running = flowId;
      end({ type: "failed", message: "Cancelled." });
      await connection.call(WS_METHODS.providerAuthCancel, { instanceId, flowId: running });
    };
    const onState = (state: AuthState) => {
      if (ended || flowId === null || state.flowId !== flowId) return;
      const { interaction } = state;
      if (interaction?.type === "terminal") {
        interactionId = interaction.id;
        // T3 sends the end of the whole output each time, and the offset of its last character.
        const offset = interaction.outputOffset ?? interaction.output.length;
        const fresh = Math.min(offset - seen, interaction.output.length);
        seen = offset;
        if (fresh > 0) onStep({ type: "terminal", output: interaction.output.slice(-fresh) });
      }
      if (interaction?.type === "browser" && interaction.id !== interactionId) {
        interactionId = interaction.id;
        inBrowser = true;
        onStep({ type: "browser", url: interaction.url });
      }
      if (state.phase === "succeeded") end({ type: "done" });
      if (state.phase === "failed" || state.phase === "cancelled") end({ type: "failed", message: state.message ?? "The sign-in ended." });
    };

    const methods = await new Promise<NonNullable<AuthState["methods"]>>((resolve, reject) => {
      const timer = setTimeout(() => reject(new LocalChatError("refused", "The agent did not list its sign-in methods.")), METHODS_MS);
      stop = connection.subscribe(
        WS_METHODS.providerAuthSubscribe,
        () => ({ instanceId }),
        (state) => {
          if (state.methods !== undefined) {
            clearTimeout(timer);
            resolve(state.methods);
          }
          onState(state);
        },
        (error) => {
          clearTimeout(timer);
          reject(error);
          if (flowId !== null) end({ type: "failed", message: error.message });
        },
      );
    }).catch((error: unknown) => {
      stop();
      throw error;
    });
    // Without a type, the agent signs in by itself, and can ask to open an address.
    const method = methods.find((entry) => entry.type === "terminal") ?? methods.find((entry) => entry.type === undefined || entry.type === "agent");
    if (!method) {
      stop();
      throw new LocalChatError("unsupported", `${account} has no sign-in that the engine can run. Sign in with the CLI itself, then refresh the account.`);
    }
    try {
      const state = await connection.call(WS_METHODS.providerAuthStart, { instanceId, methodId: method.id });
      flowId = state.flowId;
      onState(state);
    } catch (error) {
      stop();
      throw error;
    }
    return {
      async reply({ terminal, confirm }) {
        if (inBrowser && confirm !== undefined) {
          if (ended || flowId === null || interactionId === null) throw new LocalChatError("refused", "The sign-in is over.");
          await connection.call(WS_METHODS.providerAuthRespond, { instanceId, flowId, interactionId, response: { type: "browser", action: confirm ? "accept" : "decline" } });
          return;
        }
        if (terminal === undefined) throw new LocalChatError("invalid", "A sign-in takes terminal text only.");
        if (ended || flowId === null || interactionId === null || inBrowser) throw new LocalChatError("refused", "The sign-in terminal is not open.");
        await connection.call(WS_METHODS.providerAuthRespond, { instanceId, flowId, interactionId, response: { type: "terminal", data: terminal } });
      },
      cancel,
    };
  }

  return {
    list,
    refresh,

    watch(onChange, onError) {
      let last = "";
      let reading = false;
      let again = false;
      let stopped = false;
      const read = async () => {
        again = true;
        if (reading) return;
        reading = true;
        try {
          while (again && !stopped) {
            again = false;
            const accounts = await list();
            const now = JSON.stringify(accounts);
            if (now === last || stopped) continue;
            last = now;
            onChange(accounts);
          }
        } catch (error) {
          // The stream starts again after a reconnect, and its first event reads the list again.
          if (!(error instanceof LocalChatError && error.code === "disconnected")) throw error;
        } finally {
          reading = false;
        }
      };
      const fail = (error: LocalChatError) => {
        if (!stopped) onError(error);
      };
      const stop = connection.subscribe(WS_METHODS.subscribeServerConfig, () => ({}), () => void read().catch(fail), fail);
      return () => {
        stopped = true;
        stop();
      };
    },

    save: ({ account, driver, name, enabled, environment, config }) => ordered(async () => {
      const { providerInstances } = await connection.call(WS_METHODS.serverGetSettings, {});
      // What the caller leaves out stays, so a new name or a switch does not lose the account's folder or secrets.
      const stored = providerInstances[id<never>(account)];
      if (stored && stored.driver !== driver) throw new LocalChatError("invalid", `${account} is an account of ${stored.driver}.`);
      await connection.call(WS_METHODS.serverUpdateSettings, {
        patch: {},
        providerInstanceMutation: {
          operation: "upsert",
          instanceId: id(account),
          instance: {
            ...stored,
            driver: id(driver),
            enabled,
            ...(name === undefined ? {} : { displayName: name }),
            ...(environment === undefined
              ? {}
              : { environment: environment.map(({ name: variable, value, secret }) => ({ name: id(variable), value: typeof value === "string" ? value : { ...value, provider: id(value.provider) }, sensitive: secret })) }),
            ...(config === undefined ? {} : { config }),
          },
        },
      });
    }),

    remove: (account) => ordered(async () => {
      const config = await readConfig();
      find(config, account);
      const agent = registryAgent(config, account);
      await connection.call(WS_METHODS.serverUpdateSettings, {
        patch: {},
        providerInstanceMutation: { operation: "remove", instanceId: id(account) },
      });
      // T3 keeps the program while another account uses it. The account is gone, so files that stay are no failure.
      if (agent !== null) await connection.call(WS_METHODS.serverUninstallAcpRegistryManagedBinary, { agentId: id(agent) }).catch(() => {});
    }),

    setUsageAccess: (account, access) => ordered(async () => {
      if (access !== "allowed" && access !== "denied") throw new LocalChatError("invalid", `Usage access is allowed or denied, not ${JSON.stringify(access)}.`);
      const config = await readConfig();
      const { driver } = find(config, account);
      const stored = config.settings.providerInstances[id<never>(account)];
      await connection.call(WS_METHODS.serverUpdateSettings, {
        patch: {},
        providerInstanceMutation: { operation: "upsert", instanceId: id(account), instance: { ...(stored ?? { driver }), usageAccess: access } },
      });
    }),

    setApiKey: (account, key) => ordered(async () => {
      const value = key.trim();
      // The key goes into a header and a program's environment.
      if (!/^[\x21-\x7e]{1,4096}$/.test(value)) throw new LocalChatError("invalid", "This is not an API key.");
      await writeCursorKey(account, value);
    }),

    setColor: (account, color) => ordered(async () => {
      const accentColor = normalizeProviderAccentColor(color ?? undefined);
      if (color != null && !accentColor) throw new LocalChatError("invalid", "An account color is a value such as #1a2b3c.");
      const config = await readConfig();
      const { driver } = find(config, account);
      const { accentColor: _, ...stored } = config.settings.providerInstances[id<never>(account)] ?? { driver };
      await connection.call(WS_METHODS.serverUpdateSettings, {
        patch: {},
        providerInstanceMutation: { operation: "upsert", instanceId: id(account), instance: { ...stored, ...(accentColor ? { accentColor } : {}) } },
      });
    }),

    async modeLimits(account, folder) {
      return (await connection.call(WS_METHODS.serverGetProviderRuntimeModeLimits, { instanceId: id(account), cwd: folder })).limits;
    },

    async modelServers(account) {
      const { providers } = await connection.call(WS_METHODS.serverListAcpRegistryProviders, await agentInput(account));
      return providers.map(({ providerId, supported, required, current }) => ({
        id: providerId,
        protocols: supported,
        required,
        current: current && { protocol: current.apiType, address: current.baseUrl },
      }));
    },

    async setModelServer({ account, server, protocol, address, headers }) {
      const input = { ...(await agentInput(account)), providerId: server, apiType: protocol, baseUrl: address, ...(headers ? { headers } : {}) };
      await connection.call(WS_METHODS.serverSetAcpRegistryProvider, input);
    },

    async disableModelServer(account, server) {
      await connection.call(WS_METHODS.serverDisableAcpRegistryProvider, { ...(await agentInput(account)), providerId: server });
    },

    async acceptSignInAddress(account, addressId) {
      return (await connection.call(WS_METHODS.serverAcceptAcpRegistryUrlAuth, { instanceId: id(account), elicitationId: addressId })).accepted;
    },

    async canRemoveInstall(account) {
      if (!T3_INSTALLS.has(find(await readConfig(), account).driver)) return false;
      return new Promise((resolve, reject) => {
        const stop = connection.subscribe(
          WS_METHODS.providerInstallSubscribe,
          () => ({ instanceId: id(account) }),
          (state) => {
            stop();
            resolve(state.canRemove);
          },
          reject,
        );
      });
    },

    async removeInstall(account) {
      await connection.call(WS_METHODS.providerInstallRemove, { instanceId: id(account) }).catch(setupError);
    },
    async startInstall(account) {
      return toInstall(await connection.call(WS_METHODS.providerInstallStart, { instanceId: id(account) }).catch(setupError));
    },
    async cancelInstall(account, operation) {
      return toInstall(await connection.call(WS_METHODS.providerInstallCancel, { instanceId: id(account), operationId: operation }).catch(setupError));
    },
    watchInstall: (account, onChange, onError) =>
      connection.subscribe(WS_METHODS.providerInstallSubscribe, () => ({ instanceId: id(account) }), (state) => onChange(toInstall(state)), onError),
    async unfinishedSignIns(account) {
      // Only Codex can take one back (`CodexChatGptAuth.ts:1093`).
      if (find(await readConfig(), account).driver !== "codex") return [];
      let stop = () => {};
      let timer: NodeJS.Timeout | undefined;
      try {
        const methods = await new Promise<NonNullable<RpcStreamValue<typeof WS_METHODS.providerAuthSubscribe>["methods"]>>((resolve, reject) => {
          timer = setTimeout(() => reject(new LocalChatError("refused", "Codex did not list its ways to sign in.")), METHODS_MS);
          stop = connection.subscribe(
            WS_METHODS.providerAuthSubscribe,
            () => ({ instanceId: id(account) }),
            (state) => {
              if (state.methods?.length) resolve(state.methods);
            },
            reject,
          );
        });
        return methods.filter(({ canRemove }) => canRemove === true).map((method) => ({ id: method.id, name: method.name }));
      } finally {
        clearTimeout(timer);
        stop();
      }
    },
    async removeSignIn(account, signInId) {
      await connection.call(WS_METHODS.providerAuthRemoveMethod, { instanceId: id(account), methodId: signInId }).catch(setupError);
    },

    async setOrder(accounts) {
      context.accountOrder = accounts;
    },

    async searchRegistry(query) {
      const { agents } = await connection.call(WS_METHODS.serverSearchAcpRegistry, { query });
      return agents.map(({ id, name, version, description }) => ({ id, name, version, description }));
    },

    async startUpdate(account) {
      const config = await readConfig();
      const { driver, versionAdvisory } = find(config, account);
      // First, because T3 can report that a CLI cannot be updated while its update runs.
      const other = updates.get(account);
      if (other?.status === "running") return other;
      const agent = driver === "acpRegistry" ? registryAgent(config, account) : null;
      if (agent === null && versionAdvisory?.canUpdate !== true) throw new LocalChatError("unsupported", `The engine cannot update ${account}.`);
      const started: CliUpdate = { status: "running", message: null };
      updates.set(account, started);
      const update =
        agent !== null
          ? updateAgent(account, agent)
          : connection
              .call(WS_METHODS.serverUpdateProvider, { provider: driver, instanceId: id(account) })
              .then(({ providers }) => toUpdate(providers.find(({ instanceId }) => instanceId === account)));
      update.then(
        (ended) => updates.set(account, ended),
        (error: LocalChatError) => {
          // The update goes on in T3 without this connection, and T3 keeps its state.
          if (error.code === "disconnected") updates.delete(account);
          else updates.set(account, { status: UPDATE_BUSY.test(error.message) || error.message.includes("already running") ? "busy" : "failed", message: updateText(error.message) });
        },
      );
      return started;
    },

    async updateState(account) {
      return updates.get(account) ?? toUpdate(find(await readConfig(), account));
    },

    async signIn(account, onStep) {
      const config = await readConfig();
      const provider = find(config, account);
      if (provider.driver === "acpRegistry") return signInWithAgent(account, onStep);
      if (provider.driver === "cursor") {
        if (context.cursorSdkMissing) throw new LocalChatError("unsupported", "The Cursor SDK is not part of this app, and Cursor's browser sign-in needs it.");
        if (usesCursorKey(provider)) throw new LocalChatError("refused", "Remove the API key before you sign in with the browser.");
        return signInWithAgent(account, onStep);
      }
      const cli = LOGINS[provider.driver];
      if (!cli) throw new LocalChatError("unsupported", `The engine cannot sign in to ${provider.driver}.`);
      return signInWithCommand(config, provider, provider.driver === "antigravity" ? { ...cli, ...antigravity(config, account) } : cli, onStep);
    },

    async signOut(account) {
      const config = await readConfig();
      const provider = find(config, account);
      if (NEEDS_VENDOR_NAME.has(provider.driver)) {
        throw new LocalChatError("unsupported", `${provider.driver} signs out of one model vendor at a time, and T3 does not say which ones are signed in.`);
      }
      if (provider.driver === "acpRegistry") {
        if (!canSignOut(provider)) throw new LocalChatError("unsupported", `${account} has no sign-out of its own.`);
        // Right after a sign-in, T3 did not ask the agent yet whether it takes `logout`, and refuses the registry's call.
        const method = provider.auth.canLogout === true ? WS_METHODS.serverLogoutAcpRegistry : WS_METHODS.providerAuthLogout;
        await connection.call(method, { instanceId: id(account) });
        return;
      }
      if (usesCursorKey(provider)) return ordered(() => writeCursorKey(account, null));
      const cli = LOGINS[provider.driver];
      if (cli?.logout === undefined) {
        await connection.call(WS_METHODS.providerAuthLogout, { instanceId: id(account) });
        return;
      }
      const { logout } = cli;
      await new Promise<void>((resolve, reject) => {
        runInShell(config, account, cli, logout, SIGN_OUT_MS, () => {}, (error) =>
          error === null ? resolve() : reject(new LocalChatError("refused", `The sign-out failed. ${error}`)),
        ).catch(reject);
      });
      await refresh(account);
    },
  };
}
