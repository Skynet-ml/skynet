/**
 * T3 Connect for this computer: sign-in, the link, its choices, and the devices that come through it.
 * The addresses come from the settings of the engine and are empty by default. Without them nothing leaves this computer.
 * T3's own clients do the same steps in `client-runtime/src/cloudLink.ts`, and its command does the same sign-in.
 */
import { readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { createAccountSession } from "./account-session.ts";
import { isLinkAccess, linkComputer } from "./computer-links.ts";
import type { Context } from "./context.ts";
import { iso, postToEngine, readFromEngine } from "./engine-http.ts";
import { linkedEngines } from "./linked-engine.ts";
import { REQUEST_MS, form, isOk, isTemporary, refuse, send, serviceFailed, type Answer } from "./service-http.ts";
import {
  WS_METHODS,
  cloudChangeReplacesLink,
  hostRequestObservedLabel,
  isManagedTunnelActive,
  t3ConnectMcpUrl,
  verifiedHostRequestCode,
  type AuthConnectDevice,
  type AuthPairingLink,
  type RelayClientEnvironmentRecord,
  type RelayHostRequest,
  type RpcStreamValue,
  type T3LinkState,
} from "./t3.ts";
import { LocalChatError, type AccountComputer, type ConnectAccess, type ConnectApi, type ConnectDevice, type ConnectLink, type ConnectSignIn, type ConnectState, type JoinRequest } from "./types.ts";

type AccessEvent = RpcStreamValue<typeof WS_METHODS.subscribeAuthAccess>;

export interface ConnectConfig {
  readonly relayUrl: string;
  /** Origin of the sign-in server. */
  readonly signInUrl: string;
  readonly clientId: string;
  readonly publishableKey: string;
  /** Name of the sign-in server's token that the relay takes for a connection to another computer. */
  readonly tokenTemplate: string;
}

/** The service makes the public address in this call. */
const LINK_MS = 120_000;
const REFRESH_EARLY_MS = 5 * 60_000;
/** The times of T3's own notice (`client-runtime/src/relay/hostRequestNotice.ts`). */
const ACCOUNT_MS = 60_000;
const ACCOUNT_SOON_MS = 10_000;
const AFTER_ALLOW_MS = 3 * 60_000;
const SCOPE = "openid profile email offline_access";
const DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code";

/** T3's name for the token in its setup guide. */
const TOKEN_TEMPLATE = "t3-relay";

/** The values that T3 itself reads. Only the name of the token has a default: one of the others that is missing or does not fit means "not set up". */
export function connectConfig(env: Readonly<Record<string, string | undefined>>): ConnectConfig | undefined {
  const relay = URL.parse(env["T3CODE_RELAY_URL"]?.trim() ?? "");
  const clientId = env["T3CODE_CLERK_CLI_OAUTH_CLIENT_ID"]?.trim();
  const publishableKey = env["T3CODE_CLERK_PUBLISHABLE_KEY"]?.trim() ?? "";
  const [kind, stage, code] = publishableKey.split("_");
  if (relay?.protocol !== "https:" || !clientId || kind !== "pk" || !stage || !code) return undefined;
  // Clerk's public key is the address of its server and a `$`.
  const signIn = URL.parse(`https://${Buffer.from(code, "base64").toString("utf8").replace(/\$$/, "")}`);
  if (!signIn || signIn.pathname !== "/") return undefined;
  return { relayUrl: relay.origin, signInUrl: signIn.origin, clientId, publishableKey, tokenTemplate: env["T3CODE_CLERK_JWT_TEMPLATE"]?.trim() || TOKEN_TEMPLATE };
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

/** An entry that does not fit is left out: the rest of the account still shows. */
function toAccountComputer(value: RelayClientEnvironmentRecord, here: string): AccountComputer[] {
  const { environmentId: id, label: name, endpoint, linkedAt } = value ?? {};
  if (typeof id !== "string" || typeof name !== "string" || typeof linkedAt !== "string") return [];
  const url = endpoint?.providerKind === "cloudflare_tunnel" ? URL.parse(endpoint.httpBaseUrl) : null;
  return [{ id, name, address: url?.protocol === "https:" ? url.origin : null, linkedAt, here: id === here }];
}

const isJoin = (value: RelayHostRequest): boolean =>
  typeof value?.requestId === "string" &&
  typeof value.environmentPublicKey === "string" &&
  typeof value.hostKeyThumbprint === "string" &&
  typeof value.reported?.hostName === "string" &&
  (value.status === "pending" || value.status === "approved") &&
  Date.parse(value.expiresAt) > Date.now();

const toJoin = (request: RelayHostRequest): JoinRequest => ({
  id: request.requestId,
  code: verifiedHostRequestCode(request),
  name: request.reported.hostName,
  system: `${request.reported.platform} ${request.reported.arch}`,
  version: request.reported.version,
  seenFrom: hostRequestObservedLabel(request),
  waits: request.status === "pending",
  createdAt: request.createdAt,
  expiresAt: request.expiresAt,
});

/** Without `file`, the sign-in lasts until the engine stops. */
export function createConnect({ connection }: Pick<Context, "connection">, config?: ConnectConfig, file?: string): { readonly api: ConnectApi; close(): void } {
  let saved: Saved = file ? read(file) : {};
  let asked: Extract<ConnectSignIn, { status: "waiting" }> | undefined;
  let signingIn: AbortController | undefined;
  let link: ConnectLink | null | undefined;
  let linkReads = 0;
  let last: Promise<unknown> = Promise.resolve();
  /** Goes up at each new or ended sign-in, so an answer for the account before it is dropped. */
  let session = 0;
  let accountReads = 0;
  let accountTimer: ReturnType<typeof setTimeout> | undefined;
  let allowedAt = 0;
  let computers: readonly AccountComputer[] | null = null;
  let joining: readonly RelayHostRequest[] = [];
  const listeners = new Set<{ tell(): void; readDevices(): void }>();
  const tell = () => [...listeners].forEach((one) => one.tell());
  const account = config && createAccountSession(config, () => tell());

  const save = (next: Saved) => {
    saved = next;
    if (!file) return;
    if (!next.token && next.liveActivities === undefined) return rmSync(file, { force: true });
    writeFileSync(`${file}.new`, JSON.stringify(next), { mode: 0o600 });
    renameSync(`${file}.new`, file);
  };
  const endSession = () => {
    session += 1;
    account?.end();
    clearTimeout(accountTimer);
    computers = null;
    joining = [];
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
    endSession();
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

  /** The computers of the account and those that ask to join it. It runs only while a screen listens and the user is signed in. */
  const readAccount = async (): Promise<void> => {
    clearTimeout(accountTimer);
    if (!config || !saved.token || listeners.size === 0) return;
    const [turn, of] = [++accountReads, session];
    const isNew = () => turn === accountReads && of === session;
    try {
      const token = await inOrder(accessToken);
      if (!isNew()) return;
      const [listed, requested, here] = await Promise.allSettled([relay(token, "GET", "/v1/environments"), relay(token, "GET", "/v1/client/host-requests"), environmentId()]);
      if (!isNew()) return;
      if (listed.status === "fulfilled" && here.status === "fulfilled" && Array.isArray(listed.value["environments"])) {
        computers = listed.value["environments"].flatMap((one) => toAccountComputer(one, here.value));
      }
      if (requested.status === "fulfilled" && Array.isArray(requested.value["requests"])) joining = requested.value["requests"].filter(isJoin);
    } catch {
      // The sign-in shows its own end. All else gets its next try below.
    }
    if (!isNew() || !saved.token || listeners.size === 0) return;
    tell();
    accountTimer = setTimeout(() => void readAccount(), Date.now() - allowedAt < AFTER_ALLOW_MS ? ACCOUNT_SOON_MS : ACCOUNT_MS);
    accountTimer.unref();
  };

  const decideJoin = (id: string, code?: string): Promise<void> =>
    inOrder(async () => {
      const of = session;
      const token = await accessToken();
      const request = joining.find((one) => one.requestId === id && one.status === "pending");
      if (of !== session || !request) throw new LocalChatError("not_found", "This computer does not ask any more.");
      // The user compared the code, so only the key of that code may join.
      if (code !== undefined && verifiedHostRequestCode(request) !== code) throw refuse("changed", "The key of this computer changed. Compare the code again.");
      const path = `/v1/client/host-requests/${encodeURIComponent(id)}/${code === undefined ? "reject" : "approve"}`;
      await relay(token, "POST", path, code === undefined ? undefined : { hostKeyThumbprint: request.hostKeyThumbprint });
      if (of !== session) return;
      if (code !== undefined) allowedAt = Date.now();
      joining = joining.flatMap((one) => (one.requestId !== id ? [one] : code === undefined ? [] : [{ ...one, status: "approved" as const }]));
      tell();
    }).finally(() => void readAccount());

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
          const token = toToken(answer);
          endSession();
          save({ ...saved, token });
          void readAccount();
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
    connectConfig: config ? { clerkPublishableKey: config.publishableKey, clerkJwtTemplate: config.tokenTemplate, relayUrl: config.relayUrl } : null,
    signIn: asked ?? (saved.token ? { status: "signed_in", account: saved.token.account } : { status: "signed_out" }),
    link: link ?? null,
    approveDevices,
    waiting,
    trusted,
    computers,
    emailSignIn: account?.state() ?? { status: "off" },
    // Without a new list, an old request can expire here.
    joining: joining.filter(isJoin).map(toJoin),
  });

  const needAccount = () => {
    needConfig();
    if (!saved.token) throw refuse("signed_out", "Sign in first.");
    return account!;
  };

  /** T3 reads this rule only for its own link. So the way to another computer asks it here, before anything leaves this one. */
  const needAllowed = async () => {
    const limits = (await connection.call(WS_METHODS.serverGetConfig, {})).managedPolicy?.limits;
    if (limits?.connect === false || limits?.linkedEnvironments === false) throw refuse("disabled", "The organization does not allow it.");
  };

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
        if (listeners.size === 0) clearTimeout(accountTimer);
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
      if (listeners.size === 1) void readAccount();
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
      // Another change can hold the order for minutes, and nothing may connect for this account in that time.
      endSession();
      tell();
      return inOrder(async () => {
        // A sign-in by email can start during the wait.
        endSession();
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
    async allowJoin(id, code) {
      if (typeof code !== "string" || !code) throw new LocalChatError("invalid", "The code is empty.");
      await decideJoin(idOf(id), code);
    },
    async rejectJoin(id) {
      await decideJoin(idOf(id));
    },
    async sendEmailCode(email) {
      await needAllowed();
      await needAccount().ask(email);
    },
    async confirmEmailCode(code) {
      await needAccount().confirm(code);
    },
    async connectComputer(id, access) {
      if (!isLinkAccess(access)) throw new LocalChatError("invalid", "The access does not fit.");
      await needAllowed();
      // T3 replaces an older link for good, also one that works.
      const needNoLink = async () => {
        const { links } = await connection.call(WS_METHODS.peerLinksList, {});
        if (links.some(({ environmentId, status }) => environmentId === id && status !== "expired")) throw refuse("already_linked", "This computer is linked already.");
      };
      await needNoLink();
      const reached = await needAccount().reach(idOf(id), access);
      if ("code" in reached) return { status: "waiting", code: reached.code };
      const { address, secret, stillSame } = reached;
      // Another window can link it in the meantime. A link made after this second look, while T3 links, is still replaced.
      await needNoLink();
      const { name } = await linkComputer(connection, { address, secret, access, environmentId: id }, stillSame);
      linkedEngines(connection).recover();
      return { status: "connected", name };
    },
  };
  // `approveDevice("")` must reject and not throw.
  const { approveDevice, revokeDevice } = api;
  return {
    api: { ...api, approveDevice: async (id) => approveDevice(id), revokeDevice: async (id) => revokeDevice(id) },
    close() {
      stopSignIn();
      endSession();
    },
  };
}
