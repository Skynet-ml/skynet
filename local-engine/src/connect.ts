/**
 * T3 Connect for this computer: sign-in, the link, its choices, and the devices that come through it.
 * The addresses come from the settings of the engine and are empty by default. Without them nothing leaves this computer.
 * T3's own clients do the same steps in `client-runtime/src/cloudLink.ts`, and its command does the same sign-in.
 */
import { readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import type { Context } from "./context.ts";
import { iso, postToEngine, readFromEngine } from "./engine-http.ts";
import {
  WS_METHODS,
  cloudChangeReplacesLink,
  isManagedTunnelActive,
  t3ConnectMcpUrl,
  type AuthConnectDevice,
  type AuthPairingLink,
  type RpcStreamValue,
  type T3LinkState,
} from "./t3.ts";
import { LocalChatError, type ConnectAccess, type ConnectApi, type ConnectDevice, type ConnectLink, type ConnectSignIn, type ConnectState } from "./types.ts";

type AccessEvent = RpcStreamValue<typeof WS_METHODS.subscribeAuthAccess>;

export interface ConnectConfig {
  readonly relayUrl: string;
  /** Origin of the sign-in server. */
  readonly signInUrl: string;
  readonly clientId: string;
}

const REQUEST_MS = 10_000;
/** The service makes the public address in this call. */
const LINK_MS = 120_000;
const REFRESH_EARLY_MS = 5 * 60_000;
const SCOPE = "openid profile email offline_access";
const DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code";

/** The three values that T3 itself reads. One that is missing or does not fit means: not set up. */
export function connectConfig(env: Readonly<Record<string, string | undefined>>): ConnectConfig | undefined {
  const relay = URL.parse(env["T3CODE_RELAY_URL"]?.trim() ?? "");
  const clientId = env["T3CODE_CLERK_CLI_OAUTH_CLIENT_ID"]?.trim();
  const [kind, stage, code] = (env["T3CODE_CLERK_PUBLISHABLE_KEY"]?.trim() ?? "").split("_");
  if (relay?.protocol !== "https:" || !clientId || kind !== "pk" || !stage || !code) return undefined;
  // Clerk's public key is the address of its server and a `$`.
  const signIn = URL.parse(`https://${Buffer.from(code, "base64").toString("utf8").replace(/\$$/, "")}`);
  if (!signIn || signIn.pathname !== "/") return undefined;
  return { relayUrl: relay.origin, signInUrl: signIn.origin, clientId };
}

interface Token {
  readonly access: string;
  readonly refresh: string;
  readonly expiresAt: number;
  readonly account: string | null;
}

interface Saved {
  readonly token?: Token;
  readonly liveActivities?: boolean;
}

function read(file: string): Saved {
  try {
    const { token, liveActivities } = JSON.parse(readFileSync(file, "utf8")) as Saved;
    const fits = typeof token?.access === "string" && typeof token.refresh === "string" && typeof token.expiresAt === "number";
    return { ...(fits ? { token } : {}), ...(typeof liveActivities === "boolean" ? { liveActivities } : {}) };
  } catch {
    return {};
  }
}

const refuse = (reason: string, message: string) => new LocalChatError("refused", message, { reason });
const serviceFailed = (status?: number) => refuse("service", status === undefined ? "The service did not answer." : `The service refused the request (${status}).`);

interface Answer {
  readonly status: number;
  readonly body: Record<string, unknown>;
}

/** An error never holds the request or the answer: both can hold a key. */
async function send(url: string, init: RequestInit, limit = REQUEST_MS, signal?: AbortSignal): Promise<Answer> {
  try {
    const timeout = AbortSignal.timeout(limit);
    const response = await fetch(url, { ...init, redirect: "error", signal: signal ? AbortSignal.any([signal, timeout]) : timeout });
    const text = await response.text();
    let body: unknown;
    try {
      body = JSON.parse(text);
    } catch {
      if (response.ok) throw serviceFailed(response.status);
    }
    return { status: response.status, body: typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {} };
  } catch (error) {
    throw error instanceof LocalChatError ? error : serviceFailed();
  }
}

const form = (values: Record<string, string>): RequestInit => ({ method: "POST", body: new URLSearchParams(values) });
const isOk = ({ status }: Answer) => status >= 200 && status < 300;
const isTemporary = (status: number) => status >= 500 || status === 408 || status === 429;

/** The name in the sign-in answer. It is only shown. */
function accountOf(idToken: unknown): string | null {
  try {
    const claims = JSON.parse(Buffer.from(String(idToken).split(".")[1] ?? "", "base64url").toString("utf8")) as Record<string, unknown>;
    return [claims["email"], claims["preferred_username"], claims["sub"]].find((value): value is string => typeof value === "string" && value !== "") ?? null;
  } catch {
    return null;
  }
}

function toToken({ body }: Answer, before?: Token): Token {
  const { access_token: access, refresh_token: refresh, expires_in: seconds, id_token: idToken } = body;
  if (typeof access !== "string" || typeof seconds !== "number") throw serviceFailed(200);
  return { access, refresh: typeof refresh === "string" ? refresh : (before?.refresh ?? ""), expiresAt: Date.now() + seconds * 1000, account: accountOf(idToken) ?? before?.account ?? null };
}

const deviceOf = (client: AuthConnectDevice["client"]) => ({ ...(client?.label ? { label: client.label } : {}), ...(client?.os ? { os: client.os } : {}) });

const toWaiting = ({ id, connectDeviceRequest: request }: AuthPairingLink): ConnectDevice[] =>
  request ? [{ id, code: request.verificationCode, ...deviceOf(request.client) }] : [];

const toTrusted = (device: AuthConnectDevice): ConnectDevice => ({ id: device.proofKeyThumbprint, code: device.verificationCode, ...deviceOf(device.client), approvedAt: iso(device.approvedAt) });

function toLink(state: T3LinkState, liveActivities: boolean): ConnectLink | null {
  if (!state.linked) return null;
  const toolsUrl = t3ConnectMcpUrl({ thisMachine: true, tunnelHostname: state.tunnelHostname, relayEndpoint: undefined });
  const { reachability: reach } = state;
  return {
    revoked: state.linkRevoked === true,
    tunnel: isManagedTunnelActive(state, undefined),
    publish: state.publishAgentActivity,
    holdWebhooks: state.holdWebhooksWhileOffline ?? null,
    liveActivities,
    address: toolsUrl && new URL(toolsUrl).origin,
    toolsUrl,
    reach: reach ? { status: reach.status, checkedAt: String(reach.checkedAt), ...(reach.status === "unreachable" ? { cause: reach.cause } : {}) } as ConnectLink["reach"] : null,
  };
}

/** Without `file`, the sign-in lasts until the engine stops. */
export function createConnect({ connection }: Pick<Context, "connection">, config?: ConnectConfig, file?: string): { readonly api: ConnectApi; close(): void } {
  let saved: Saved = file ? read(file) : {};
  let asked: Extract<ConnectSignIn, { status: "waiting" }> | undefined;
  let signingIn: AbortController | undefined;
  let link: ConnectLink | null | undefined;
  let linkReads = 0;
  let last: Promise<unknown> = Promise.resolve();
  const listeners = new Set<{ tell(): void; readDevices(): void }>();
  const tell = () => [...listeners].forEach((one) => one.tell());

  const save = (next: Saved) => {
    saved = next;
    if (!file) return;
    if (!next.token && next.liveActivities === undefined) return rmSync(file, { force: true });
    writeFileSync(`${file}.new`, JSON.stringify(next), { mode: 0o600 });
    renameSync(`${file}.new`, file);
  };
  const withoutToken = ({ token: _token, ...rest }: Saved): Saved => rest;

  /** One change at a time: two together could leave a link that nobody chose. */
  const inOrder = <T>(work: () => Promise<T>): Promise<T> => {
    const next = last.then(work, work);
    last = next.catch(() => undefined);
    return next;
  };

  const needConfig = (): ConnectConfig => {
    if (!config) throw new LocalChatError("unsupported", "This build has no address of the service.", { reason: "not_set_up" });
    return config;
  };

  const readLink = async (): Promise<T3LinkState> => {
    const turn = ++linkReads;
    const state = await readFromEngine<T3LinkState>(connection, "/api/connect/link-state");
    if (turn === linkReads) {
      link = toLink(state, saved.liveActivities ?? true);
      tell();
    }
    return state;
  };

  /** Clerk ends the old key at each refresh, so only `inOrder` work calls it. */
  const accessToken = async (): Promise<string> => {
    const { signInUrl, clientId } = needConfig();
    const { token } = saved;
    if (!token) throw refuse("signed_out", "Sign in first.");
    if (token.expiresAt - REFRESH_EARLY_MS > Date.now()) return token.access;
    const answer = await send(`${signInUrl}/oauth/token`, form({ grant_type: "refresh_token", refresh_token: token.refresh, client_id: clientId }));
    if (saved.token !== token) throw refuse("signed_out", "Sign in first.");
    if (isOk(answer)) {
      const next = toToken(answer, token);
      save({ ...saved, token: next });
      return next.access;
    }
    if (isTemporary(answer.status)) throw serviceFailed(answer.status);
    save(withoutToken(saved));
    tell();
    throw refuse("signed_out", "The sign-in ended. Sign in again.");
  };

  const relay = async (token: string, method: string, path: string, body?: unknown, limit?: number): Promise<Record<string, unknown>> => {
    const answer = await send(
      `${needConfig().relayUrl}${path}`,
      { method, headers: { authorization: `Bearer ${token}`, ...(body === undefined ? {} : { "content-type": "application/json" }) }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) },
      limit,
    );
    if (isOk(answer)) return answer.body;
    if (answer.body["code"] === "environment_link_limit_exceeded") throw refuse("tunnel_limit", "This account has no public address left.");
    throw serviceFailed(answer.status);
  };

  const environmentId = async (): Promise<string> => (await connection.call(WS_METHODS.serverGetConfig, {})).environment.environmentId;

  /** T3 starts a program of Cloudflare for the public address. It can need a download, which the user must agree to. */
  const prepareTunnel = async (download: boolean): Promise<void> => {
    const { status } = await connection.call(WS_METHODS.cloudGetRelayClientStatus, {});
    if (status === "available") return;
    if (status === "unsupported") throw refuse("tunnel_program_unsupported", "The tunnel program does not run on this computer.");
    if (!download) throw refuse("tunnel_program_missing", "The tunnel program is not on this computer.");
    await new Promise<void>((resolve, reject) => {
      const stop = connection.subscribe(
        WS_METHODS.cloudInstallRelayClient,
        () => ({}),
        (event) => {
          if (event.type !== "complete") return;
          queueMicrotask(() => stop());
          if (event.status.status === "available") resolve();
          else reject(refuse("tunnel_program_failed", "The tunnel program is not ready."));
        },
        () => reject(refuse("tunnel_program_failed", "T3 could not install the tunnel program.")),
      );
    });
  };

  const makeLink = async (tunnel: boolean, download: boolean): Promise<void> => {
    const { relayUrl } = needConfig();
    if (tunnel) await prepareTunnel(download);
    const id = await environmentId();
    const token = await accessToken();
    const httpBaseUrl = connection.http.baseUrl;
    const { hostname, port } = new URL(httpBaseUrl);
    const providerKind = tunnel ? "cloudflare_tunnel" : "manual";
    const wants = { notificationsEnabled: true, liveActivitiesEnabled: true, managedTunnelsEnabled: tunnel };
    const { challenge } = await relay(token, "POST", "/v1/client/environment-link-challenges", wants);
    const proof = await postToEngine(connection, "/api/connect/link-proof", {
      challenge,
      relayIssuer: relayUrl,
      endpoint: { httpBaseUrl, wsBaseUrl: httpBaseUrl.replace(/^http/, "ws"), providerKind },
      origin: { localHttpHost: hostname, localHttpPort: Number(port) },
    });
    const made = await relay(token, "POST", "/v1/client/environment-links", { proof, ...wants }, LINK_MS);
    if (made["environmentId"] !== id || (made["endpoint"] as { providerKind?: unknown } | undefined)?.providerKind !== providerKind) throw serviceFailed(200);
    const { relayIssuer, cloudUserId, environmentCredential, cloudMintPublicKey, endpointRuntime } = made;
    await postToEngine(connection, "/api/connect/relay-config", { relayUrl, relayIssuer, cloudUserId, environmentCredential, cloudMintPublicKey, endpointRuntime });
    // A new link has them on.
    save({ ...saved, liveActivities: true });
  };

  const unlink = async (): Promise<void> => {
    const id = await environmentId();
    // The key before the link: a failed sign-in must not stop the unlink.
    const token = await accessToken().catch(() => undefined);
    await postToEngine(connection, "/api/connect/unlink", {});
    save({ ...(saved.token ? { token: saved.token } : {}) });
    const kept = () => refuse("kept_by_service", "It is off here, but the service still lists this computer.");
    if (token === undefined) throw kept();
    await relay(token, "DELETE", `/v1/client/environment-links/${encodeURIComponent(id)}`).catch(() => {
      throw kept();
    });
  };

  const setAccess = async ({ tunnel, publish, holdWebhooks, download }: ConnectAccess): Promise<void> => {
    const flags = [tunnel, publish, holdWebhooks ?? false, download ?? false];
    if (!flags.every((flag) => typeof flag === "boolean")) throw new LocalChatError("invalid", "The choice does not fit.");
    try {
      const state = await readLink();
      if (!tunnel && !publish) {
        if (state.linked) await unlink();
        return;
      }
      needConfig();
      if (cloudChangeReplacesLink(state, undefined, { managedTunnel: tunnel, publish })) await makeLink(tunnel, download ?? false);
      await postToEngine(connection, "/api/connect/preferences", { publishAgentActivity: publish, ...(holdWebhooks === undefined ? {} : { holdWebhooksWhileOffline: holdWebhooks }) });
    } finally {
      // A failed change can be half done.
      await readLink().catch(() => undefined);
    }
  };

  /** Waits until the user allowed it in the browser. Only the newest sign-in may write. */
  const follow = async (deviceCode: string, seconds: number, control: AbortController): Promise<void> => {
    const { signInUrl, clientId } = needConfig();
    let wait = seconds * 1000;
    try {
      while (asked && Date.now() < Date.parse(asked.expiresAt)) {
        await new Promise<void>((resolve) => {
          const timer = setTimeout(resolve, wait);
          control.signal.addEventListener("abort", () => (clearTimeout(timer), resolve()), { once: true });
        });
        if (control.signal.aborted) return;
        const answer = await send(`${signInUrl}/oauth/token`, form({ grant_type: DEVICE_GRANT, device_code: deviceCode, client_id: clientId }), REQUEST_MS, control.signal).catch(() => undefined);
        if (control.signal.aborted) return;
        if (answer && isOk(answer)) {
          save({ ...saved, token: toToken(answer) });
          return;
        }
        const error = answer?.body["error"];
        if (error === "authorization_pending") continue;
        if (answer && error !== "slow_down" && !isTemporary(answer.status)) return;
        wait += 5000;
      }
    } catch {
      // An answer that does not fit ends this sign-in.
    } finally {
      if (signingIn === control) {
        signingIn = undefined;
        asked = undefined;
        tell();
      }
    }
  };

  const stopSignIn = () => {
    signingIn?.abort();
    signingIn = undefined;
    asked = undefined;
  };

  const state = (approveDevices: boolean, waiting: readonly ConnectDevice[], trusted: readonly ConnectDevice[]): ConnectState => ({
    configured: config !== undefined,
    service: config ? new URL(config.relayUrl).host : null,
    signInHost: config ? new URL(config.signInUrl).host : null,
    signIn: asked ?? (saved.token ? { status: "signed_in", account: saved.token.account } : { status: "signed_out" }),
    link: link ?? null,
    approveDevices,
    waiting,
    trusted,
  });

  const idOf = (id: string): string => {
    if (!id) throw new LocalChatError("invalid", "The id is empty.");
    return id;
  };
  const changeDevice = async (path: string, body: unknown, done: "approved" | "revoked") => {
    const answer = await postToEngine<Record<string, unknown>>(connection, path, body);
    // Only the first message of the access stream has the trusted devices.
    for (const one of [...listeners]) one.readDevices();
    if (answer[done] !== true) throw new LocalChatError("not_found", "This device does not wait or is not trusted.");
  };

  const api: ConnectApi = {
    watch(onChange, onError) {
      let waiting: Map<string, ConnectDevice> | undefined;
      let trusted: ConnectDevice[] = [];
      let approveDevices: boolean | undefined;
      let lastText = "";
      let ended = false;
      let stopDevices = () => {};
      let stopSettings = () => {};
      const one = {
        tell() {
          if (ended || !waiting || link === undefined || approveDevices === undefined) return;
          const next = state(approveDevices, [...waiting.values()], trusted);
          const text = JSON.stringify(next);
          if (text === lastText) return;
          lastText = text;
          onChange(next);
        },
        readDevices() {
          stopDevices();
          stopDevices = connection.subscribe(
            WS_METHODS.subscribeAuthAccess,
            () => ({}),
            (event: AccessEvent) => {
              if (event.type === "snapshot") {
                waiting = new Map(event.payload.pairingLinks.flatMap(toWaiting).map((device) => [device.id, device]));
                trusted = (event.payload.connectDevices ?? []).map(toTrusted);
              } else if (event.type === "pairingLinkUpserted") {
                for (const device of toWaiting(event.payload)) waiting?.set(device.id, device);
              } else if (event.type === "pairingLinkRemoved") waiting?.delete(event.payload.id);
              else return;
              one.tell();
            },
            fail,
          );
        },
      };
      const stop = () => {
        ended = true;
        listeners.delete(one);
        stopDevices();
        stopSettings();
      };
      const fail = (error: LocalChatError) => {
        if (ended) return;
        stop();
        onError(error);
      };
      listeners.add(one);
      one.readDevices();
      stopSettings = connection.subscribe(
        WS_METHODS.subscribeServerConfig,
        () => ({}),
        (event) => {
          if (event.type === "snapshot") approveDevices = event.config.settings.requireConnectDeviceApproval;
          else if (event.type === "settingsUpdated") approveDevices = event.payload.settings.requireConnectDeviceApproval;
          else return;
          one.tell();
        },
        fail,
      );
      readLink().catch((error: unknown) => fail(error instanceof LocalChatError ? error : new LocalChatError("disconnected", "T3 did not answer.")));
      return stop;
    },
    async signIn() {
      const { signInUrl, clientId } = needConfig();
      stopSignIn();
      const control = new AbortController();
      signingIn = control;
      const answer = await send(`${signInUrl}/oauth/device_authorization`, form({ client_id: clientId, scope: SCOPE }), REQUEST_MS, control.signal).catch((error: unknown) => {
        if (control.signal.aborted) return undefined;
        throw error;
      });
      if (!answer || control.signal.aborted) return;
      const { device_code: deviceCode, user_code: code, verification_uri: plain, verification_uri_complete: full, expires_in: seconds, interval } = answer.body;
      const url = typeof full === "string" ? full : plain;
      if (!isOk(answer) || typeof deviceCode !== "string" || typeof code !== "string" || typeof url !== "string" || URL.parse(url)?.protocol !== "https:" || typeof seconds !== "number") throw serviceFailed(answer.status);
      asked = { status: "waiting", code, url, expiresAt: new Date(Date.now() + seconds * 1000).toISOString() };
      tell();
      void follow(deviceCode, typeof interval === "number" ? interval : 5, control);
    },
    async cancelSignIn() {
      stopSignIn();
      tell();
    },
    signOut: () => {
      stopSignIn();
      return inOrder(async () => {
        save(withoutToken(saved));
        tell();
      });
    },
    setAccess: (access) => inOrder(() => setAccess(access)),
    setLiveActivities: (enabled) =>
      inOrder(async () => {
        if (typeof enabled !== "boolean") throw new LocalChatError("invalid", "The choice does not fit.");
        const { ok } = await postToEngine<{ ok: boolean }>(connection, "/api/connect/live-activity-preference", { liveActivitiesEnabled: enabled });
        if (!ok) throw refuse("not_linked", "This computer has no link.");
        save({ ...saved, liveActivities: enabled });
        await readLink();
      }),
    async check() {
      await postToEngine(connection, "/api/connect/reachability", {});
      await readLink();
    },
    async setDeviceApproval(required) {
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { requireConnectDeviceApproval: required } });
    },
    approveDevice: (id) => changeDevice("/api/auth/connect-devices/approve", { pairingLinkId: idOf(id) }, "approved"),
    revokeDevice: (id) => changeDevice("/api/auth/connect-devices/revoke", { proofKeyThumbprint: idOf(id) }, "revoked"),
  };
  // `approveDevice("")` must reject and not throw.
  const { approveDevice, revokeDevice } = api;
  return {
    api: { ...api, approveDevice: async (id) => approveDevice(id), revokeDevice: async (id) => revokeDevice(id) },
    close: stopSignIn,
  };
}
