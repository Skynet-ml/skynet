/**
 * T3's preview tunnel: a server that runs on a linked computer answers here on `localhost` too. Each connection goes
 * over one WebSocket to the engine there, which dials only its own loopback. So the server is never open to a network.
 */
import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { readFile } from "node:fs/promises";
import { createServer, type AddressInfo, type Server, type Socket } from "node:net";
import { pipeline } from "node:stream";
import type { T3Connection } from "./connection.ts";
import { postToEngine } from "./engine-http.ts";
import { WebSocket, createWebSocketStream } from "./t3.ts";
import { LocalChatError, type OpenPortProblem } from "./types.ts";

type There = Pick<T3Connection, "http">;

// The limits of T3's own client.
const MOST_CONNECTIONS = 64;
const DIAL_MS = 10_000;
const PROBE_MS = 3_000;
const OWNER_MS = 5_000;
const TICKET_MARGIN_MS = 30_000;
const EPHEMERAL_TRIES = 8;

const forwardProblem = (reason: OpenPortProblem, cause?: unknown) =>
  new LocalChatError("refused", `The port does not open here: ${reason}.`, { ...(cause === undefined ? {} : { cause }), reason });

const listen = (port: number, host: string): Promise<Server> =>
  new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen({ port, host, exclusive: true }, () => resolve(server.off("error", reject)));
  });

/** False: something already serves the port on this address. A computer without IPv6 has no server there. */
async function isFree(port: number, host: "::" | "::1"): Promise<boolean> {
  try {
    const server = await listen(port, host);
    await new Promise((done) => server.close(done));
    return true;
  } catch (error) {
    return ["EADDRNOTAVAIL", "EAFNOSUPPORT"].includes((error as NodeJS.ErrnoException).code ?? "");
  }
}

export function requirePort(port: number): void {
  if (!Number.isInteger(port) || port < 1 || port > 65_535) throw new LocalChatError("invalid", "This is not a port.");
}

const portOf = (server: Server) => (server.address() as AddressInfo).port;

/**
 * The same port as there when it is free here, because pages and sign-ins often name it. `localhost` tries IPv6 first,
 * so a port that something serves over IPv6 does not count as free.
 */
async function listenLike(port: number): Promise<Server> {
  if ((await isFree(port, "::1")) && (await isFree(port, "::"))) {
    const same = await listen(port, "127.0.0.1").catch(() => null);
    if (same) return same;
  }
  // A rejected port stays taken until the end, so the system does not offer it again.
  const rejected: Server[] = [];
  try {
    for (let tries = 0; tries < EPHEMERAL_TRIES; tries++) {
      const server = await listen(0, "127.0.0.1");
      if (await isFree(portOf(server), "::1")) return server;
      rejected.push(server);
    }
  } catch (error) {
    throw forwardProblem("no_port", error);
  } finally {
    for (const server of rejected) server.close();
  }
  throw forwardProblem("no_port");
}

type Ends = Pick<Socket, "remoteAddress" | "remotePort" | "localAddress" | "localPort">;

/** The user of the client in `/proc/net/tcp` and `tcp6`: address and port in hex, IPv4 with its last byte first. */
export function linuxOwner(tables: string, { remoteAddress, remotePort, localAddress, localPort }: Ends): number | undefined {
  const hex = (value: number, length: number) => value.toString(16).padStart(length, "0").toUpperCase();
  const ends = (address = "", port = 0) => {
    const end = `${address.split(".").reverse().map((byte) => hex(Number(byte), 2)).join("")}:${hex(port, 4)}`;
    return [end, `0000000000000000FFFF0000${end}`];
  };
  const client = ends(remoteAddress, remotePort);
  const server = ends(localAddress, localPort);
  for (const line of tables.split("\n")) {
    const [, near, far, , , , , user] = line.trim().split(/\s+/);
    if (near && far && client.includes(near) && server.includes(far)) return Number(user);
  }
  return undefined;
}

/** Another user of this computer can also reach `localhost`, but the server there is for this user only. As in T3, Windows has no check. */
export async function isOwnClient(socket: Ends): Promise<boolean> {
  if (process.platform === "linux") {
    const tables = await Promise.all(["/proc/net/tcp", "/proc/net/tcp6"].map((path) => readFile(path, "utf8").catch(() => "")));
    return linuxOwner(tables.join("\n"), socket) === process.getuid?.();
  }
  if (process.platform !== "darwin") return true;
  const client = `${socket.remoteAddress}:${socket.remotePort}`;
  const line = `n${client}->${socket.localAddress}:${socket.localPort}`;
  return new Promise((resolve) => {
    execFile("/usr/sbin/lsof", ["-nP", `-iTCP@${client}`, "-F", "un"], { timeout: OWNER_MS }, (_error, output) => {
      let user = "";
      for (const field of output.split("\n")) {
        if (field.startsWith("p")) user = "";
        else if (field.startsWith("u")) user = field.slice(1);
        else if (field === line) return resolve(user === String(process.getuid?.()));
      }
      resolve(false);
    });
  });
}

interface Forward {
  readonly server: Server;
  readonly sockets: Set<Socket>;
}

/** The ports of one linked computer that are open here. `there` gives the session of now, so a new link session goes on. */
export class PortForwards {
  readonly #there: () => Promise<There>;
  readonly #isOwn: typeof isOwnClient;
  readonly #open = new Map<number, Promise<Forward | null>>();
  readonly #ports = new Map<number, number>();
  #ticket: { readonly there: There; readonly value: string; readonly until: number } | undefined;

  constructor(there: () => Promise<There>, isOwn = isOwnClient) {
    this.#there = there;
    this.#isOwn = isOwn;
  }

  /** The port here that leads to the port there, or null. */
  localPort(port: number): number | null {
    return this.#ports.get(port) ?? null;
  }

  /** The ports there that are open here, each with its port here. */
  list(): ReadonlyArray<{ readonly port: number; readonly localPort: number }> {
    return [...this.#ports].map(([port, localPort]) => ({ port, localPort }));
  }

  /** Opens the port here and tells its number here. When both engines run on one computer, the port already answers. */
  async open(port: number): Promise<number> {
    const known = this.#open.get(port);
    const made = known ?? this.#start(port);
    if (!known) this.#open.set(port, made);
    let forward: Forward | null;
    try {
      forward = await made;
    } catch (error) {
      if (this.#open.get(port) === made) this.#open.delete(port);
      throw error;
    }
    if (!forward) {
      if (this.#open.get(port) === made) this.#open.delete(port);
      return port;
    }
    // The user or the end of the link closed the port while it opened.
    if (this.#open.get(port) !== made) throw forwardProblem("closed");
    const here = portOf(forward.server);
    this.#ports.set(port, here);
    return here;
  }

  close(port: number): void {
    const forward = this.#open.get(port);
    this.#open.delete(port);
    this.#ports.delete(port);
    forward?.then(
      (one) => {
        one?.server.close();
        for (const socket of one?.sockets ?? []) socket.destroy();
      },
      () => {},
    );
  }

  closeAll(): void {
    for (const port of [...this.#open.keys()]) this.close(port);
  }

  async #start(port: number): Promise<Forward | null> {
    if (await this.#isThisComputer()) return null;
    const server = await listenLike(port);
    const sockets = new Set<Socket>();
    server.on("error", () => {}); // One failed connection does not end the others.
    server.on("connection", (socket) => {
      socket.on("error", () => {});
      if (sockets.size >= MOST_CONNECTIONS) return void socket.destroy();
      sockets.add(socket);
      socket.once("close", () => sockets.delete(socket));
      this.#carry(port, socket).catch(() => socket.destroy());
    });
    return { server, sockets };
  }

  async #carry(port: number, socket: Socket): Promise<void> {
    if (!(await this.#isOwn(socket))) throw forwardProblem("offline");
    const far = await this.#dial(port, (tunnel) => createWebSocketStream(tunnel).on("error", () => socket.destroy()));
    if (socket.destroyed) return void far.destroy();
    // The page sees a closed connection, as it does when the server itself stops.
    pipeline(socket, far, socket, () => {
      socket.destroy();
      far.destroy();
    });
  }

  /** Listens here, then dials that port there. Only one computer gives the same random bytes back. */
  async #isThisComputer(): Promise<boolean> {
    const nonce = randomBytes(16);
    const server = await listen(0, "127.0.0.1").catch((error: unknown) => {
      throw forwardProblem("no_port", error);
    });
    const sockets = new Set<Socket>();
    let tunnel: WebSocket | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let ended = false;
    try {
      const arrived = new Promise<true>((resolve) => {
        server.on("connection", (socket) => {
          sockets.add(socket);
          let got = Buffer.alloc(0);
          socket.on("error", () => {});
          socket.on("data", (data) => {
            got = Buffer.concat([got, data]);
            if (got.equals(nonce)) resolve(true);
          });
        });
      });
      const refused = this.#dial(portOf(server), (made) => {
        if (ended) return made.terminate(), false as const;
        tunnel = made;
        return new Promise<false>((resolve) => {
          made.once("message", () => resolve(false));
          made.once("close", () => resolve(false));
          made.send(nonce);
        });
      }).catch((error: unknown) => {
        if (error instanceof PortRefused) return false as const;
        throw error;
      });
      const late = new Promise<never>((_resolve, reject) => {
        timer = setTimeout(() => reject(forwardProblem("offline")), PROBE_MS);
      });
      return await Promise.race([arrived, refused, late]);
    } finally {
      ended = true;
      clearTimeout(timer);
      tunnel?.terminate();
      server.close();
      for (const socket of sockets) socket.destroy();
    }
  }

  /** `opened` must listen at once: the first bytes of a server that speaks first can come with the answer to the dial. */
  async #dial<T>(port: number, opened: (tunnel: WebSocket) => T | Promise<T>): Promise<T> {
    const there = await this.#there();
    const url = new URL("/api/preview/tunnel", there.http.baseUrl.replace(/^http/, "ws"));
    url.searchParams.set("port", String(port));
    url.searchParams.set("wsTicket", await this.#ticketFor(there));
    return new Promise((resolve, reject) => {
      const tunnel = new WebSocket(url, { handshakeTimeout: DIAL_MS, perMessageDeflate: false });
      tunnel.on("error", () => reject(forwardProblem("offline"))); // Its text can hold the address with the ticket.
      tunnel.once("open", () => resolve(opened(tunnel)));
      tunnel.once("unexpected-response", (_request, { headers }) => {
        reject(headers["x-t3-tunnel-port-refused"] === "1" ? new PortRefused() : forwardProblem(headers["x-t3-tunnel-disabled"] === "1" ? "tunnel_off" : "offline"));
        tunnel.terminate();
      });
    });
  }

  async #ticketFor(there: There): Promise<string> {
    if (this.#ticket?.there === there && this.#ticket.until > Date.now()) return this.#ticket.value;
    const ask = (path: string) => postToEngine<{ ticket: string; expiresAt: string }>(there, path, {});
    const made = await ask("/api/auth/websocket-ticket/media").catch((error: unknown) => {
      // An older engine has only the general ticket.
      if (error instanceof LocalChatError && error.code === "not_found") return ask("/api/auth/websocket-ticket");
      throw error;
    });
    this.#ticket = { there, value: made.ticket, until: Date.parse(made.expiresAt) - TICKET_MARGIN_MS };
    return made.ticket;
  }
}

class PortRefused extends Error {}
