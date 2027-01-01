import crypto from "node:crypto";

/** Matches backend settings.local_user_email; the backend signs in this one local user. */
export const LOCAL_USER_EMAIL = "local@skynet.local";

const b64url = (data: string | Buffer) => Buffer.from(data).toString("base64url");

/**
 * Mint the short-lived HS256 session JWT the local backend accepts, the same
 * shape the web app's frontend mints. The secret never leaves this process.
 */
export function mintSessionToken(secret: string, email: string, now = Date.now()): string {
  const iat = Math.floor(now / 1000);
  const header = b64url(JSON.stringify({ alg: "HS256", typ: "JWT" }));
  const payload = b64url(
    JSON.stringify({ sub: email, email, name: email, aud: "skynet-backend", iss: "skynet-frontend", iat, exp: iat + 300 }),
  );
  const signature = crypto.createHmac("sha256", secret).update(`${header}.${payload}`).digest();
  return `${header}.${payload}.${b64url(signature)}`;
}

export type StartResult = { ok: true; url: string } | { ok: false; reason: "unavailable" | "failed"; detail: string };
export type LinkCheck = "linked" | "signed_out" | "unreachable" | "failed";
export type FinishResult = { ok: true } | { ok: false; reason: "unreachable" | "failed"; detail: string };
/** The answer to an email sign-in call. `code` is the error code the page maps to its own text. */
export type EmailResult = { ok: true } | { ok: false; code: string };
export type EmailVerify = { email: string; code: string; totpCode?: string; recoveryCode?: string };

/** The sign-in providers the hosted login page can go to directly. */
export type SignInProvider = "google" | "github";

/** Check the email sign-in values the page sent; null when one has the wrong type or size. */
export function parseEmailVerify(input: unknown): EmailVerify | null {
  if (typeof input !== "object" || input === null) return null;
  const { email, code, totpCode, recoveryCode } = input as Record<string, unknown>;
  const text = (value: unknown, max: number) => typeof value === "string" && value.length <= max;
  if (!text(email, 320) || !text(code, 12) || (totpCode !== undefined && !text(totpCode, 12))) return null;
  if (recoveryCode !== undefined && !text(recoveryCode, 64)) return null;
  return {
    email: email as string,
    code: code as string,
    totpCode: totpCode as string | undefined,
    recoveryCode: recoveryCode as string | undefined,
  };
}

/** Talks to the local backend's /local/hosted-link routes as the local user. */
export class HostedLinkClient {
  constructor(
    readonly apiOrigin: string,
    private readonly secret: string,
  ) {}

  private async call(method: "GET" | "POST", route: string, body?: unknown): Promise<Response> {
    const headers: Record<string, string> = { authorization: `Bearer ${mintSessionToken(this.secret, LOCAL_USER_EMAIL)}` };
    if (body !== undefined) headers["content-type"] = "application/json";
    return fetch(`${this.apiOrigin}${route}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      // The finish call waits for the hosted code exchange (15 s timeout in the backend).
      signal: AbortSignal.timeout(20_000),
    });
  }

  /** Create the local user row; the link routes need it to exist. */
  async ensureLocalUser(): Promise<void> {
    const res = await fetch(`${this.apiOrigin}/auth/local/session`, {
      method: "POST",
      headers: { "X-Internal-Auth": this.secret },
      signal: AbortSignal.timeout(10_000),
    });
    if (!res.ok) throw new Error(`Local sign-in failed (HTTP ${res.status})`);
  }

  async linked(): Promise<boolean> {
    const res = await this.call("GET", "/local/hosted-link/status");
    if (!res.ok) throw new Error(`Account status check failed (HTTP ${res.status})`);
    const body = (await res.json()) as { linked?: boolean };
    return body.linked === true;
  }

  /** Whether an agent works now. A turn that waits for the user is not work. */
  async agentWorking(): Promise<boolean> {
    const res = await this.call("GET", "/local/agent-activity");
    if (!res.ok) throw new Error(`Agent activity check failed (HTTP ${res.status})`);
    return ((await res.json()) as { working?: boolean }).working === true;
  }

  /** Whether the user lets a working agent keep the computer awake. */
  async keepAwakeAllowed(): Promise<boolean> {
    const res = await this.call("GET", "/local/upkeep/keep-awake");
    if (!res.ok) throw new Error(`Sleep switch check failed (HTTP ${res.status})`);
    return ((await res.json()) as { enabled?: boolean }).enabled !== false;
  }

  /**
   * Check the link with hosted. The local link row can outlive a link that
   * hosted revoked or let expire; hosted whoami then answers 401 (the local
   * API deletes the link) or 409 (no link). A network error, a timeout or a 503
   * means hosted did not answer ("unreachable"). Any other error means hosted
   * answered but did not confirm the link ("failed"). Neither opens the app.
   */
  async verified(): Promise<LinkCheck> {
    if (!(await this.linked())) return "signed_out";
    let res: Response;
    try {
      res = await this.call("GET", "/local/hosted-link/whoami");
    } catch {
      return "unreachable";
    }
    if (res.status === 401 || res.status === 409) return "signed_out";
    if (res.ok) return "linked";
    return res.status === 503 ? "unreachable" : "failed";
  }

  async start(provider?: SignInProvider): Promise<StartResult> {
    // The consent page opens in the default browser and hands the result back through skynet://.
    const res = await this.call("POST", "/local/hosted-link/start", { provider: provider ?? null });
    const body = (await res.json().catch(() => ({}))) as { authorize_url?: string; code?: string; detail?: string };
    if (res.ok && body.authorize_url?.startsWith("https://")) return { ok: true, url: body.authorize_url };
    if (res.status === 503 || body.code === "hosted_link.not_configured") {
      return { ok: false, reason: "unavailable", detail: body.detail ?? "" };
    }
    return { ok: false, reason: "failed", detail: body.detail ?? `HTTP ${res.status}` };
  }

  /** Trade the code and state from the skynet:// URL for the link (the local API checks the state). */
  async finish(code: string, state: string): Promise<FinishResult> {
    let res: Response;
    try {
      res = await this.call("POST", "/local/hosted-link/finish", { code, state });
    } catch (err) {
      // A DNS lookup that never answers holds the local API past this timeout.
      if (err instanceof Error && err.name === "TimeoutError") return { ok: false, reason: "unreachable", detail: err.message };
      throw err;
    }
    if (res.ok) return { ok: true };
    const body = (await res.json().catch(() => ({}))) as { detail?: string };
    return { ok: false, reason: res.status === 503 ? "unreachable" : "failed", detail: body.detail ?? `HTTP ${res.status}` };
  }

  /** Ask hosted to email a one-time sign-in code. */
  async emailStart(email: string): Promise<EmailResult> {
    return this.emailCall("/local/hosted-link/email/start", { email });
  }

  /** Sign the Mac in with the emailed code (and the second factor when hosted asks for one). */
  async emailVerify(input: EmailVerify): Promise<EmailResult> {
    return this.emailCall("/local/hosted-link/email/verify", {
      email: input.email,
      code: input.code,
      totp_code: input.totpCode ?? "",
      recovery_code: input.recoveryCode ?? "",
    });
  }

  private async emailCall(route: string, body: unknown): Promise<EmailResult> {
    let res: Response;
    try {
      res = await this.call("POST", route, body);
    } catch {
      return { ok: false, code: "hosted_link.unreachable" };
    }
    if (res.ok) return { ok: true };
    const answer = (await res.json().catch(() => ({}))) as { code?: unknown };
    return { ok: false, code: typeof answer.code === "string" ? answer.code : `http.${res.status}` };
  }
}

/**
 * Check the link every `everyMs` and call `onLost` once with the result when
 * the Mac is signed out or cannot reach hosted. A check that throws is
 * skipped: the crash watcher handles a stopped local API.
 * Returns the function that stops the checks.
 */
export function watchLink(
  check: () => Promise<LinkCheck>,
  onLost: (result: Exclude<LinkCheck, "linked">) => void,
  everyMs = 30_000,
): () => void {
  let checking = false;
  let stopped = false;
  const stop = () => {
    stopped = true;
    clearInterval(timer);
  };
  const timer = setInterval(async () => {
    if (checking) return;
    checking = true;
    try {
      const result = await check();
      // A check can end after stop(); it must not report a loss then.
      if (result !== "linked" && !stopped) {
        stop();
        onLost(result);
      }
    } catch {
      // Try again on the next tick.
    } finally {
      checking = false;
    }
  }, everyMs);
  return stop;
}
