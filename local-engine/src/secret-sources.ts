/** The programs that hold the user's secrets. T3 stores only where a secret is, and reads it when a CLI or a service needs it. */
import { join } from "node:path";
import type { Context } from "./context.ts";
import { inOrder } from "./in-order.ts";
import { readServiceEnv, SERVICE_ENV_FILE, type SidecarOptions } from "./sidecar.ts";
import {
  BUILT_IN_SECRET_PROVIDER_DRIVER_LIST,
  ChildProcess,
  ChildProcessSpawner,
  Effect,
  id,
  isSecretReference,
  Layer,
  Logger,
  ManagedRuntime,
  nodeCryptoLayer,
  nodeServicesLayer,
  SecretResolver,
  WS_METHODS,
  type RpcInput,
  type RpcSuccess,
} from "./t3.ts";
import { LocalChatError, type SecretReference, type SecretSource, type SecretSourcesApi, type SecretUse } from "./types.ts";

type Settings = RpcSuccess<typeof WS_METHODS.serverGetSettings>;
type Patch = RpcInput<typeof WS_METHODS.serverUpdateSettings>["patch"];

const invalid = (reason: string) => new LocalChatError("invalid", "The secret source is not valid.", { reason });

/** T3's rule for an account that goes to `op --account`. */
const ACCOUNT = /^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$/;
const REFERENCE = /^op:\/\/[^\r\n]{1,1019}$/;

const accountOf = ({ kind, config }: Settings["secretProviders"][never]): string | null => {
  const { account } = (config ?? {}) as { readonly account?: unknown };
  return kind === "one_password" && typeof account === "string" ? account : null;
};

/** Every setting that can read from a source, with the name that the user gave its owner. */
function uses(settings: Settings, source: string): readonly SecretUse[] {
  const found: SecretUse[] = [];
  const look = (area: SecretUse["area"], owner: string, field: string, value: unknown): void => {
    if (isSecretReference(value)) {
      if (value.provider === source) found.push({ area, owner, field });
    } else if (value !== null && typeof value === "object") {
      for (const [key, inner] of Object.entries(value)) look(area, owner, key, inner);
    }
  };
  for (const [key, { displayName, environment, config }] of Object.entries(settings.providerInstances)) {
    look("cli", displayName ?? key, "", config);
    for (const variable of environment ?? []) look("cli", displayName ?? key, variable.name, variable.value);
  }
  for (const [kind, host] of Object.entries(settings.sourceControlHosts)) look("git", kind, "", host);
  for (const item of Object.values(settings.usageLimitSources)) look("usage", item.label ?? item.url, "", item);
  for (const item of Object.values(settings.textGenerators)) look("textModel", item.label ?? item.baseUrl, "", item);
  for (const host of [...settings.easDeviceHosts, ...settings.simlockDeviceHosts]) look("devices", host.label, "", host);
  for (const [service, value] of Object.entries(settings.cloudSpeechCredentials)) look("voice", service, service, value);
  return found;
}

/** T3's own names, so a source that comes back under its old name finds its old references. */
function newId(name: string, taken: ReadonlySet<string>): string {
  const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 64).replace(/-$/, "");
  if (slug) {
    if (taken.has(slug)) throw invalid("taken");
    return slug;
  }
  for (let n = 1; ; n += 1) {
    const free = n === 1 ? "one-password" : `one-password-${n}`;
    if (!taken.has(free)) return free;
  }
}

/** Only the program that reads the secret gets the 1Password sign-in and the user's variables. */
const withSignIn = (server: Server | undefined) =>
  Layer.effect(
    ChildProcessSpawner.ChildProcessSpawner,
    Effect.map(ChildProcessSpawner.ChildProcessSpawner, (spawner) =>
      ChildProcessSpawner.make((command) => {
        if (server === undefined || command._tag !== "StandardCommand") return spawner.spawn(command);
        const env = { ...server.env, ...readServiceEnv(server.baseDir).onePassword };
        return spawner.spawn(ChildProcess.make(command.command, command.args, { ...command.options, env, extendEnv: true }));
      }),
    ),
  );

/** T3's own reader of secrets. T3 has no call that gives a value, so it runs here a second time. */
const createResolver = (settings: () => Promise<Settings>, server: Server | undefined) =>
  ManagedRuntime.make(
    SecretResolver.layer({ drivers: BUILT_IN_SECRET_PROVIDER_DRIVER_LIST, secretProviders: Effect.promise(async () => (await settings()).secretProviders) }).pipe(
      Layer.provide(withSignIn(server)),
      Layer.provide(Layer.mergeAll(nodeServicesLayer, nodeCryptoLayer)),
      // stdout belongs to `main.ts`.
      Layer.provideMerge(Logger.layer([])),
    ),
  );

type Server = Pick<SidecarOptions, "baseDir" | "env">;

export function createSecretSources({ connection }: Context, server?: Server): SecretSourcesApi {
  const baseDir = server?.baseDir;
  const settings = () => connection.call(WS_METHODS.serverGetSettings, {});
  const change = (source: string, entry: unknown) =>
    connection.call(WS_METHODS.serverUpdateSettings, { patch: { secretProviders: { [source]: entry } } as Patch });

  const ordered = inOrder();
  const resolver = createResolver(settings, server);
  // A user can paste the secret itself as a reference. It must not go to the program or into an error.
  const checked = ({ provider, reference }: SecretReference) => {
    if (typeof reference !== "string" || !REFERENCE.test(reference.trim())) throw invalid("reference");
    return { provider: id<never>(provider), reference: reference.trim() };
  };

  return {
    async list() {
      const current = await settings();
      const names = baseDir === undefined ? {} : readServiceEnv(baseDir).onePassword;
      const account = "OP_SERVICE_ACCOUNT_TOKEN" in names;
      const connect = "OP_CONNECT_HOST" in names || "OP_CONNECT_TOKEN" in names;
      return {
        sources: Object.entries(current.secretProviders).map(([source, entry]): SecretSource => ({
          id: source, name: entry.label, account: accountOf(entry), uses: uses(current, source),
        })),
        environmentFile: baseDir === undefined ? null : join(baseDir, SERVICE_ENV_FILE),
        signIn: account && connect ? "both" : account ? "service-account" : connect ? "connect" : null,
      };
    },

    async save({ id: known, name, account }) {
      const label = typeof name === "string" ? name.trim() : "";
      if (!label || label.length > 64) throw invalid("name");
      if (typeof account !== "string" || !ACCOUNT.test(account.trim())) throw invalid("account");
      await ordered(async () => {
        const { secretProviders } = await settings();
        if (known !== undefined && !Object.hasOwn(secretProviders, known)) throw new LocalChatError("not_found", "This secret source is not in the settings.");
        await change(known ?? newId(label, new Set(Object.keys(secretProviders))), { kind: "one_password", label, config: { account: account.trim() } });
      });
    },

    async remove(source) {
      await ordered(async () => {
        if (!Object.hasOwn((await settings()).secretProviders, source)) throw new LocalChatError("not_found", "This secret source is not in the settings.");
        await change(source, null);
      });
    },

    async check(reference) {
      const source = checked(reference);
      const answer = await connection.call(WS_METHODS.serverCheckSecretSource, { source });
      // The check is T3's way to take a changed secret (`SecretCheck.ts`), so the next CLI start asks again too.
      if (answer._tag === "Resolved") await resolver.runPromise(Effect.flatMap(SecretResolver.SecretResolver, (service) => service.invalidate([source])));
      return { problem: answer._tag === "Resolved" ? null : answer.detail };
    },

    async read(references, { fresh = false } = {}) {
      const wanted = references.map(checked);
      return resolver.runPromise(
        Effect.gen(function* () {
          const service = yield* SecretResolver.SecretResolver;
          const values = yield* service.read(wanted, { fresh });
          const names = yield* Effect.forEach(wanted, ({ provider }) => service.label(provider));
          // T3 also takes a blank answer as unreadable (`ProviderInstanceRegistry.ts`, `readInstanceSecrets`).
          return values.map((value, index) => ({ value: value?.trim() ? value : null, source: names[index]! }));
        }),
      );
    },
  };
}
