/**
 * T3's own phone app on this T3 server: which addresses it can use, one-time pairing links, and the paired devices.
 * The same data as T3's "Sharing & access" settings. A link's code leaves this process once, in the answer to `createLink`.
 */
import type { Context } from "./context.ts";
import { isPort, type Exposure } from "./exposure.ts";
import { unknownKind } from "./ids.ts";
import { WS_METHODS, buildPairingAppLink, setPairingTokenOnUrl, type AuthClientSession, type AuthPairingLink, type RpcStreamValue } from "./t3.ts";
import { LocalChatError, type PairedDevice, type PairingLinkInfo, type PhoneAccessApi, type PhoneAccessState, type PhoneAddress } from "./types.ts";

type AccessEvent = RpcStreamValue<typeof WS_METHODS.subscribeAuthAccess>;
type ConfigEvent = RpcStreamValue<typeof WS_METHODS.subscribeServerConfig>;

const REQUEST_MS = 15_000;
const LABEL_LENGTH = 80;
/** Sessions from the token of the server start: this adapter, now and at earlier starts. */
const OWN_SUBJECT = "desktop-bootstrap";
const NEW_LINK_PATH = "/api/auth/pairing-token";

/** T3 sends text over HTTP and a date object of Effect over the socket. */
const iso = (value: string | { toJSON(): unknown }): string => new Date(String(typeof value === "string" ? value : value.toJSON())).toISOString();

function toLink(link: AuthPairingLink): PairingLinkInfo {
  return { id: link.id, ...(link.label ? { label: link.label } : {}), createdAt: iso(link.createdAt), expiresAt: iso(link.expiresAt) };
}

function toDevice(session: AuthClientSession): PairedDevice {
  const { client } = session;
  return {
    id: session.sessionId,
    ...(client.label ? { label: client.label } : {}),
    kind: client.deviceType === "mobile" || client.deviceType === "tablet" || client.deviceType === "desktop" ? client.deviceType : "other",
    ...(client.os ? { os: client.os } : {}),
    connected: session.connected,
    pairedAt: iso(session.issuedAt),
    lastSeenAt: session.lastConnectedAt === null ? null : iso(session.lastConnectedAt),
  };
}

const toAddresses = (endpoints: ReadonlyArray<{ readonly kind: string; readonly httpBaseUrl: string }> | undefined): PhoneAddress[] =>
  (endpoints ?? []).map(({ kind, httpBaseUrl }) => ({ kind: kind === "tailnet" ? "tailscale" : "network", url: httpBaseUrl }));

/** Without `exposure`, somebody else started the T3 server, so its access cannot change here. */
export function createPhoneAccess({ connection }: Pick<Context, "connection">, exposure?: Exposure): PhoneAccessApi {
  const request = async <T>(path: string, body: unknown): Promise<T> => {
    const { baseUrl, authorization } = connection.http;
    let response: Response;
    try {
      response = await fetch(new URL(path, baseUrl), {
        method: "POST",
        headers: { authorization, "content-type": "application/json" },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(REQUEST_MS),
      });
      if (response.ok) return (await response.json()) as T;
    } catch (cause) {
      // The parser's message can quote the answer, which can hold the code of a link.
      const reason = cause instanceof SyntaxError ? undefined : cause;
      throw new LocalChatError("disconnected", "T3 did not answer.", { cause: reason });
    }
    await response.body?.cancel();
    throw new LocalChatError(response.status === 404 ? "not_found" : "refused", `T3 refused the request (${response.status}).`);
  };

  const change = async (next: Parameters<Exposure["change"]>[0]): Promise<void> => {
    if (!exposure) throw new LocalChatError("unsupported", "This engine did not start the T3 server.");
    await exposure.change(next, Number(new URL(connection.http.baseUrl).port));
  };

  const idOf = (id: string): string => {
    if (!id) throw new LocalChatError("invalid", "The id is empty.");
    return id;
  };

  return {
    watch(onChange, onError) {
      let addresses: PhoneAddress[] | undefined;
      let blocked = false;
      let links: Map<string, PairingLinkInfo> | undefined;
      let devices = new Map<string, PairedDevice>();
      let last = "";
      let ended = false;

      const emit = () => {
        if (!addresses || !links || ended) return;
        const state: PhoneAccessState = {
          ...(exposure?.choice ?? { network: false, tailscale: false, tailscalePort: 443 }),
          canChange: exposure !== undefined,
          blocked: blocked || (exposure?.blocked ?? false),
          addresses,
          links: [...links.values()],
          devices: [...devices.values()],
        };
        const text = JSON.stringify(state);
        if (text === last) return;
        last = text;
        onChange(state);
      };
      const fail = (error: LocalChatError) => {
        if (ended) return;
        stop();
        onError(error);
      };
      const putDevice = (session: AuthClientSession) => {
        if (!session.current && session.subject !== OWN_SUBJECT) devices.set(session.sessionId, toDevice(session));
      };

      const stopConfig = connection.subscribe(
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
      const stopAccess = connection.subscribe(
        WS_METHODS.subscribeAuthAccess,
        () => ({}),
        (event: AccessEvent) => {
          switch (event.type) {
            case "snapshot":
              links = new Map(event.payload.pairingLinks.map((link) => [link.id, toLink(link)]));
              devices = new Map();
              event.payload.clientSessions.forEach(putDevice);
              break;
            case "pairingLinkUpserted":
              links = new Map([[event.payload.id, toLink(event.payload)], ...(links ?? [])]);
              break;
            case "pairingLinkRemoved":
              links?.delete(event.payload.id);
              break;
            case "clientUpserted":
              putDevice(event.payload);
              break;
            case "clientRemoved":
              devices.delete(event.payload.sessionId);
              break;
            default:
              unknownKind("access event", event);
          }
          emit();
        },
        fail,
      );
      const stop = () => {
        ended = true;
        stopConfig();
        stopAccess();
      };
      return stop;
    },
    setNetworkAccess: (enabled) => change({ network: enabled }),
    async setTailscale({ enabled, port }) {
      if (typeof enabled !== "boolean" || (port !== undefined && !isPort(port))) throw new LocalChatError("invalid", "The Tailscale choice does not fit.");
      await change({ tailscale: enabled, ...(port === undefined ? {} : { tailscalePort: port }) });
    },
    async createLink({ address, label }) {
      const name = typeof label === "string" ? label.trim().slice(0, LABEL_LENGTH) : "";
      if (typeof address !== "string" || !/^https?:$/.test(URL.parse(address)?.protocol ?? "")) throw new LocalChatError("invalid", "The address does not fit.");
      const made = await request<{ id: string; credential: string; expiresAt: string }>(NEW_LINK_PATH, name ? { label: name } : {});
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
      await request("/api/auth/clients/revoke-others", {});
    },
  };
}
