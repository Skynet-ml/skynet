/** One authenticated WebSocket to a T3 server, with reconnect. Feature files use only this class. */
import {
  AuthAdministrativeClientScopes,
  AuthStandardClientScopes,
  CLIENT_CAPABILITIES_QUERY_PARAM,
  Cause,
  Effect,
  Exit,
  HTTP_USAGE_LIMIT_SOURCES_CAPABILITY,
  Layer,
  ORCHESTRATION,
  ORCHESTRATION_PROTOCOL_QUERY_PARAM,
  ORCHESTRATION_PROTOCOL_VERSION,
  SETTINGS_SECRET_REFERENCES_CAPABILITY,
  RpcClient,
  RpcSerialization,
  Schedule,
  Scope,
  Socket,
  Stream,
  bootstrapRemoteBearerSession,
  layerRemoteHttpClient,
  makeRpcClient,
  resolveRemoteWebSocketConnectionUrl,
  type RpcInput,
  type RpcStreamValue,
  type RpcSuccess,
  type StreamTag,
  type T3Command,
  type UnaryTag,
  type WsRpcProtocolClient,
} from "./t3.ts";
import { checkSignOut } from "./sign-out-gate.ts";
import { LocalChatError, type ConnectionState, type Unsubscribe } from "./types.ts";

export interface ConnectOptions {
  readonly httpBaseUrl: string;
  /** `Sidecar.bootstrapToken`, or a pairing token. A function gives the token of now for each sign-in. */
  readonly credential: string | (() => string);
  /** Needs the right to link this computer with T3 Connect. */
  readonly linksComputer?: boolean;
}

const MAX_RETRIES = 5;
/** A stream that lived this long was healthy, so its next failure starts a new count. */
const STABLE_MS = 30_000;
const UNREACHABLE: ReadonlySet<string> = new Set(["RpcClientError", "RemoteEnvironmentAuthFetchError", "RemoteEnvironmentAuthTimeoutError"]);

type AnyMethod = (input: unknown) => never;

export class T3Connection {
  #httpBaseUrl: string;
  #credential: ConnectOptions["credential"];
  #linksComputer: boolean;
  #bearer = "";
  #client: WsRpcProtocolClient | undefined;
  #scope: Scope.Closeable | undefined;
  #state: ConnectionState = "connecting";
  #listeners = new Set<(state: ConnectionState) => void>();
  #closed = false;
  #refusal: LocalChatError | undefined;
  #retries = 0;

  private constructor(options: ConnectOptions) {
    this.#httpBaseUrl = options.httpBaseUrl;
    this.#credential = options.credential;
    this.#linksComputer = options.linksComputer ?? false;
  }

  static async connect(options: ConnectOptions): Promise<T3Connection> {
    const connection = new T3Connection(options);
    await connection.#signIn();
    await connection.#open();
    return connection;
  }

  get state(): ConnectionState {
    return this.#state;
  }

  /** For T3's plain HTTP routes. Secret: never send it to a browser. */
  get http(): { readonly baseUrl: string; readonly authorization: string } {
    return { baseUrl: this.#httpBaseUrl, authorization: `Bearer ${this.#bearer}` };
  }

  onState(listener: (state: ConnectionState) => void): Unsubscribe {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  }

  /** One request. It fails at once with `disconnected` while the socket is down; it is never replayed. */
  async call<T extends UnaryTag>(tag: T, input: RpcInput<T>): Promise<RpcSuccess<T>> {
    checkSignOut(input);
    const client = this.#client;
    if (!client) throw this.#refusal ?? new LocalChatError("disconnected", "The T3 server is not connected.");
    const method = client[tag] as unknown as AnyMethod;
    return run(method(input) as Effect.Effect<RpcSuccess<T>, unknown>);
  }

  /** Commits one orchestration command. Success means "stored", not "finished". */
  command(command: T3Command): Promise<{ readonly sequence: number }> {
    return this.call(ORCHESTRATION.dispatchCommand, command as RpcInput<typeof ORCHESTRATION.dispatchCommand>);
  }

  /**
   * Follows a stream and subscribes again after each reconnect. `input` runs for each
   * subscription, so it can carry the last cursor. The next item waits for `onItem`.
   * A refusal by the server ends it with `onError`, unless `retry` accepts the error: then it
   * subscribes again a few times first. An exception in `onItem` or `input` counts as a refusal.
   */
  subscribe<T extends StreamTag>(
    tag: T,
    input: () => RpcInput<T>,
    onItem: (item: RpcStreamValue<T>) => void | Promise<void>,
    onError: (error: LocalChatError) => void,
    retry: (error: LocalChatError) => boolean = () => false,
  ): Unsubscribe {
    const abort = new AbortController();
    void (async () => {
      let failures = 0;
      while (!abort.signal.aborted) {
        const client = this.#client;
        if (!client) {
          if (this.#refusal) return onError(this.#refusal);
          if (this.#closed) return;
          await this.#nextState(abort.signal);
          continue;
        }
        const method = client[tag] as unknown as AnyMethod;
        let stream: Stream.Stream<RpcStreamValue<T>, unknown>;
        try {
          stream = method(input()) as Stream.Stream<RpcStreamValue<T>, unknown>;
        } catch (cause) {
          return onError(cause instanceof LocalChatError ? cause : new LocalChatError("invalid", "The request does not fit.", { cause }));
        }
        const startedAt = Date.now();
        const exit = await Effect.runPromiseExit(
          Stream.runForEach(stream, (item) =>
            Effect.promise(async () => {
              if (!abort.signal.aborted) await onItem(item);
            }),
          ),
          { signal: abort.signal },
        );
        if (abort.signal.aborted) return;
        if (this.#client !== client || !this.#client) continue;
        if (Exit.isFailure(exit)) {
          const error = toError(exit.cause);
          if (error.code !== "disconnected") {
            if (Date.now() - startedAt > STABLE_MS) failures = 0;
            const again = failures < MAX_RETRIES && retry(error);
            console.warn(`T3 stream ${tag} failed${again ? ", trying again" : ""}: ${describe(error)}`);
            if (!again) return onError(error);
            await new Promise((resolve) => setTimeout(resolve, 250 * 2 ** failures++));
            continue;
          }
        }
        // The socket close may arrive just after the stream end.
        await new Promise((resolve) => setTimeout(resolve, 250));
      }
    })();
    return () => abort.abort();
  }

  async close(): Promise<void> {
    this.#closed = true;
    this.#client = undefined;
    this.#setState("closed");
    const scope = this.#scope;
    this.#scope = undefined;
    if (scope) await Effect.runPromise(Scope.close(scope, Exit.void));
  }

  /** T3 keeps one session for each bootstrap token: signing in ends the session of an earlier client. */
  async #signIn(): Promise<void> {
    const session = await run(
      bootstrapRemoteBearerSession({
        httpBaseUrl: this.#httpBaseUrl,
        credential: typeof this.#credential === "function" ? this.#credential() : this.#credential,
        scopes: this.#linksComputer ? AuthAdministrativeClientScopes : AuthStandardClientScopes,
        clientMetadata: { label: "Skynet" },
      }).pipe(Effect.provide(layerRemoteHttpClient(fetch))),
    );
    this.#bearer = session.access_token;
  }

  async #open(): Promise<void> {
    // The ticket goes in the URL, so the same code works in Node and in a browser.
    const ticketUrl = await run(
      resolveRemoteWebSocketConnectionUrl({
        wsBaseUrl: this.#httpBaseUrl.replace(/^http/, "ws"),
        httpBaseUrl: this.#httpBaseUrl,
        bearerToken: this.#bearer,
      }).pipe(Effect.provide(layerRemoteHttpClient(fetch))),
    );
    const url = new URL(ticketUrl);
    url.searchParams.set(ORCHESTRATION_PROTOCOL_QUERY_PARAM, String(ORCHESTRATION_PROTOCOL_VERSION));
    // Without these T3 shows a secret reference as a stored value, and the next save would lose it.
    url.searchParams.set(CLIENT_CAPABILITIES_QUERY_PARAM, [SETTINGS_SECRET_REFERENCES_CAPABILITY, HTTP_USAGE_LIMIT_SOURCES_CAPABILITY].join(","));

    const scope = await Effect.runPromise(Scope.make());
    let opened: () => void = () => {};
    let failed: () => void = () => {};
    let lost = false;
    const ready = new Promise<void>((resolve, reject) => {
      opened = resolve;
      failed = () => reject(new LocalChatError("disconnected", "The T3 server closed the connection."));
    });
    ready.catch(() => {});
    const hooks = RpcClient.ConnectionHooks.of({
      onConnect: Effect.sync(() => opened()),
      onDisconnect: Effect.sync(() => {
        lost = true;
        failed();
        void this.#lost(scope);
      }),
    });
    const protocol = Layer.effect(
      RpcClient.Protocol,
      RpcClient.makeProtocolSocket({ retryTransientErrors: false, retryPolicy: Schedule.recurs(0) }),
    ).pipe(
      Layer.provide(
        Layer.mergeAll(
          Socket.layerWebSocket(url.toString(), { openTimeout: "15 seconds" }).pipe(
            Layer.provide(Socket.layerWebSocketConstructorGlobal),
          ),
          RpcSerialization.layerJson,
          Layer.succeed(RpcClient.ConnectionHooks, hooks),
        ),
      ),
    );
    try {
      const client = await Effect.runPromise(
        Layer.buildWithScope(protocol, scope).pipe(
          Effect.flatMap((context) => makeRpcClient.pipe(Effect.provide(context))),
          Effect.provideService(Scope.Scope, scope),
        ),
      );
      await ready;
      if (this.#closed) throw new LocalChatError("disconnected", "The connection was closed.");
      if (lost) throw new LocalChatError("disconnected", "The T3 server closed the connection.");
      this.#scope = scope;
      this.#client = client;
      this.#retries = 0;
      this.#setState("connected");
    } catch (error) {
      await Effect.runPromise(Scope.close(scope, Exit.void));
      throw error;
    }
  }

  async #lost(scope: Scope.Closeable): Promise<void> {
    if (this.#scope !== scope) return;
    this.#scope = undefined;
    this.#client = undefined;
    this.#setState("connecting");
    void Effect.runPromise(Scope.close(scope, Exit.void));
    while (!this.#closed && !this.#client) {
      await new Promise((resolve) => setTimeout(resolve, Math.min(250 * 2 ** this.#retries++, 10_000)));
      if (this.#closed) return;
      try {
        await this.#open();
      } catch (error) {
        const reason = rejectedSession(error);
        if (reason === "session_revoked") return this.#refuse("Another client signed in to this T3 server with the same token.");
        if (reason) await this.#signIn().catch((cause) => rejectedSession(cause) && this.#refuse("The T3 server refused the sign-in."));
      }
    }
  }

  #refuse(message: string): void {
    this.#refusal = new LocalChatError("refused", message);
    this.#closed = true;
    this.#setState("closed");
  }

  #setState(state: ConnectionState): void {
    this.#state = state;
    for (const listener of [...this.#listeners]) listener(state);
  }

  #nextState(signal: AbortSignal): Promise<void> {
    return new Promise((resolve) => {
      const stop = this.onState(() => done());
      const done = () => {
        stop();
        signal.removeEventListener("abort", done);
        resolve();
      };
      signal.addEventListener("abort", done);
    });
  }
}

/** Why T3 rejected our sign-in, or undefined for every other failure. */
function rejectedSession(error: unknown): string | undefined {
  const cause = error instanceof LocalChatError ? (error.cause as { _tag?: string; credentialFailureReason?: string; reason?: string }) : undefined;
  return cause?._tag === "EnvironmentAuthInvalidError" ? (cause.credentialFailureReason ?? cause.reason) : undefined;
}

/** The tag and message of an error and of what caused it, for the log. */
function describe(error: LocalChatError): string {
  const parts: string[] = [];
  let next: unknown = error;
  for (let depth = 0; depth < 5 && next !== null && typeof next === "object"; depth++) {
    const { _tag, name, message, cause } = next as { _tag?: string; name?: string; message?: string; cause?: unknown };
    parts.push(`${_tag ?? name ?? "Error"}: ${message ?? ""}`);
    next = cause;
  }
  return parts.join(" <- ").slice(0, 1000);
}

async function run<A>(effect: Effect.Effect<A, unknown>): Promise<A> {
  const exit = await Effect.runPromiseExit(effect);
  if (Exit.isSuccess(exit)) return exit.value;
  throw toError(exit.cause);
}

function toError(cause: Cause.Cause<unknown>): LocalChatError {
  const error = Cause.squash(cause) as { _tag?: string; message?: string };
  if (error instanceof LocalChatError) return error;
  const tag = error?._tag ?? "";
  const code = UNREACHABLE.has(tag) || Cause.hasInterruptsOnly(cause) ? "disconnected" : "refused";
  return new LocalChatError(code, error?.message || tag || "The T3 server failed.", { cause: error, ...(tag ? { t3Tag: tag } : {}) });
}
