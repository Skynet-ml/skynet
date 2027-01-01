/**
 * The way from the account to another computer of it, without a code from that computer.
 * The relay opens a computer only for a session of the sign-in server and not for the key of the device sign-in
 * (`infra/relay/src/auth/IdentityProvider.ts`), so the user signs in once more, by a code in an email. T3's phone app uses the same API.
 * The session and the key of this computer stay in memory.
 */
import { createHash, generateKeyPairSync, randomUUID, sign, type KeyObject } from "node:crypto";
import type { ConnectConfig } from "./connect.ts";
import { answersAs } from "./linked-engine.ts";
import { form, isOk, isTemporary, refuse, send, serviceFailed, type Answer } from "./service-http.ts";
import { connectDeviceVerificationCode } from "./t3.ts";
import { LocalChatError, type EmailSignIn, type LinkAccess } from "./types.ts";

/** The version of the sign-in API that T3's phone app asks for. */
const CLERK_QUERY = "__clerk_api_version=2026-11-18&_clerk_js_version=6.50.4&_is_native=1";
const EXCHANGE = { grant_type: "urn:ietf:params:oauth:grant-type:token-exchange", requested_token_type: "urn:ietf:params:oauth:token-type:access_token" };
const LONGEST_EMAIL = 320;

const text = (value: unknown): string => {
  if (typeof value !== "string" || !value) throw serviceFailed(200);
  return value;
};
const record = (value: unknown): Record<string, unknown> => (typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {});

/** A key that only this computer has. Each request shows a fresh signature of it, so a stolen token alone opens nothing (RFC 9449). */
class ProofKey {
  readonly #private: KeyObject;
  readonly #jwk: { readonly kty: string; readonly crv: string; readonly x: string; readonly y: string };
  readonly thumbprint: string;

  constructor() {
    const { privateKey, publicKey } = generateKeyPairSync("ec", { namedCurve: "P-256" });
    const { kty, crv, x, y } = publicKey.export({ format: "jwk" });
    this.#private = privateKey;
    this.#jwk = { kty: kty!, crv: crv!, x: x!, y: y! };
    // RFC 7638: these members in this order.
    this.thumbprint = createHash("sha256").update(JSON.stringify({ crv, kty, x, y })).digest("base64url");
  }

  /** The headers of a POST to `url`. */
  headers(url: string, token?: string): Record<string, string> {
    const part = (value: unknown) => Buffer.from(JSON.stringify(value)).toString("base64url");
    const ath = token && createHash("sha256").update(token).digest("base64url");
    const input = `${part({ typ: "dpop+jwt", alg: "ES256", jwk: this.#jwk })}.${part({ htm: "POST", htu: url, jti: randomUUID(), iat: Math.floor(Date.now() / 1000), ...(ath ? { ath } : {}) })}`;
    const signature = sign("sha256", Buffer.from(input), { key: this.#private, dsaEncoding: "ieee-p1363" }).toString("base64url");
    return { dpop: `${input}.${signature}`, ...(token ? { authorization: `DPoP ${token}` } : {}) };
  }
}

interface Session {
  readonly key: ProofKey;
  state: EmailSignIn;
  /** The sign-in server's name for this client. Each answer can change it. */
  client: string;
  signInId?: string;
  sessionId?: string;
}

export function createAccountSession({ relayUrl, signInUrl, tokenTemplate }: ConnectConfig, onChange: () => void) {
  let session: Session | undefined;

  /** An answer for a sign-in that the user ended or started again must not count. */
  const same = (one: Session) => {
    if (session !== one) throw refuse("email_sign_in", "The sign-in by email ended.");
  };

  const clerk = async (one: Session, path: string, values: Record<string, string> = {}): Promise<Answer> => {
    const answer = await send(`${signInUrl}/v1/client/${path}?${CLERK_QUERY}`, { ...form(values), headers: { authorization: one.client, "x-mobile": "1" } });
    one.client = answer.headers.get("authorization") || one.client;
    return answer;
  };
  const clerkProblem = ({ status, body }: Answer): LocalChatError => {
    const code = Array.isArray(body["errors"]) ? record(body["errors"][0])["code"] : undefined;
    if (code === "form_identifier_not_found") return refuse("no_account", "The service has no account with this email.");
    if (code === "form_code_incorrect") return refuse("wrong_code", "The code is not right.");
    if (code === "verification_expired" || code === "verification_failed") return refuse("code_ended", "The code does not work any more.");
    return serviceFailed(status);
  };
  const signInStep = async (one: Session, path: string, values: Record<string, string>): Promise<Record<string, unknown>> => {
    const answer = await clerk(one, path, values);
    const made = record(answer.body["response"])["created_session_id"];
    // A late answer can bring a new session, and nobody else knows it.
    if (session !== one && typeof made === "string" && made) remove(one, made);
    same(one);
    if (!isOk(answer)) throw clerkProblem(answer);
    return record(answer.body["response"]);
  };

  /** The sign-in server ends the session by itself when it does not hear this. */
  const remove = (one: Session, sessionId: string) => void clerk(one, `sessions/${encodeURIComponent(sessionId)}/remove`).catch(() => {});

  const end = () => {
    const one = session;
    session = undefined;
    if (one?.sessionId) remove(one, one.sessionId);
  };

  /** A token for the relay. It lives for a minute, so each connection asks for a new one. */
  const relaySession = async (one: Session): Promise<string> => {
    const answer = await clerk(one, `sessions/${encodeURIComponent(one.sessionId!)}/tokens/${encodeURIComponent(tokenTemplate)}`);
    same(one);
    if (isOk(answer)) return text(answer.body["jwt"]);
    if (answer.status !== 401) throw serviceFailed(answer.status);
    end();
    onChange();
    throw refuse("email_sign_in", "The sign-in by email ended.");
  };

  const proved = (one: Session, url: string, init: RequestInit, token?: string): Promise<Answer> =>
    send(url, { ...init, headers: { ...(init.headers as Record<string, string> | undefined), ...one.key.headers(url, token) } });
  const json = (value: unknown): RequestInit => ({ method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(value) });

  return {
    state: (): EmailSignIn => session?.state ?? { status: "off" },
    end,

    async ask(email: unknown): Promise<void> {
      const address = typeof email === "string" ? email.trim() : "";
      if (!/^\S+@\S+$/.test(address) || address.length > LONGEST_EMAIL) throw new LocalChatError("invalid", "This is not an email address.");
      end();
      const one: Session = { key: new ProofKey(), state: { status: "off" }, client: "" };
      session = one;
      onChange();
      const started = await signInStep(one, "sign_ins", { identifier: address });
      const ways = Array.isArray(started["supported_first_factors"]) ? started["supported_first_factors"].map(record) : [];
      const way = ways.find(({ strategy }) => strategy === "email_code");
      if (!way) throw refuse("more_steps", "This account does not sign in by a code in an email.");
      const signInId = text(started["id"]);
      await signInStep(one, `sign_ins/${encodeURIComponent(signInId)}/prepare_first_factor`, { strategy: "email_code", email_address_id: text(way["email_address_id"]) });
      one.signInId = signInId;
      one.state = { status: "code_sent", email: address };
      onChange();
    },

    async confirm(code: unknown): Promise<void> {
      const typed = typeof code === "string" ? code.replace(/\s/g, "") : "";
      if (!typed) throw new LocalChatError("invalid", "The code is empty.");
      const one = session;
      if (!one?.signInId || one.state.status !== "code_sent") throw refuse("email_sign_in", "Ask for a code first.");
      const answer = await signInStep(one, `sign_ins/${encodeURIComponent(one.signInId)}/attempt_first_factor`, { strategy: "email_code", code: typed });
      if (answer["status"] !== "complete") throw refuse("more_steps", "This account needs one more step to sign in.");
      one.sessionId = text(answer["created_session_id"]);
      one.state = { status: "signed_in", email: one.state.email };
      onChange();
    },

    /** A one-time link code of the other computer, or the code to compare when that computer must approve this one first. `stillSame` throws when the sign-in ended after that. */
    async reach(environmentId: string, access: LinkAccess): Promise<{ readonly address: string; readonly secret: string; stillSame(): void } | { readonly code: string }> {
      const one = session;
      if (!one?.sessionId) throw refuse("email_sign_in", "Sign in by email first.");
      const subject = await relaySession(one);
      const granted = await proved(one, `${relayUrl}/v1/client/dpop-token`, form({
        ...EXCHANGE, subject_token: subject, subject_token_type: "urn:ietf:params:oauth:token-type:jwt", resource: relayUrl, scope: "environment:connect", client_id: "t3-web",
      }));
      same(one);
      if (!isOk(granted)) throw serviceFailed(granted.status);
      const opened = await proved(one, `${relayUrl}/v1/environments/${encodeURIComponent(environmentId)}/connect`, json({ clientKeyThumbprint: one.key.thumbprint }), text(granted.body["access_token"]));
      same(one);
      if (!isOk(opened)) {
        const { code } = opened.body;
        if (code === "environment_connect_not_authorized") throw refuse("other_account", "This computer is not in the account of the email.");
        if (code === "environment_endpoint_unavailable" || code === "environment_endpoint_timed_out") throw refuse("computer_offline", "The computer does not answer.");
        throw serviceFailed(opened.status);
      }
      const url = URL.parse(String(record(opened.body["endpoint"])["httpBaseUrl"]));
      if (opened.body["environmentId"] !== environmentId || url?.protocol !== "https:") throw serviceFailed(200);
      const address = url.origin;
      // The one-time key goes only to the computer that the user chose.
      if (!(await answersAs(address, environmentId))) throw refuse("computer_offline", "The computer does not answer.");
      same(one);
      const signedIn = await proved(one, `${address}/oauth/token`, form({
        ...EXCHANGE, subject_token: text(opened.body["credential"]), subject_token_type: "urn:t3:params:oauth:token-type:environment-bootstrap", client_label: "Skynet",
      }));
      same(one);
      if (signedIn.body["code"] === "connect_approval_pending") return { code: connectDeviceVerificationCode(one.key.thumbprint) };
      if (!isOk(signedIn)) throw isTemporary(signedIn.status) ? refuse("computer_offline", "The computer does not answer.") : refuse("code_refused", "The computer refused the sign-in.");
      const made = await proved(one, `${address}/api/auth/pairing-token`, json({ label: "Computer link", access, purpose: "peer-link" }), text(signedIn.body["access_token"]));
      same(one);
      if (!isOk(made)) throw refuse("code_refused", "The computer refused the link.");
      return { address, secret: text(made.body["credential"]), stillSame: () => same(one) };
    },
  };
}
