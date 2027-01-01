/**
 * T3's own phone app on this T3 server: which addresses it can use, one-time pairing links, and the paired devices.
 * The same data as T3's "Sharing & access" settings. A link's code leaves this process once, in the answer to `createLink`.
 */
import type { Context } from "./context.ts";
import { iso, postToEngine } from "./engine-http.ts";
import { isPort, type Exposure } from "./exposure.ts";
import { unknownKind } from "./ids.ts";
import { AuthAdministrativeClientScopes, WS_METHODS, buildPairingAppLink, setPairingTokenOnUrl, type AuthClientSession, type AuthPairingLink, type RpcStreamValue } from "./t3.ts";
import { LocalChatError, type PairedDevice, type PairingLinkInfo, type PhoneAccessApi, type PhoneAccessState, type PhoneAddress } from "./types.ts";

type AccessEvent = RpcStreamValue<typeof WS_METHODS.subscribeAuthAccess>;
type ConfigEvent = RpcStreamValue<typeof WS_METHODS.subscribeServerConfig>;

const LABEL_LENGTH = 80;
/** Sessions from the token of the server start: this adapter, now and at earlier starts. */
const OWN_SUBJECT = "desktop-bootstrap";
const NEW_LINK_PATH = "/api/auth/pairing-token";
/** What a link can give. T3 reads a few old names more, which give nothing that a person can choose. */
const LINK_SCOPES = new Set<unknown>(AuthAdministrativeClientScopes);

/** Linked computers and other apps sign in the same way. Only the name that T3 gives to a computer tells them apart. */
const AGENT_SUBJECT = "mcp-client";
const COMPUTER_LABEL = "T3 Code · ";
/** Codes for one app or one computer, not for a phone. */
const AGENT_CODE_SUBJECT = "mcp-approval:";

type Group = "devices" | "computers" | "apps";

const groupOf = ({ subject, client }: AuthClientSession): Group =>
  subject !== AGENT_SUBJECT ? "devices" : client.label?.startsWith(COMPUTER_LABEL) ? "computers" : "apps";

function toLink(link: AuthPairingLink): PairingLinkInfo {
  // `scopes` holds only the names that old T3 clients know.
  return { id: link.id, ...(link.label ? { label: link.label } : {}), scopes: link.permissions ?? link.scopes, createdAt: iso(link.createdAt), expiresAt: iso(link.expiresAt) };
}

function toDevice(session: AuthClientSession): PairedDevice {
  const { client } = session;
  return {
    id: session.sessionId,
    ...(client.label ? { label: groupOf(session) === "computers" ? client.label.slice(COMPUTER_LABEL.length) : client.label } : {}),
    kind: client.deviceType === "mobile" || client.deviceType === "tablet" || client.deviceType === "desktop" ? client.deviceType : "other",
    ...(client.os ? { os: client.os } : {}),
    connected: session.connected,
    pairedAt: iso(session.issuedAt),
    lastSeenAt: session.lastConnectedAt === null ? null : iso(session.lastConnectedAt),
  };
}

/** Not this adapter. */
const isOther = (session: AuthClientSession): boolean => !session.current && session.subject !== OWN_SUBJECT;

const toAddresses = (endpoints: ReadonlyArray<{ readonly kind: string; readonly httpBaseUrl: string }> | undefined): PhoneAddress[] =>
  (endpoints ?? []).map(({ kind, httpBaseUrl }) => ({ kind: kind === "tailnet" ? "tailscale" : "network", url: httpBaseUrl }));

/** Without `exposure`, somebody else started the T3 server, so its access cannot change here. */
export function createPhoneAccess({ connection }: Pick<Context, "connection">, exposure?: Exposure): PhoneAccessApi {
  const request = <T>(path: string, body: unknown) => postToEngine<T>(connection, path, body);

  const change = async (next: Parameters<Exposure["change"]>[0]): Promise<void> => {
    if (!exposure) throw new LocalChatError("unsupported", "This engine did not start the T3 server.");
    await exposure.change(next, Number(new URL(connection.http.baseUrl).port));
  };

  /** What T3 has now. T3's own "revoke others" would also end the linked computers and the apps. */
  const accessNow = () =>
    new Promise<Extract<AccessEvent, { type: "snapshot" }>["payload"]>((resolve, reject) => {
      const stop = connection.subscribe(
        WS_METHODS.subscribeAuthAccess,
        () => ({}),
        (event: AccessEvent) => {
          if (event.type !== "snapshot") return;
          resolve(event.payload);
          queueMicrotask(() => stop());
        },
        reject,
      );
    });

  const idOf = (id: string): string => {
    if (!id) throw new LocalChatError("invalid", "The id is empty.");
    return id;
  };

  return {
    watch(onChange, onError) {
      let addresses: PhoneAddress[] | undefined;
      let blocked = false;
      let links: Map<string, AuthPairingLink> | undefined;
      let sessions = new Map<string, AuthClientSession>();
      let last = "";
      let ended = false;

      const emit = () => {
        if (!addresses || !links || ended) return;
        const group = (name: Group) => [...sessions.values()].filter((session) => groupOf(session) === name).map(toDevice);
        const state: PhoneAccessState = {
          ...(exposure?.choice ?? { network: false, tailscale: false, tailscalePort: 443 }),
          canChange: exposure !== undefined,
          blocked: blocked || (exposure?.blocked ?? false),
          addresses,
          ...(exposure?.browser ?? { browser: "none" }),
          links: [...links.values()].filter(({ subject, connectDeviceRequest }) => !subject.startsWith(AGENT_CODE_SUBJECT) && !connectDeviceRequest).map(toLink),
          devices: group("devices"),
          computers: group("computers"),
          apps: group("apps"),
        };
        const text = JSON.stringify(state);
        if (text === last) return;
        last = text;
        onChange(state);
      };
      let stopConfig = () => {};
      let stopAccess = () => {};
      const stopBrowser = exposure?.watchBrowser(emit);
      const stop = () => {
        ended = true;
        stopConfig();
        stopAccess();
        stopBrowser?.();
      };
      const fail = (error: LocalChatError) => {
        if (ended) return;
        stop();
        onError(error);
      };
      const putSession = (session: AuthClientSession) => {
        if (isOther(session)) sessions.set(session.sessionId, session);
      };

      stopConfig = connection.subscribe(
        WS_METHODS.subscribeServerConfig,
        () => ({}),
        (event: ConfigEvent) => {
          if (event.type === "snapshot") {
            const clients = event.config.managedPolicy?.limits?.clients;
            blocked = clients !== undefined && !clients.includes("remote");
            addresses = toAddresses(event.config.directEndpoints);
          } else if (event.type === "discoveryUpdated" && event.payload.directEndpoints) {
            addresses = toAddresses(event.payload.directEndpoints);
          } else return;
          emit();
        },
        fail,
      );
      stopAccess = connection.subscribe(
        WS_METHODS.subscribeAuthAccess,
        () => ({}),
        (event: AccessEvent) => {
          switch (event.type) {
            case "snapshot":
              links = new Map(event.payload.pairingLinks.map((link) => [link.id, link]));
              sessions = new Map();
              event.payload.clientSessions.forEach(putSession);
              break;
            case "pairingLinkUpserted":
              links = new Map([[event.payload.id, event.payload], ...(links ?? [])]);
              break;
            case "pairingLinkRemoved":
              links?.delete(event.payload.id);
              break;
            case "clientUpserted":
              putSession(event.payload);
              break;
            case "clientRemoved":
              sessions.delete(event.payload.sessionId);
              break;
            default:
              unknownKind("access event", event);
          }
          emit();
        },
        fail,
      );
      // A refusal that came before `subscribe` returned left the other stream open.
      if (ended) stop();
      return stop;
    },
    setNetworkAccess: (enabled) => change({ network: enabled }),
    async setTailscale({ enabled, port }) {
      if (typeof enabled !== "boolean" || (port !== undefined && !isPort(port))) throw new LocalChatError("invalid", "The Tailscale choice does not fit.");
      await change({ tailscale: enabled, ...(port === undefined ? {} : { tailscalePort: port }) });
    },
    async createLink({ address, label, scopes }) {
      const name = typeof label === "string" ? label.trim().slice(0, LABEL_LENGTH) : "";
      if (typeof address !== "string" || !/^https?:$/.test(URL.parse(address)?.protocol ?? "")) throw new LocalChatError("invalid", "The address does not fit.");
      if (!Array.isArray(scopes) || !scopes.length || new Set(scopes).size < scopes.length || !scopes.every((scope) => LINK_SCOPES.has(scope)))
        throw new LocalChatError("invalid", "The permissions do not fit.");
      const made = await request<{ id: string; credential: string; expiresAt: string }>(NEW_LINK_PATH, {
        ...(name ? { label: name } : {}),
        scopes,
      });
      const url = setPairingTokenOnUrl(new URL("/pair", address), made.credential).toString();
      return { id: made.id, url, appUrl: buildPairingAppLink(url), expiresAt: iso(made.expiresAt) };
    },
    async cancelLink(linkId) {
      await request("/api/auth/pairing-links/revoke", { id: idOf(linkId) });
    },
    async revokeDevice(deviceId) {
      await request("/api/auth/clients/revoke", { sessionId: idOf(deviceId) });
    },
    async revokeAllDevices() {
      const { pairingLinks, clientSessions, connectDevices = [] } = await accessNow();
      // The open links first: a phone that uses one now would come back.
      for (const link of pairingLinks) {
        if (!link.subject.startsWith(AGENT_CODE_SUBJECT)) await request("/api/auth/pairing-links/revoke", { id: link.id });
      }
      // A trusted key signs in again without a question.
      for (const { proofKeyThumbprint } of connectDevices) await request("/api/auth/connect-devices/revoke", { proofKeyThumbprint });
      for (const session of clientSessions) {
        if (isOther(session) && groupOf(session) === "devices") await request("/api/auth/clients/revoke", { sessionId: session.sessionId });
      }
    },
  };
}
