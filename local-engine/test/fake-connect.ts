/** T3's relay and its sign-in server on 127.0.0.1, both on one HTTPS port. Nothing here reaches the internet. */
import { execFileSync } from "node:child_process";
import { generateKeyPairSync, randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { request as openRequest } from "node:http";
import { createServer, type Server } from "node:https";
import { connect, type AddressInfo, type Socket } from "node:net";
import { join } from "node:path";
import tls from "node:tls";

export interface FakeRequest {
  readonly method: string;
  readonly path: string;
  readonly query: string;
  readonly headers: Record<string, string>;
  /** The body as it came. */
  readonly text: string;
  readonly token: string | undefined;
  readonly body: Record<string, any>;
}

type Answer = { readonly status?: number; readonly body: unknown; readonly headers?: Record<string, string> };

/** The code in each email. */
export const EMAIL_CODE = "424242";

const claims = (value: object) => `x.${Buffer.from(JSON.stringify(value)).toString("base64url")}.x`;

export async function startFakeConnect(folder: string) {
  const key = join(folder, "fake-key.pem");
  const cert = join(folder, "fake-cert.pem");
  // Two trusted certificates with one name: Node can check with the wrong one.
  execFileSync("/usr/bin/openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", `/CN=fake-${randomUUID()}`, "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert], { stdio: "ignore" });
  tls.setDefaultCACertificates([...tls.getCACertificates("default"), readFileSync(cert, "utf8")]);
  const publicKey = generateKeyPairSync("ed25519").publicKey.export({ type: "spki", format: "pem" });

  const requests: FakeRequest[] = [];
  /** Set one to change an answer. The key is `METHOD /path`. */
  const answers = new Map<string, Answer | (() => Answer | Promise<Answer>)>();
  let allowed = false;
  let tokens = 0;
  let origin = "";
  let environmentId = "";
  let relay: ((request: FakeRequest) => Promise<Answer>) | undefined;
  /** Accounts that sign in by email, with the session token that the relay gets. */
  const accounts = new Map([["person@example.invalid", "session-user-1"]]);
  const signIns: string[] = [];

  /** The sign-in server for a client without cookies: each answer names the client in a header, and the next request must send that name. */
  const byEmail = ({ path, body, headers }: FakeRequest): Answer => {
    const client = signIns.length ? `client-${signIns.length}` : "";
    const problem = (code: string): Answer => ({ status: 422, body: { errors: [{ code }] } });
    const [, , , kind, id, step] = path.split("/");
    if (!id) {
      if (!accounts.has(body["identifier"])) return problem("form_identifier_not_found");
      signIns.push(accounts.get(body["identifier"])!);
      return {
        headers: { authorization: `client-${signIns.length}` },
        body: { response: { id: `sia_${signIns.length}`, status: "needs_first_factor", supported_first_factors: [{ strategy: "password" }, { strategy: "email_code", email_address_id: "idn_1" }] } },
      };
    }
    if (headers["authorization"] !== client) return { status: 401, body: { errors: [{ code: "client_not_found" }] } };
    if (kind === "sessions") return { body: step === "tokens" ? { jwt: signIns[Number(id.split("_")[1]) - 1] } : {} };
    if (step === "attempt_first_factor") {
      if (body["code"] !== EMAIL_CODE) return problem("form_code_incorrect");
      return { body: { response: { id, status: "complete", created_session_id: `sess_${signIns.length}` } } };
    }
    return { body: { response: { id, status: "needs_first_factor" } } };
  };

  const token = (seconds = 3600): Answer => {
    tokens += 1;
    return { body: { access_token: `access-${tokens}`, refresh_token: `refresh-${tokens}`, expires_in: seconds, token_type: "Bearer", id_token: claims({ email: "person@example.invalid" }) } };
  };
  const usual = (request: FakeRequest): Answer | Promise<Answer> => {
    const { method, path, body } = request;
    if (/^\/v1\/client\/(sign_ins|sessions)(\/|$)/.test(path)) return byEmail(request);
    if (relay && path.startsWith("/v1/")) return relay(request);
    if (path === "/oauth/device_authorization") return { body: { device_code: "device-secret", user_code: "ABCD-EFGH", verification_uri: `${origin}/device`, expires_in: 60, interval: 0.1 } };
    if (path === "/oauth/token") return body["grant_type"] === "refresh_token" || allowed ? token() : { status: 400, body: { error: "authorization_pending" } };
    if (path === "/v1/client/environment-link-challenges") return { body: { challenge: "challenge", expiresAt: new Date(Date.now() + 60_000).toISOString() } };
    if (path === "/v1/client/environment-links") {
      // The proof is a signed token of this computer. The id in it is not secret.
      const proof = JSON.parse(Buffer.from(String(body["proof"]).split(".")[1] ?? "", "base64url").toString("utf8"));
      environmentId = proof.environmentId ?? proof.sub;
      return {
        body: {
          ok: true, cloudUserId: "user-1", environmentId, relayIssuer: origin, environmentCredential: "environment-secret", cloudMintPublicKey: publicKey, endpointRuntime: null,
          endpoint: { httpBaseUrl: "http://127.0.0.1:1", wsBaseUrl: "ws://127.0.0.1:1", providerKind: body["managedTunnelsEnabled"] ? "cloudflare_tunnel" : "manual" },
        },
      };
    }
    return method === "GET" ? { status: 404, body: {} } : { body: { ok: true } };
  };

  const server: Server = createServer({ key: readFileSync(key), cert: readFileSync(cert) }, async (request, response) => {
    let text = "";
    for await (const part of request) text += part;
    const json = request.headers["content-type"]?.includes("json");
    const url = new URL(request.url!, origin);
    const entry: FakeRequest = {
      method: request.method!,
      path: url.pathname,
      query: url.search,
      headers: request.headers as Record<string, string>,
      text,
      token: request.headers.authorization?.replace("Bearer ", ""),
      body: json && text ? JSON.parse(text) : Object.fromEntries(new URLSearchParams(text)),
    };
    requests.push(entry);
    const own = answers.get(`${entry.method} ${entry.path}`);
    const { status = 200, body, headers } = await (own ? (typeof own === "function" ? own() : own) : usual(entry));
    response.writeHead(status, { "content-type": "application/json", ...headers }).end(JSON.stringify(body));
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const host = `127.0.0.1:${(server.address() as AddressInfo).port}`;
  origin = `https://${host}`;
  return {
    origin,
    /** A public address that leads to `target`, as the tunnel program makes one. */
    async tunnel(target: string) {
      const { hostname, port } = new URL(target);
      const open = new Set<Socket>();
      const way = createServer({ key: readFileSync(key), cert: readFileSync(cert) }, (request, response) => {
        const onward = openRequest({ hostname, port, path: request.url, method: request.method, headers: { ...request.headers, "x-forwarded-proto": "https" } }, (answer) => {
          response.writeHead(answer.statusCode!, answer.headers);
          answer.pipe(response);
        });
        onward.on("error", () => response.destroy());
        request.pipe(onward);
      });
      way.on("upgrade", (request, socket, head) => {
        const onward = connect(Number(port), hostname, () => {
          onward.write(`${request.method} ${request.url} HTTP/1.1\r\n${request.rawHeaders.map((value, at) => (at % 2 ? `${value}\r\n` : `${value}: `)).join("")}X-Forwarded-Proto: https\r\n\r\n`);
          onward.write(head);
          socket.pipe(onward).pipe(socket);
        });
        for (const [one, other] of [[socket, onward], [onward, socket]] as const) one.on("error", () => other.destroy()).on("close", () => other.destroy());
      });
      way.on("connection", (socket: Socket) => void open.add(socket.on("close", () => open.delete(socket))));
      const listen = (at: number) => new Promise<void>((resolve) => way.listen(at, "127.0.0.1", resolve));
      await listen(0);
      const at = (way.address() as AddressInfo).port;
      return {
        address: `https://127.0.0.1:${at}`,
        stop: () => new Promise<void>((resolve) => (way.close(() => resolve()), open.forEach((socket) => socket.destroy()))),
        start: () => listen(at),
      };
    },
    requests,
    answers,
    accounts,
    /** Gives the relay's part to other code. The sign-in server stays this fake. */
    useRelay: (own: typeof relay) => void (relay = own),
    token,
    paths: () => requests.map(({ method, path }) => `${method} ${path}`),
    allow: () => void (allowed = true),
    /** What T3 and the adapter read. */
    env: {
      T3CODE_RELAY_URL: origin,
      T3CODE_CLERK_PUBLISHABLE_KEY: `pk_test_${Buffer.from(`${host}$`).toString("base64")}`,
      T3CODE_CLERK_CLI_OAUTH_CLIENT_ID: "client",
      NODE_EXTRA_CA_CERTS: cert,
    },
    close: () => {
      server.closeAllConnections();
      return new Promise<void>((resolve) => server.close(() => resolve()));
    },
  };
}
