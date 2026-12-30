import type {
  BlackboxAgentRunResponse,
  BlackboxRunRequest,
  ModelCatalogResponse,
  ModelPrivacySettings,
  SetupBillingSettings,
  OptimizationPayloadResponse,
  OptimizationSubmissionResponse,
  OptimizationStatusResponse,
  PaginatedJobsResponse,
  QueueStatusResponse,
  RepositoryFileResponse,
  RepositoryTreeResponse,
} from "@/shared/types/api";
import type { DataMode, OptimizerCatalogResponse } from "@/shared/types/unified-run";
import { formatMsg, msg } from "@/shared/lib/messages";
import { queueLogo } from "@/shared/lib/logo-queue";
import { forgetOAuthReturn } from "@/shared/lib/oauth-return";
import { I18N_KEY, tI18n } from "@/shared/lib/i18n";
import { reportHandledError } from "@/shared/lib/report-error";
import {
  ACCOUNT_MISSING_CODE,
  announceAccountMissing,
  isAccountMissingResponse,
} from "@/shared/lib/account-missing";
import type { ExecutionBudget } from "@/shared/types/execution-budget";
import type { RunUsage } from "@/shared/types/run-usage";
import type { CreateHardeningJobRequest, HardeningJob } from "@/shared/types/hardening";
import type {
  ContinuousEnableRequest,
  ContinuousPlan,
  ContinuousState,
  ScheduleRule,
} from "@/shared/types/continuous";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import {
  apiPath,
  hostedAvailable,
  hostedRouteOpen,
  isHostedPath,
  resolveSource,
  sourceKey,
} from "@/shared/lib/api-route";
import type { ApiSource } from "@/shared/lib/api-route";
// A cycle (use-linked-account imports this module), safe because both sides
// only call each other at request time, never while the modules load.
import { wasLinked } from "@/shared/hooks/use-linked-account";
import { readResourcePick, resolveResourceMode } from "@/shared/lib/resource-mode";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { asWritten, partsToWire, type Message } from "../ui/agent/model-parts.ts";
import {
  gitPickerPath,
  // @ts-expect-error TS5097: node strip-types tests need the .ts extension.
} from "./local-git-picker.ts";

// Resolve the runtime API base lazily on every call. Capturing it once at
// module load races the injected `window.__APP_ENV__` script: the framework
// chunks execute (and evaluate this module) before that inline `<head>` script
// runs, so a module-scope const freezes the build-time `localhost:8000`
// fallback and every request hits the wrong origin. Reading at call time always
// sees the injected env, since requests fire after hydration.
const apiBase = () => getRuntimeEnv().apiUrl;
const JOB_CACHE_MS = 1000;
const QUEUE_CACHE_MS = 5000;
const SIDEBAR_CACHE_MS = 3000;

/** Whether the Mac app can read its linked hosted account's runs. Always false on the web. */
export function hostedRunsAvailable(): boolean {
  return hostedAvailable(isLocalMode(), isLocalMode() && wasLinked());
}

/**
 * Whether the app works on the linked web account: a linked Mac with Web
 * picked in the header. Lists then read only web rows, and new runs and
 * chats start on the web account.
 */
export function webPicked(): boolean {
  if (!hostedRunsAvailable()) return false;
  return resolveResourceMode(readResourcePick(), true, true) === "hosted";
}

/**
 * The routed path for `source`; hosted falls back to local when not linked.
 * Closed routes (keys, payments, account actions) never leave the Mac.
 */
function routedPath(path: string, source?: ApiSource): string {
  const asked = source === "hosted" && !hostedRouteOpen(path) ? "local" : source;
  return apiPath(path, resolveSource(asked, isLocalMode(), isLocalMode() && wasLinked()));
}

/** Full URL for raw stream callers (SSE, NDJSON) that pass it to {@link fetchWithAuthRetry}. */
export function apiUrl(path: string, source?: ApiSource): string {
  return `${apiBase()}${routedPath(path, source)}`;
}

/** Account data always belongs to the web account; an unlinked Mac must fail closed. */
function accountRequest<T>(path: string, init?: RequestInit): Promise<T> {
  return request<T>(isLocalMode() ? apiPath(path, "hosted") : path, init);
}

/** The side the inbox and its settings live on: the Local/Web pick, local when not linked. */
function inboxSource(): ApiSource {
  return webPicked() ? "hosted" : "local";
}

/**
 * Inbox and notification-settings calls follow the Local/Web pick: local
 * runs write their alerts to the Mac's own inbox, and an unlinked Mac has
 * only that one.
 */
function inboxRequest<T>(
  path: string,
  init?: RequestInit,
  source: ApiSource = inboxSource(),
): Promise<T> {
  return request<T>(path, init, source);
}

/** Hosted revoked the Mac's link: let the link state re-read instead of refreshing the local token. */
const HOSTED_LINK_REVOKED_CODE = "hosted_link.revoked";

function announceHostedLinkChange(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(HOSTED_LINK_CHANGED_EVENT));
}

const apiUrlAtLoad = apiBase();
if (
  typeof window !== "undefined" &&
  process.env.NODE_ENV === "production" &&
  apiUrlAtLoad.startsWith("http://") &&
  !apiUrlAtLoad.includes("localhost") &&
  !apiUrlAtLoad.includes("127.0.0.1")
) {
  console.error(
    "[Skynet] Production API URL uses HTTP — API keys and tokens will be transmitted in plaintext. " +
      "Set API_URL (or NEXT_PUBLIC_API_URL) to an https:// URL.",
  );
}

const _inflight = new Map<string, Promise<unknown>>();
const _cache = new Map<string, { data: unknown; ts: number }>();
const GET_CACHE_MS = 2000;
// Bumped by invalidateCache. A request that started before an invalidation
// must not write its (possibly-stale) result into _cache or complete a
// post-invalidation dedup — otherwise callers that fetch right after a
// mutation can get pre-mutation data via a still-resolving in-flight promise.
let _cacheGen = 0;
let _authToken: string | undefined;

export function setApiAuthToken(token: string | undefined) {
  _authToken = token;
}

let _authAccount = "";

/** Record whose bearer token the API layer holds (`sessionIdentity`; "" when signed out). */
export function setApiAuthAccount(account: string) {
  _authAccount = account;
}

/** The account that a request sent now acts for; also right after a component unmounts. */
export function getApiAuthAccount(): string {
  return _authAccount;
}

let _authTokenRefresher: (() => Promise<string | undefined>) | undefined;

/**
 * Register an async refresher that mints a fresh backend bearer token (e.g.
 * by re-fetching the NextAuth session). Used to recover from a 401 when the
 * cached token expired while a tab sat idle during a long optimization run.
 */
export function setApiAuthTokenRefresher(
  refresher: (() => Promise<string | undefined>) | undefined,
) {
  _authTokenRefresher = refresher;
}

/**
 * Run a one-shot bearer-token refresh after a 401 and hand back a fresh
 * token to retry with. Returns `undefined` when there is no refresher or the
 * refresh failed (the caller surfaces the original 401 — it never loops).
 * Concurrent 401s share a single in-flight refresh: without that, the second
 * caller's refresh returns the token the first caller just cached, reads it
 * as "unchanged" and wrongly surfaces its 401 instead of retrying.
 */
let _refreshInFlight: Promise<string | undefined> | null = null;

function refreshAuthTokenOn401(): Promise<string | undefined> {
  if (!_authTokenRefresher) return Promise.resolve(undefined);
  const account = _authAccount;
  _refreshInFlight ??= (async () => {
    try {
      const fresh = await _authTokenRefresher!();
      // A late token of the previous account must not replace the new account's token.
      if (!fresh || account !== _authAccount) return undefined;
      _authToken = fresh;
      return fresh;
    } catch {
      return undefined;
    } finally {
      _refreshInFlight = null;
    }
  })();
  return _refreshInFlight;
}

/**
 * `fetch` for raw SSE/NDJSON callers that can't go through `request`.
 * Attaches the cached bearer token and, on a 401, transparently refreshes
 * the token and retries once — the in-memory token has a short TTL and goes
 * stale while a long run keeps the tab idle/backgrounded.
 */
export async function fetchWithAuthRetry(url: string, init: RequestInit): Promise<Response> {
  const account = _authAccount;
  const send = (token: string | undefined) =>
    fetch(url, {
      ...init,
      headers: {
        ...(init.headers as Record<string, string> | undefined),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
    });
  const res = await send(_authToken);
  if (res.status !== 401) return res;
  // Through the hosted proxy, only `hosted_link.revoked` is about the link;
  // any other 401 there is the local session expiring, so refresh as usual.
  if (await isHostedLinkRevoked(url, res)) {
    announceHostedLinkChange();
    return res;
  }
  const fresh = await refreshAuthTokenOn401();
  // Never repeat one user's request as another user.
  const final = fresh && account === _authAccount ? await send(fresh) : res;
  if (final.status === 401) {
    if (final !== res && (await isHostedLinkRevoked(url, final))) {
      announceHostedLinkChange();
      return final;
    }
    const body = await final
      .clone()
      .text()
      .catch(() => "");
    // The old account's answer must not sign out the new one.
    if (account === _authAccount && isAccountMissingResponse(final.status, body)) {
      announceAccountMissing();
    }
  }
  return final;
}

/** Whether a 401 came from the hosted proxy for a revoked link; reads a clone so the body stays unread. */
async function isHostedLinkRevoked(pathOrUrl: string, res: Response): Promise<boolean> {
  if (!isHostedPath(pathOrUrl)) return false;
  const body = await res
    .clone()
    .text()
    .catch(() => "");
  return parseError(body).code === HOSTED_LINK_REVOKED_CODE;
}

function cachedGet<T>(path: string, maxAge = GET_CACHE_MS, source?: ApiSource): Promise<T> {
  // The routed path keeps local and hosted answers apart; IDs can repeat across them.
  const key = routedPath(path, source);
  const startGen = _cacheGen;

  const cached = _cache.get(key);
  if (cached && Date.now() - cached.ts < maxAge) {
    return Promise.resolve(cached.data as T);
  }

  const existing = _inflight.get(key);
  if (existing) return existing as Promise<T>;

  const promise = request<T>(path, undefined, source)
    .then((data) => {
      if (startGen === _cacheGen) _cache.set(key, { data, ts: Date.now() });
      if (_inflight.get(key) === promise) _inflight.delete(key);
      return data;
    })
    .catch((err) => {
      if (_inflight.get(key) === promise) _inflight.delete(key);
      throw err;
    });
  _inflight.set(key, promise);
  return promise;
}

/**
 * Invalidate all cached GET responses whose path includes any of the
 * given substrings. Call after mutations (delete, cancel, rename, pin)
 * so the next fetch hits the server.
 */
export function invalidateCache(...pathSubstrings: string[]) {
  _cacheGen++;
  const prefixes = pathSubstrings.flatMap((s) => [s, apiPath(s, "hosted")]);
  const matches = (key: string) =>
    prefixes.length === 0 ||
    prefixes.some((s) => key === s || key.startsWith(`${s}/`) || key.startsWith(`${s}?`));
  for (const [key] of _cache) if (matches(key)) _cache.delete(key);
  for (const [key] of _inflight) if (matches(key)) _inflight.delete(key);
}

// Listeners that keep the GET cache honest when mutations fire from
// anywhere in the app (UI buttons, bulk dialogs, or agent MCP tool calls).
// Without these, the 2s GET cache can serve pre-mutation data to sidebar
// and dashboard re-fetches that happen immediately after an event.
if (typeof window !== "undefined") {
  window.addEventListener("optimizations-changed", () =>
    invalidateCache("/optimizations", "/analytics"),
  );
}

/** Backend error code for the unified storage budget being exceeded (HTTP 409). */
const STORAGE_QUOTA_CODE = I18N_KEY.USER_STORAGE_QUOTA_EXCEEDED;
// A UI catalog key, not a backend code: request() sets it when the server has no such route.
export const ROUTE_MISSING_CODE = "shared.api.route_missing";

/** Browser event the central error path fires when a write hits the storage budget. */
export const STORAGE_QUOTA_EVENT = "storage-quota-exceeded";

/** Backend error code for a managed run blocked by an empty balance (HTTP 402). */
const INSUFFICIENT_FUNDS_CODE = I18N_KEY.BILLING_INSUFFICIENT_FUNDS;

/** Browser event the central error path fires when a submit hits the balance gate. */
export const INSUFFICIENT_FUNDS_EVENT = "billing-insufficient-credits";

/** Browser event fired after work that debits the wallet, such as an agent turn, so the balance re-reads. */
export const WALLET_CHANGED_EVENT = "wallet-changed";

/** Fire {@link WALLET_CHANGED_EVENT}. */
export function announceWalletChange(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(WALLET_CHANGED_EVENT));
}
/** Browser event fired when the Mac app links or unlinks its hosted account, so the balance re-reads. */
export const HOSTED_LINK_CHANGED_EVENT = "hosted-link-changed";

/** Browser event fired when storage usage changes, such as a delete or a full quota, so the meter re-reads usage. */
export const STORAGE_CHANGED_EVENT = "storage-changed";

/** Fire {@link STORAGE_CHANGED_EVENT} once a mutation that adds or frees stored bytes succeeds. */
async function changesStorage<T>(mutation: Promise<T>): Promise<T> {
  const res = await mutation;
  if (typeof window !== "undefined") window.dispatchEvent(new Event(STORAGE_CHANGED_EVENT));
  return res;
}

/**
 * Error carrying the backend's structured envelope so callers can branch on the
 * machine-readable ``code`` (not just the rendered message). Subclasses ``Error``
 * so existing ``err instanceof Error`` / ``err.message`` handling keeps working.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly params?: Record<string, unknown>;

  constructor(
    message: string,
    opts: { status: number; code?: string; params?: Record<string, unknown> },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = opts.status;
    this.code = opts.code;
    this.params = opts.params;
  }
}

/** Narrow a caught value to the storage-budget 409 so its toast can be suppressed. */
export function isStorageQuotaError(err: unknown): err is ApiError {
  return err instanceof ApiError && err.code === STORAGE_QUOTA_CODE;
}

/** Narrow a caught value to the balance-gate 402 so its toast can be suppressed. */
export function isInsufficientFundsError(err: unknown): err is ApiError {
  return err instanceof ApiError && err.code === INSUFFICIENT_FUNDS_CODE;
}

/**
 * Collapse ids out of a request path so Sentry groups by endpoint, not by
 * record: `/optimizations/3f9c…/logs` → `/optimizations/:id/logs`.
 */
function endpointTag(path: string): string {
  return (path.split("?", 1)[0] ?? path)
    .split("/")
    .map((seg) => (/^[0-9a-f-]{8,}$|^\d+$/i.test(seg) ? ":id" : seg))
    .join("/");
}

async function request<T>(path: string, init?: RequestInit, source?: ApiSource): Promise<T> {
  const routed = routedPath(path, source);
  const hosted = isHostedPath(routed);
  const account = _authAccount;
  const send = (token: string | undefined) =>
    fetch(`${apiBase()}${routed}`, {
      ...init,
      headers: {
        // FormData bodies must keep the browser's own multipart boundary header.
        ...(init?.body && !(init.body instanceof FormData)
          ? { "Content-Type": "application/json" }
          : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...init?.headers,
      },
    });
  let res: Response;
  try {
    res = await send(_authToken);
    // A revoked link is not cured by a local token refresh; any other 401
    // (also through the hosted proxy) is the local session expiring.
    if (res.status === 401 && !(await isHostedLinkRevoked(routed, res))) {
      const fresh = await refreshAuthTokenOn401();
      // Never repeat one user's request as another user.
      if (fresh && account === _authAccount) res = await send(fresh);
    }
  } catch (err) {
    // A caller's own abort is not a network drop: pass it on unreported.
    if (init?.signal?.aborted) throw err;
    // A network drop is caught and toasted upstream, so without this Sentry
    // would only ever hear about it if it escaped as an uncaught exception.
    reportHandledError(err, {
      tags: {
        source: "api",
        kind: "network",
        endpoint: endpointTag(path),
        method: init?.method ?? "GET",
      },
    });
    throw new Error(msg("auto.shared.lib.api.literal.1"), { cause: err });
  }
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    const parsed = parseError(text);
    // 4xx are the user's (or the gate's) business — a bad token, a paywall, a
    // storage quota, a validation slip. 5xx means the backend broke; report it
    // even though every caller catches and toasts it.
    if (res.status >= 500) {
      reportHandledError(new Error(`API ${res.status} on ${endpointTag(path)}`), {
        tags: {
          source: "api",
          kind: "http",
          status: res.status,
          endpoint: endpointTag(path),
          method: init?.method ?? "GET",
          code: parsed.code,
        },
      });
    }
    // The storage budget is account-wide, so any blocked write opens one shared
    // modal regardless of which producer flow tripped it. The 409 still throws
    // so the caller's success path halts; producers suppress their own toast via
    // isStorageQuotaError so the modal is the single surface.
    if (parsed.code === STORAGE_QUOTA_CODE && typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent(STORAGE_QUOTA_EVENT, { detail: parsed.params }));
    }
    // The balance gate is account-wide like the storage budget: any blocked submit
    // opens the one paywall modal, and producers suppress their own toast via
    // isInsufficientFundsError so the modal is the single surface.
    if (parsed.code === INSUFFICIENT_FUNDS_CODE && typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent(INSUFFICIENT_FUNDS_EVENT));
    }
    // A missing account cannot recover by refreshing the bearer; the session
    // provider signs the browser out instead of letting every call fail. The
    // old account's answer must not sign out the new one.
    if (res.status === 401 && parsed.code === ACCOUNT_MISSING_CODE && account === _authAccount) {
      announceAccountMissing();
    }
    if (hosted && res.status === 401 && parsed.code === HOSTED_LINK_REVOKED_CODE) {
      announceHostedLinkChange();
    }
    // The framework's bare "Not Found" / "Method Not Allowed" means this server
    // has no such route: it runs an older version than the app. Say that
    // instead of echoing the framework's words.
    const missingRoute =
      !hosted &&
      ((res.status === 404 && parsed.message === "Not Found") ||
        (res.status === 405 && parsed.message === "Method Not Allowed"));
    if (missingRoute) {
      const params = { method: init?.method ?? "GET", path: endpointTag(path) };
      throw new ApiError(msg(ROUTE_MISSING_CODE, params), {
        status: res.status,
        code: ROUTE_MISSING_CODE,
        params,
      });
    }
    throw new ApiError(
      parsed.message ?? formatMsg("auto.shared.lib.api.template.1", { p1: res.status }),
      { status: res.status, code: parsed.code, params: parsed.params },
    );
  }
  // A 204 has no body, so res.json() would throw on a successful call.
  if (res.status === 204) return undefined as T;
  return res.json();
}

/**
 * Parse an error response body into its rendered message and structured fields.
 *
 * Message preference order:
 *   1. ``body.code`` + ``body.params`` — re-rendered client-side via
 *      :func:`tI18n` so UI copy comes from the local catalog.
 *   2. ``body.detail`` — the rendered Hebrew string from the server.
 *   3. ``body.error`` — legacy envelope fallback.
 *
 * ``message`` is ``undefined`` when the body is not JSON (e.g. an HTML error
 * page) so the caller can fall back to a status-code template; ``code`` /
 * ``params`` are passed through for callers that branch on the error code.
 */
function parseError(text: string): {
  message?: string;
  code?: string;
  params?: Record<string, unknown>;
} {
  try {
    const body = JSON.parse(text) as {
      code?: string;
      params?: Record<string, unknown>;
      detail?: unknown;
      error?: unknown;
    };
    const code = typeof body.code === "string" ? body.code : undefined;
    if (code) {
      const translated = tI18n(code, body.params);
      if (translated !== code) return { message: translated, code, params: body.params };
    }
    const raw = body.detail ?? body.error;
    if (typeof raw === "string") return { message: raw, code, params: body.params };
    if (raw && typeof raw === "object" && !Array.isArray(raw)) {
      const nested = raw as Record<string, unknown>;
      if (typeof nested.code === "string") {
        return { message: JSON.stringify(raw), code: nested.code, params: nested };
      }
    }
    if (raw != null) return { message: JSON.stringify(raw), code, params: body.params };
    return { code, params: body.params };
  } catch {
    /* response was not JSON (e.g. HTML error page) */
  }
  return {};
}

/**
 * Fire-and-forget sender for the telemetry SDK. Best-effort by contract: it
 * never throws, never blocks, and never surfaces an error — telemetry must not
 * affect the product. `keepalive` lets a flush survive the page navigation that
 * often triggers it. The bearer token is attached when present so events are
 * attributed to the signed-in user; an anonymous batch (no token) is still
 * accepted by the public ingest route. Falls back to a headerless `sendBeacon`
 * if a `keepalive` fetch can't be issued (e.g. payload over the ~64KB cap).
 */
export function postTelemetry(body: unknown): void {
  if (typeof window === "undefined") return;
  const url = `${apiBase()}/telemetry/events`;
  const payload = JSON.stringify(body);
  try {
    void fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(_authToken ? { Authorization: `Bearer ${_authToken}` } : {}),
      },
      body: payload,
      keepalive: true,
    }).catch(() => {
      /* lossy by design — swallow network failures */
    });
  } catch {
    try {
      navigator.sendBeacon?.(url, new Blob([payload], { type: "application/json" }));
    } catch {
      /* give up: telemetry never raises to the caller */
    }
  }
}

/** Queue a repository run on `/optimize`. */
export function submitRepoRun(
  req: BlackboxRunRequest,
  opts?: { idempotencyKey?: string },
  source?: ApiSource,
) {
  // `request` sends hosted calls to the Mac when the link is gone; a run the
  // user chose to start on the web must fail instead.
  if (source === "hosted" && !hostedRunsAvailable())
    return Promise.reject(new Error(msg("submit.v2.run_on.blocked.unlinked")));
  return request<OptimizationSubmissionResponse>(
    "/blackbox/run",
    {
      method: "POST",
      body: JSON.stringify(req),
      ...(opts?.idempotencyKey ? { headers: { "Idempotency-Key": opts.idempotencyKey } } : {}),
    },
    source,
  );
}

export function getOptimizerCatalog(mode: DataMode, signal?: AbortSignal, source?: ApiSource) {
  return request<OptimizerCatalogResponse>(
    `/optimizers?data_mode=${encodeURIComponent(mode)}`,
    { signal, headers: { "Accept-Language": getActiveLocale() } },
    source,
  );
}

/** The sandbox providers a run may choose on a server, and the one it uses when it names none. */
export interface SandboxProviderCatalog {
  providers: Array<{ id: string; label: string }>;
  default_provider: string;
}

export function getSandboxProviders(source?: ApiSource, signal?: AbortSignal) {
  return request<SandboxProviderCatalog>("/sandbox-providers", { signal }, source);
}

/** Charged cents one call of a model reserves before it is sent; null when unpriced. */
export interface ModelCallHold {
  name: string;
  token_source: "managed" | "byok";
  cents: number | null;
}

export function getModelCallHolds(
  models: Array<{ name: string; token_source: "managed" | "byok" }>,
  signal?: AbortSignal,
  source?: ApiSource,
) {
  return request<{ holds: ModelCallHold[]; box_hold_cents: number }>(
    "/models/call-holds",
    { method: "POST", body: JSON.stringify({ models }), signal },
    source,
  );
}

export function createExecutionBudget(
  totalCents: number,
  idempotencyKey: string,
  signal?: AbortSignal,
  uncapped = false,
) {
  return request<ExecutionBudget>("/execution-budgets", {
    method: "POST",
    headers: { "Idempotency-Key": idempotencyKey },
    body: JSON.stringify({ total_cents: totalCents, uncapped }),
    signal,
  });
}

export function getExecutionBudget(budgetId: string, signal?: AbortSignal) {
  return request<ExecutionBudget>(`/execution-budgets/${encodeURIComponent(budgetId)}`, { signal });
}

export function updateExecutionBudget(
  budgetId: string,
  totalCents: number,
  expectedRevision: number,
  signal?: AbortSignal,
  uncapped = false,
  source?: ApiSource,
) {
  return request<ExecutionBudget>(
    `/execution-budgets/${encodeURIComponent(budgetId)}`,
    {
      method: "PATCH",
      body: JSON.stringify({
        total_cents: totalCents,
        expected_revision: expectedRevision,
        uncapped,
      }),
      signal,
    },
    source,
  );
}

export function listJobs(params?: {
  status?: string;
  username?: string;
  optimization_type?: string;
  limit?: number;
  offset?: number;
  include_shared?: boolean;
  source?: ApiSource;
}) {
  const q = new URLSearchParams();
  if (params?.status) q.set("status", params.status);
  // The local username means nothing to hosted, which scopes runs to the linked account.
  if (params?.username && params.source !== "hosted") q.set("username", params.username);
  if (params?.optimization_type) q.set("optimization_type", params.optimization_type);
  if (params?.limit) q.set("limit", String(params.limit));
  if (params?.offset) q.set("offset", String(params.offset));
  if (params?.include_shared) q.set("include_shared", "true");
  const qs = q.toString();
  return cachedGet<PaginatedJobsResponse>(
    `/optimizations${qs ? `?${qs}` : ""}`,
    GET_CACHE_MS,
    params?.source,
  );
}

export interface OptimizationCounts {
  total: number;
  pending: number;
  validating: number;
  running: number;
  success: number;
  failed: number;
  cancelled: number;
  stopped?: number;
  /** Runs shared with the caller (set only when include_shared is requested). */
  shared?: number;
}

export function getOptimizationCounts(
  username?: string,
  includeShared?: boolean,
  source?: ApiSource,
) {
  const q = new URLSearchParams();
  if (username && source !== "hosted") q.set("username", username);
  if (includeShared) q.set("include_shared", "true");
  const qs = q.toString();
  return cachedGet<OptimizationCounts>(
    `/optimizations/counts${qs ? `?${qs}` : ""}`,
    GET_CACHE_MS,
    source,
  );
}

export interface StorageQuotaOverride {
  username: string;
  /** Per-user byte ceiling that replaces the default; null when no override. */
  quota_bytes: number | null;
  updated_at?: string | null;
  updated_by?: string | null;
  /** Effective budget after override resolution (override or default). */
  effective_bytes: number;
  /** The user's current storage footprint in bytes. */
  used_bytes: number;
}

export interface StorageQuotaOverridesResponse {
  default_bytes: number;
  overrides: StorageQuotaOverride[];
}

export function getStorageQuotaOverrides() {
  return request<StorageQuotaOverridesResponse>("/admin/storage-quotas");
}

export function setStorageQuotaOverride(username: string, quotaBytes: number) {
  return request<StorageQuotaOverride>("/admin/storage-quotas", {
    method: "PUT",
    body: JSON.stringify({ username, quota_bytes: quotaBytes }),
  });
}

export function deleteStorageQuotaOverride(username: string) {
  return request<StorageQuotaOverride>(`/admin/storage-quotas/${encodeURIComponent(username)}`, {
    method: "DELETE",
  });
}

interface NorthStarFirstLiftsWeek {
  /** Monday (UTC, `YYYY-MM-DD`) that starts the signup week. */
  signup_week: string;
  signups: number;
  /** Signups that got a lifted run within 48 hours. */
  first_lifts: number;
}

interface NorthStarLiftedUsersWeek {
  week: string;
  new_lifted: number;
  returning_lifted: number;
}

/** Every series holds exactly `weeks` rows, newest first, zero-filled. */
export interface NorthStarMetricsResponse {
  weeks: number;
  first_lifts: NorthStarFirstLiftsWeek[];
  lifted_users: NorthStarLiftedUsersWeek[];
}

/** Admin-only; non-admins get a 403. */
export function getNorthStarMetrics(weeks = 8) {
  return request<NorthStarMetricsResponse>(`/telemetry/metrics/north-star?weeks=${weeks}`);
}

export interface AdminDashboardTotals {
  signups: number;
  activated: number;
  active_users: number;
  runs_started: number;
  runs_succeeded: number;
  runs_failed: number;
  revenue_cents: number;
  usage_cents: number;
}

export interface AdminDashboardDay {
  /** UTC calendar day, `YYYY-MM-DD`. */
  day: string;
  signups: number;
  activated: number;
  active_users: number;
  runs_succeeded: number;
  runs_failed: number;
  runs_other: number;
}

export interface AdminFailureReason {
  stage: string;
  error_class: string | null;
  count: number;
}

interface AdminEventCount {
  name: string;
  count: number;
  users: number;
}

/** `daily` holds one row per day of the window, oldest first, zero-filled. */
export interface AdminDashboardResponse {
  days: number;
  totals: AdminDashboardTotals;
  daily: AdminDashboardDay[];
  failure_reasons: AdminFailureReason[];
  top_events: AdminEventCount[];
}

/** Admin-only; non-admins get a 403. */
export function getAdminDashboard(days = 30) {
  return request<AdminDashboardResponse>(`/admin/dashboard?days=${days}`);
}

export interface ApiTokenInfo {
  last4: string;
  created_at: string;
  last_used_at: string | null;
}

export interface ApiTokenCreated {
  token: string;
  last4: string;
  created_at: string;
}

/** Fetch metadata for the caller's active API token, or ``null`` if none exists. */
export function getApiToken() {
  return request<ApiTokenInfo | null>("/settings/api-token");
}

/** Generate (or rotate) the caller's API token; the plaintext is returned once. */
export function generateApiToken() {
  return request<ApiTokenCreated>("/settings/api-token", { method: "POST" });
}

export interface DesktopLinkAuthorizeRequest {
  redirect_uri: string;
  code_challenge: string;
  code_challenge_method: "S256";
  scope: string;
  device_name: string;
  /** Hashed hardware id of the Mac; hosted keeps one link per hash. Old Mac apps send none. */
  device_hash?: string;
  /** Session profile picture; hosted keeps it so the Mac app can show it. */
  image?: string;
}

/** Approve a Mac link for the signed-in user; returns a 60 s single-use link code. */
export function authorizeDesktopLink(body: DesktopLinkAuthorizeRequest) {
  return request<{ code: string; expires_in: number }>("/desktop/link/authorize", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export interface McpConsentDescribeRequest {
  client_id: string;
  redirect_uri: string;
  scope: string;
}

export interface McpConsentDescription {
  client_name: string;
  client_host: string | null;
  redirect_host: string;
  scopes: string[];
}

export interface McpConsentRequest extends McpConsentDescribeRequest {
  code_challenge: string;
  code_challenge_method: "S256";
  state: string | null;
  resource: string | null;
  decision: "approve" | "deny";
}

/** Describe the agent that asks for MCP access, for the consent page. */
export function describeMcpConsent(body: McpConsentDescribeRequest) {
  return request<McpConsentDescription>("/oauth/consent/describe", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

/** Approve or deny MCP access; returns the agent's redirect URL. */
export function submitMcpConsent(body: McpConsentRequest) {
  return request<{ redirect_url: string }>("/oauth/consent", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

/** Revoke the caller's active API token. Idempotent; the route returns 204. */
export async function revokeApiToken(): Promise<void> {
  const res = await fetchWithAuthRetry(`${apiBase()}/settings/api-token`, { method: "DELETE" });
  if (!res.ok) {
    const parsed = parseError(await res.text().catch(() => ""));
    throw new ApiError(
      parsed.message ?? formatMsg("auto.shared.lib.api.template.1", { p1: res.status }),
      { status: res.status, code: parsed.code, params: parsed.params },
    );
  }
}

export interface PasskeyInfo {
  credential_id: string;
  nickname: string;
  created_at: string;
  last_used_at: string | null;
}

export interface SecurityStatus {
  totp_enabled: boolean;
  passkeys: PasskeyInfo[];
  identities: LinkedIdentity[];
}

/** A Google or GitHub account that signs in to the caller's account. */
export interface LinkedIdentity {
  provider: string;
  email: string;
  linked_at: string;
}

export interface TotpSetup {
  secret: string;
  otpauth_url: string;
}

/** Fetch the caller's 2FA enrollment state and registered passkeys. */
export function getSecurityStatus() {
  return request<SecurityStatus>("/auth/security");
}

/** Begin authenticator-app enrollment; returns the secret + otpauth URI. */
export function setupTotp() {
  return request<TotpSetup>("/auth/security/totp/setup", { method: "POST" });
}

/** Confirm the first authenticator code; returns the one-time recovery codes. */
export function enableTotp(code: string) {
  return request<{ recovery_codes: string[] }>("/auth/security/totp/enable", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

/** Disable TOTP after re-proving a current (or recovery) code. */
export function disableTotp(code: string) {
  return request<{ ok: boolean }>("/auth/security/totp/disable", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

/** Fetch WebAuthn creation options to register a new passkey. */
export function getPasskeyRegistrationOptions() {
  return request<Record<string, unknown>>("/auth/security/passkeys/options", { method: "POST" });
}

/** Store a browser-created passkey credential under the caller's identity. */
export function registerPasskey(credential: unknown, nickname: string) {
  return request<PasskeyInfo>("/auth/security/passkeys", {
    method: "POST",
    body: JSON.stringify({ credential, nickname }),
  });
}

/** Rename one of the caller's passkeys. */
export function renamePasskey(credentialId: string, nickname: string) {
  return request<PasskeyInfo>(`/auth/security/passkeys/${encodeURIComponent(credentialId)}`, {
    method: "PATCH",
    body: JSON.stringify({ nickname }),
  });
}

/** Remove one of the caller's passkeys. */
export function deletePasskey(credentialId: string) {
  return request<{ ok: boolean }>(`/auth/security/passkeys/${encodeURIComponent(credentialId)}`, {
    method: "DELETE",
  });
}

/** One Mac linked to the caller's account, as Settings > Security lists it. */
export interface DesktopLinkInfo {
  link_id: string;
  device_name: string;
  scopes: string[];
  created_at: string;
  last_used_at: string | null;
  client_kind: "desktop" | "phone";
}

/** List the Macs and iPhones that are linked to the caller's account now. */
export function listDesktopLinks() {
  return request<DesktopLinkInfo[]>("/settings/desktop-links");
}

/** Remove a linked Mac or iPhone. It signs out on its next request. */
export function removeDesktopLink(linkId: string) {
  return request<void>(`/settings/desktop-links/${encodeURIComponent(linkId)}`, {
    method: "DELETE",
  });
}

/** A phone that is paired with a computer for phone control. */
export interface PairedPhone {
  id: string;
  name: string;
  created_at: string;
  /** True after a removal that the computer did not confirm yet. */
  removed: boolean;
  /** True when nobody removed the phone, but its sign-in ended. */
  signed_out: boolean;
}

/** A computer with phone control and its paired phones. */
export interface PhoneControlComputer {
  id: string;
  /** Names the computer in a removal. */
  removal_id: string;
  name: string;
  platform: "mac" | "windows";
  enabled: boolean;
  /** True when the sign-in of the computer ended. */
  signed_out: boolean;
  /** True for a removed computer that did not confirm the end of its pairings. It leaves the list after 24 hours. */
  removed: boolean;
  last_seen_at: string;
  phones: PairedPhone[];
}

/** List the computers with phone control of the caller, each with its paired phones. */
export function listPhoneControlComputers() {
  return request<PhoneControlComputer[]>("/remote-control/devices");
}

/** Remove a computer from phone control. It ends all its pairings; the computer stays signed in. */
export function removePhoneControlComputer(removalId: string) {
  return request<void>(`/remote-control/computers/${encodeURIComponent(removalId)}`, {
    method: "DELETE",
  });
}

/** Remove a paired phone. The server stops it at once; the computer confirms it later. */
export function removePairedPhone(phoneId: string) {
  return request<void>(`/remote-control/phones/${encodeURIComponent(phoneId)}`, {
    method: "DELETE",
  });
}

/** Stop a linked Google or GitHub account from signing in to the caller's account. */
export function unlinkIdentity(provider: string) {
  return request<{ ok: boolean }>(`/auth/security/identities/${encodeURIComponent(provider)}`, {
    method: "DELETE",
  });
}

export interface AccountDeletionResult {
  deleted_rows: number;
  anonymized_rows: number;
}

/** One error or warning of an ascent.toml check, with its line when the parser found one (SKY-763). */
export interface AscentTomlDiagnostic {
  level: "error" | "warning";
  line: number | null;
  section: string | null;
  key: string | null;
  message: string;
}

/**
 * Write one ascent.toml diagnostic as one line: its level, its line if known, and the message.
 *
 * Args:
 *   d: The diagnostic.
 *
 * Returns:
 *   The text in the UI language; the parser's message stays as it is.
 */
export function ascentTomlDiagnosticText(
  d: Pick<AscentTomlDiagnostic, "level" | "line" | "message">,
) {
  const warning = d.level === "warning";
  if (d.line === null) {
    return formatMsg(warning ? "submit.setup_check.warning" : "submit.setup_check.error", {
      p1: d.message,
    });
  }
  return formatMsg(warning ? "submit.setup_check.warning_at" : "submit.setup_check.error_at", {
    p1: d.line,
    p2: d.message,
  });
}

// A long wrong file can give hundreds of diagnostics; one toast lists this many (SKY-763).
const TOAST_DIAGNOSTICS_MAX = 10;

/**
 * Write ascent.toml diagnostics for a toast: errors first, each on its own line.
 *
 * Args:
 *   items: The diagnostics.
 *   hidden: The errors past the parser's cap, which `items` does not hold.
 *
 * Returns:
 *   One line for each of the first ten, each line starting with a line break,
 *   then one line that counts the rest; empty for no diagnostic.
 */
export function ascentTomlDiagnosticLines(
  items: Array<Pick<AscentTomlDiagnostic, "level" | "line" | "message">>,
  hidden = 0,
): string {
  const ordered = [
    ...items.filter((d) => d.level !== "warning"),
    ...items.filter((d) => d.level === "warning"),
  ];
  const shown = ordered
    .slice(0, TOAST_DIAGNOSTICS_MAX)
    .map((d) => `\n${ascentTomlDiagnosticText(d)}`);
  const rest = Math.max(ordered.length - TOAST_DIAGNOSTICS_MAX, 0) + hidden;
  if (rest > 0) shown.push(`\n${formatMsg("submit.setup_check.more", { p1: rest })}`);
  return shown.join("");
}

/**
 * Check an ascent.toml text with the repository parser. `errors` holds every
 * error and warning of the file; `ok` is false only for an error (SKY-763).
 * `hidden` counts the errors past the parser's cap, which `errors` does not hold.
 * `metric_command` is the command that `[metric] entry` names, else null (SKY-770).
 * `proposer_command` is the command that `[proposer] entry` names, else null (SKY-771).
 */
export function checkAscentToml(text: string, signal?: AbortSignal) {
  return request<{
    ok: boolean;
    errors: AscentTomlDiagnostic[];
    hidden: number;
    metric_command: string[] | null;
    proposer_command: string[] | null;
  }>("/wizard/ascent-toml/check", { method: "POST", body: JSON.stringify({ text }), signal });
}

export type NotificationEventType =
  | "budget_near"
  | "failed"
  | "finished"
  | "new_best"
  | "stuck"
  | "shared"
  | "approval_needed"
  | "question"
  | "answer_ready"
  | "product_news"
  | "phone_paired";
/** An event with a row in the preference grid. A paired phone is a security notice, so it has no switch. */
export type NotificationGridEvent = Exclude<NotificationEventType, "phone_paired">;
export type NotificationChannel = "inbox" | "email" | "chrome" | "slack" | "ios";
/** The channels a non-urgent event may wait on before it goes out. */
export type NotificationHeldChannel = Exclude<NotificationChannel, "inbox">;
type NotificationGrid = Record<NotificationGridEvent, Record<NotificationChannel, boolean>>;

export interface NotificationPreferences {
  /** Event type -> channel -> on. */
  grid: NotificationGrid;
  /** Minutes non-urgent events wait on the held channels. */
  hold_minutes: number;
  /** Channels whose non-urgent sends wait, and are dropped once the item is read. */
  held_channels: NotificationHeldChannel[];
  stuck_fraction: number;
  budget_alert_fraction: number;
  /** Whether the server can send to an iPhone; an older server does not say. */
  ios_configured?: boolean;
}

export interface NotificationPreferencesPatch {
  /** Only the cells to change. */
  grid?: Partial<Record<NotificationGridEvent, Partial<Record<NotificationChannel, boolean>>>>;
  hold_minutes?: number;
  held_channels?: NotificationHeldChannel[];
}

/** Fetch where each notification event is routed. */
export function getNotificationPreferences() {
  return inboxRequest<NotificationPreferences>("/account/notification-preferences");
}

/** Change grid cells and hold settings; untouched fields keep their value. */
export function updateNotificationPreferences(patch: NotificationPreferencesPatch) {
  return inboxRequest<NotificationPreferences>("/account/notification-preferences", {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

export interface LocalNotificationChannels {
  /** Delivery channel -> whether this Mac can deliver on it now. */
  channels: Record<Exclude<NotificationHeldChannel, "ios"> | "macos", boolean>;
  /** Event type -> whether it shows as a macOS notification. */
  macos: Record<NotificationGridEvent, boolean>;
  /** Whether non-urgent macOS notifications wait the hold. */
  macos_held: boolean;
}

/** One queued macOS notification for the Mac app to show. */
export interface NativeNotification {
  id: string;
  title: string;
  body: string;
  /** App path the notification opens. */
  url: string;
  tag: string;
}

/**
 * Read the Mac app's channel states and macOS cells. Hosted servers answer
 * 404 on this local-only route; that resolves to null so callers keep the
 * hosted UI.
 */
export async function getLocalNotificationChannels(): Promise<LocalNotificationChannels | null> {
  try {
    return await request<LocalNotificationChannels>("/local/notifications/channels");
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return null;
    throw err;
  }
}

/** Change macOS cells in the Mac app; untouched cells keep their value. */
export function updateLocalMacosCells(grid: Partial<Record<NotificationGridEvent, boolean>>) {
  return request<LocalNotificationChannels>("/local/notifications/macos", {
    method: "PATCH",
    body: JSON.stringify({ grid }),
  });
}

/** Add macOS to, or take it out of, the held channels in the Mac app. */
export function updateLocalMacosHeld(held: boolean) {
  return request<LocalNotificationChannels>("/local/notifications/macos", {
    method: "PATCH",
    body: JSON.stringify({ held }),
  });
}

export interface LocalHostedLinkStatus {
  linked: boolean;
  account_email?: string | null;
}

/** Read whether the Mac app is linked to a hosted account. Local-only route. */
export function getLocalHostedLinkStatus() {
  return request<LocalHostedLinkStatus>("/local/hosted-link/status");
}

/** Read the linked hosted account's name and email. Calls hosted through the local API. */
export function getLocalHostedWhoami() {
  return request<{ email?: string | null; name?: string | null; image?: string | null }>(
    "/local/hosted-link/whoami",
  );
}

/**
 * Read the linked hosted account's wallet through the local hosted proxy: the
 * same `/billing/wallet` the web app reads, so both show one balance. Call it
 * only after the link status says linked.
 */
export function getLocalHostedWallet() {
  return request<BillingWalletResponse>(apiPath("/billing/wallet", "hosted"));
}

/** Unlink the Mac app from its hosted account. Local runs and settings stay. */
export function unlinkLocalHostedLink() {
  return request<{ hosted_revoked: boolean }>("/local/hosted-link/unlink", { method: "POST" });
}

/** One side of the skills sync. */
type SkillsSyncSide = "mac" | "web";

/** A version from the account that needs an approval before it comes to this Mac. */
export type LocalSkillVersion = {
  id: string;
  name: string;
  digest: string;
  /** Who wrote it: "mac", "this_mac", "api_token" or "unknown". */
  source: string;
  /** The digest of the files it replaces on this Mac: "" without them, null when an item such as a link is in the way. */
  replaces: string | null;
};

/** What a sync button switches: all, the plugins only, one own skill (its folder) or one plugin (its id). */
export type SkillsSyncTarget =
  | { kind: "all" | "plugins" }
  | { kind: "skill" | "plugin"; name: string };

/** An MCP server of a plugin with a plain address, so it can go to the account. */
export type SkillsSyncServer = { name: string; url: string };

/** The skills sync of this Mac (SKY-1407), as the local API reports it. */
export type LocalSkillsSync = {
  /** The kept copies stay while the sync is off. One that is not `trusted` came from another device and needs an approval of its digest. */
  copies: Array<
    { side: SkillsSyncSide; kept_at: string } & (
      | { id: string; name: string; trusted: true }
      | (LocalSkillVersion & { trusted: false })
    )
  >;
} & (
  | {
      on: false;
      /** This Mac holds kept copies, but the linked account is not proven to be the one that made them. */
      copies_hidden: boolean;
    }
  | {
      on: true;
      syncing: boolean;
      synced_at: string | null;
      error: "offline" | "failed" | "folder" | null;
      /** Versions that wait for the user: a possible secret on this Mac, or another device's change. */
      waiting: Array<
        | { name: string; digest: string; side: "mac"; plugin?: string; secret?: boolean }
        | (LocalSkillVersion & { side: "web" })
      >;
      skipped: Array<{ name: string; reason: string; plugin?: string }>;
      /** The user's choices: a skill or plugin without an own choice follows `all` or `all_plugins`. */
      choice: {
        all: boolean;
        skills: Record<string, boolean>;
        all_plugins: boolean;
        plugins: Record<string, boolean>;
      };
      /** The plugins that sync, by id. */
      plugins: Record<
        string,
        {
          name: string;
          total: number;
          synced: number;
          waiting: number;
          servers: SkillsSyncServer[];
        }
      >;
    }
);

/** Read the state of the skills sync. */
export function getLocalSkillsSync() {
  return request<LocalSkillsSync>("/local/skills-sync");
}

/**
 * List what goes to the account when the user switches `target` on; `secret` marks a possible key.
 * Without a target it lists what is on now and still needs an approval.
 */
export function previewLocalSkillsSync(target?: SkillsSyncTarget) {
  const query = target ? `?${new URLSearchParams(target)}` : "";
  return request<{
    send: Array<{ name: string; digest: string; secret: boolean }>;
    skipped: Array<{ name: string; reason: string }>;
    plugins: Array<{
      id: string;
      name: string;
      servers: SkillsSyncServer[];
      send: Array<{ name: string; digest: string; secret: boolean }>;
      skipped: Array<{ name: string; reason: string }>;
    }>;
  }>(`/local/skills-sync/preview${query}`);
}

/**
 * Read how one exact version differs from this Mac. `text` is null for a removed file and for a
 * file that is not text, `cut` marks a text that is longer, and `runs` a file that can run.
 */
export function getLocalSkillVersionFiles(id: string, digest: string) {
  return request<{
    replaces: string | null;
    files: Array<{
      path: string;
      change: "added" | "changed" | "removed";
      text: string | null;
      cut: boolean;
      runs: boolean;
    }>;
  }>(`/local/skills-sync/files/${encodeURIComponent(id)}?digest=${encodeURIComponent(digest)}`);
}

/** Turn the skills sync, or only `target`, on or off; `approved` holds the exact versions the user agreed to. */
export function updateLocalSkillsSync(
  on: boolean,
  approved: Array<{ name: string; digest: string; side: SkillsSyncSide }> = [],
  target?: SkillsSyncTarget,
) {
  return request<LocalSkillsSync>("/local/skills-sync", {
    method: "PUT",
    body: JSON.stringify({ on, approved, target }),
  });
}

/** Put a kept copy of a skill back; `approved` is the digest that the user agreed to add to this Mac. */
export function restoreLocalSkillCopy(id: string, approved?: string) {
  return request<LocalSkillsSync>(
    `/local/skills-sync/copies/${encodeURIComponent(id)}/restore`,
    { method: "POST", body: JSON.stringify({ approved }) },
  );
}

/** A skill of one or more CLIs on this Mac; each source is a `ProviderLogo` slug and the CLI's name. */
export interface InstalledSkill {
  id: string;
  name: string;
  description: string;
  path: string;
  sources: Array<{ slug: string; name: string }>;
  enabled: boolean;
  /** False for a skill that the user cannot turn off, such as one from a company policy. */
  editable: boolean;
  /** False for a skill that belongs to a plugin or a CLI, not to the user. */
  deletable: boolean;
}

/** List the skills of every CLI on this Mac. */
export function getInstalledSkills() {
  return request<{ skills: InstalledSkill[] }>("/local/skills/installed").then((r) => r.skills);
}

/** List the files of one skill, its own Markdown file first. */
export function getInstalledSkillFiles(id: string) {
  return request<{ files: string[] }>(`/local/skills/installed/${id}`).then((r) => r.files);
}

/** Read one file of a skill; null when it is not text or is too large to show. `raw` keeps the whole file text. */
export function getInstalledSkillFile(id: string, path: string, raw = false) {
  return request<{ text: string | null }>(
    `/local/skills/installed/${id}/file?path=${encodeURIComponent(path)}&raw=${raw}`,
  ).then((r) => r.text);
}

/** Turn a skill on or off in every CLI that has it. */
export function setInstalledSkillEnabled(id: string, value: boolean) {
  return request<{ enabled: boolean }>(`/local/skills/installed/${id}/enabled?value=${value}`, {
    method: "PUT",
  });
}

/** Move a skill to the Trash. */
export function deleteInstalledSkill(id: string) {
  return request<{ deleted: boolean }>(`/local/skills/installed/${id}`, { method: "DELETE" });
}

/** Open a skill in the user's editor, or show it in Finder. */
export function openInstalledSkill(id: string, reveal: boolean) {
  return request<{ opened: boolean }>(`/local/skills/installed/${id}/open?reveal=${reveal}`, {
    method: "POST",
  }).then((r) => r.opened);
}

/** One copy of a plugin: the CLI that has it (`slug` is a `ProviderLogo` slug) and what the user can do with it. */
export interface PluginCopy {
  id: string;
  slug: string;
  cli: string;
  marketplace: string | null;
  version: string | null;
  enabled: boolean;
  can_switch: boolean;
  can_uninstall: boolean;
}

/** A skill of a plugin; the installed-skill file and open routes take its id. */
export type PluginSkill = Pick<InstalledSkill, "id" | "name" | "description" | "sources">;

/** An MCP server that a plugin brings, with the name that the plugin gives it. */
export interface PluginServer {
  name: string;
  type: "http" | "stdio";
  address: string | null;
  /** True for a web server of a copy that is on. The sync still leaves out one that needs a key. */
  can_sync: boolean;
}

/** A plugin of one or more CLIs on this Mac; it is on when one of its copies is on. */
export interface InstalledPlugin {
  id: string;
  name: string;
  description: string;
  author: string | null;
  has_logo: boolean;
  enabled: boolean;
  copies: PluginCopy[];
  /** The sync reads only the copies that are on, and it does not send a command. */
  skills: Array<PluginSkill & { can_sync: boolean }>;
  servers: PluginServer[];
}

/** One place that a directory plugin can come from, and the CLI that it installs in. */
export interface PluginOffer {
  id: string;
  slug: string;
  cli: string;
  marketplace: string;
}

/** A plugin of the user's marketplaces that is not on this Mac yet. */
export interface PluginDirectoryEntry {
  id: string;
  name: string;
  description: string;
  author: string | null;
  category: string | null;
  homepage: string | null;
  has_logo: boolean;
  offers: PluginOffer[];
}

const pluginPath = (id: string) => `/local/plugins/${encodeURIComponent(id)}`;
const copyParam = (copy?: string) => (copy ? `copy=${encodeURIComponent(copy)}` : "");

/** List the plugins of every CLI on this Mac. */
export function getInstalledPlugins() {
  return request<{ plugins: InstalledPlugin[] }>("/local/plugins").then((r) => r.plugins);
}

/** Turn a plugin on or off in every CLI that has it, or in the CLI of one copy. */
export function setInstalledPluginEnabled(id: string, value: boolean, copy?: string) {
  return request<InstalledPlugin>(`${pluginPath(id)}/enabled?value=${value}&${copyParam(copy)}`, {
    method: "PUT",
  });
}

/** Uninstall every copy of a plugin, or one copy. Null when no copy is left. */
export function uninstallPlugin(id: string, copy?: string) {
  return request<{ plugin: InstalledPlugin | null }>(`${pluginPath(id)}?${copyParam(copy)}`, {
    method: "DELETE",
  }).then((r) => r.plugin);
}

/** List the plugins that the CLIs on this Mac can install from their marketplaces. */
export function getPluginDirectory() {
  return request<{ plugins: PluginDirectoryEntry[] }>("/local/plugins/directory").then(
    (r) => r.plugins,
  );
}

/** Install a directory plugin from each of the named offers. */
export function installPlugin(id: string, offers: string[]) {
  return request<InstalledPlugin>(`/local/plugins/directory/${encodeURIComponent(id)}/install`, {
    method: "POST",
    body: JSON.stringify({ offers }),
  });
}

/** Add a plugin marketplace to one CLI, and get the new directory. */
export function addPluginMarketplace(source: string, slug: "claude-code" | "codex") {
  return request<{ plugins: PluginDirectoryEntry[] }>("/local/plugins/marketplaces", {
    method: "POST",
    body: JSON.stringify({ source, slug }),
  }).then((r) => r.plugins);
}

const pluginLogos = new Map<string, Promise<string | null>>();

/** Read a plugin's logo as an object URL, one time per theme; null when it has none. An `<img>` cannot send the sign-in. */
export function getPluginLogo(id: string, dark: boolean, directory: boolean) {
  const path = `/local/plugins/${directory ? "directory/" : ""}${encodeURIComponent(id)}/logo?dark=${dark}`;
  const started = pluginLogos.get(path);
  if (started) return started;
  const load = queueLogo(() => fetchWithAuthRetry(apiUrl(path), {}))
    .then(async (res) => (res.ok ? URL.createObjectURL(await res.blob()) : null))
    .catch(() => null)
    .then((url) => {
      if (!url) pluginLogos.delete(path);
      return url;
    });
  pluginLogos.set(path, load);
  return load;
}

/** This page's name in its focus reports. A reload gets a new one, and the server forgets the old one. */
let windowId: string | null = null;

/**
 * Lease the queued macOS notifications in the UI locale. A lease that is not
 * confirmed runs out, and the server hands those notifications out again.
 * The request also tells whether this window has the focus: an open chat
 * notifies its owner only while no window has it.
 */
export function claimNativeNotifications() {
  return request<{ items: NativeNotification[] }>("/local/notifications/native/claim", {
    method: "POST",
    body: JSON.stringify({
      locale: getActiveLocale(),
      window: (windowId ??= crypto.randomUUID()),
      focused: document.hasFocus(),
    }),
  });
}

/** Tell the server which claimed macOS notifications the app showed. */
export function confirmNativeNotifications(ids: string[]) {
  return request<{ confirmed: number }>("/local/notifications/native/confirm", {
    method: "POST",
    body: JSON.stringify({ ids }),
  });
}

export type NotificationTab = "focused" | "everything";

interface NotificationFacts {
  score?: number | null;
  /** A finished run whose final version has no score (SKY-751). */
  no_score?: boolean | null;
  /** Why a stopped run ended when its own budget is not the reason (SKY-1408). */
  stop_cause?: string | null;
  /** Score change versus the run's baseline. */
  delta?: number | null;
  /** Dollars spent. */
  spent?: number | null;
  /** The run's spending limit in dollars. */
  limit?: number | null;
  /** Seconds the run has taken. */
  duration?: number | null;
  /** A localized sentence (the news body, a share's details). */
  detail?: string | null;
  actor?: string | null;
  /** A share's kind: an invite, a role change or an ownership transfer. */
  kind?: "invite" | "role" | "transfer" | null;
  role?: string | null;
  /** The name of a phone that was paired. */
  phone?: string | null;
}

export interface NotificationItem {
  id: string;
  event_type: NotificationEventType;
  optimization_id: string | null;
  /** The run's name, or the news headline. */
  title: string;
  facts: NotificationFacts;
  link: string | null;
  focused: boolean;
  urgent: boolean;
  created_at: string;
  read_at: string | null;
}

export interface NotificationPage {
  items: NotificationItem[];
  next_cursor: string | null;
}

export interface NotificationUnreadCounts {
  focused: number;
  everything: number;
}

/** One page of the inbox, newest first. Never cached: it is polled. */
export function listNotifications(tab: NotificationTab, cursor?: string | null) {
  // The server hides the chat events from a Mac app that does not say that it can show them.
  const q = new URLSearchParams({ tab, chat_events: "true" });
  if (cursor) q.set("cursor", cursor);
  const source = inboxSource();
  return inboxRequest<NotificationPage>(`/notifications?${q.toString()}`, undefined, source).then(
    (page) => {
      if (!isLocalMode() || source !== "hosted") return page;
      return {
        ...page,
        items: page.items.map((item) => {
          if (!item.link) return item;
          const link = new URL(item.link, "https://skynet.invalid");
          const chat = link.pathname === "/chat" ? link.searchParams.get("chat") : null;
          if (chat) link.searchParams.set("chat", sourceKey("hosted", chat));
          else if (item.link.startsWith("/optimizations/")) link.searchParams.set("source", "hosted");
          else return item;
          return { ...item, link: `${link.pathname}${link.search}${link.hash}` };
        }),
      };
    },
  );
}

export function getNotificationUnreadCount() {
  return inboxRequest<NotificationUnreadCounts>("/notifications/unread-count?chat_events=true");
}

export function markNotificationRead(id: string) {
  return inboxRequest<{ marked: number }>(`/notifications/${encodeURIComponent(id)}/read`, {
    method: "POST",
  });
}

export function markAllNotificationsRead(tab: NotificationTab) {
  return inboxRequest<{ marked: number }>(`/notifications/read-all?tab=${tab}`, { method: "POST" });
}

/** Take one item out of the caller's inbox; held email, Chrome and Slack sends still go out. */
export function removeNotification(id: string) {
  return inboxRequest<{ removed: number }>(`/notifications/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

/** Take every item on a tab out of the caller's inbox. */
export function clearNotifications(tab: NotificationTab) {
  return inboxRequest<{ removed: number }>(`/notifications?tab=${tab}`, { method: "DELETE" });
}

/** The VAPID key browsers subscribe with; null while web push is off on the server. */
export function getPushVapidKey() {
  return accountRequest<{ public_key: string | null }>("/notifications/push/vapid-key");
}

/** Save (or refresh) this browser's web push subscription for the caller. */
export function savePushSubscription(subscription: {
  endpoint: string;
  keys: { p256dh: string; auth: string };
}) {
  return accountRequest<{ subscribed: boolean }>("/notifications/push/subscriptions", {
    method: "POST",
    body: JSON.stringify(subscription),
  });
}

/** Forget this browser's web push subscription; repeating it is harmless. */
export function deletePushSubscription(endpoint: string) {
  return accountRequest<{ subscribed: boolean }>("/notifications/push/subscriptions", {
    method: "DELETE",
    body: JSON.stringify({ endpoint }),
  });
}

export interface SlackConnection {
  /** Whether this server has a Slack app set up. */
  configured: boolean;
  connected: boolean;
  /** "broken": Slack refused the last post; sends are paused until fixed. */
  status: "connected" | "broken" | null;
  /** Slack's error code that broke the connection. */
  broken_reason: string | null;
  team_name: string | null;
  target: "dm" | "channel" | null;
  channel_id: string | null;
  channel_name: string | null;
}

export interface SlackChannelOption {
  id: string;
  name: string;
  is_private: boolean;
  /** Whether the app is already in the channel (it can only post where it is). */
  is_member: boolean;
}

/** Whether Slack is set up and where the caller's Slack notifications go. */
export function getSlackConnection() {
  return accountRequest<SlackConnection>("/notifications/slack");
}

/** Mint the "Add to Slack" URL; the page navigates to it. */
export function startSlackOAuth() {
  return request<{ authorize_url: string }>("/notifications/slack/oauth/start", { method: "POST" });
}

/** The channels the Slack app can see in the caller's workspace. */
export function listSlackChannels() {
  return accountRequest<{ channels: SlackChannelOption[]; truncated: boolean }>(
    "/notifications/slack/channels",
  );
}

/** Post to a channel, or (null) as a direct message from the app. */
export function updateSlackTarget(channelId: string | null) {
  return accountRequest<SlackConnection>("/notifications/slack", {
    method: "PATCH",
    body: JSON.stringify({ channel_id: channelId }),
  });
}

/** Revoke and forget the caller's Slack install; repeating it is harmless. */
export function disconnectSlack() {
  return accountRequest<SlackConnection>("/notifications/slack", { method: "DELETE" });
}

type ExperienceLevelValue = "guided" | "standard" | "expert";

export interface AccountExperience {
  level: ExperienceLevelValue | null;
  intake_completed: boolean;
  intake: Record<string, unknown> | null;
}

export interface AccountExperiencePatch {
  level?: ExperienceLevelValue;
  intake?: Record<string, unknown>;
  intake_completed?: boolean;
}

/** Fetch the caller's abstraction level and first-login setup answers. */
export function getAccountExperience() {
  return request<AccountExperience>("/account/experience");
}

/** Persist the caller's abstraction level and/or setup answers. */
export function updateAccountExperience(patch: AccountExperiencePatch) {
  return request<AccountExperience>("/account/experience", {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

/** Fetch what the caller wants the agent to know in every chat. */
export function getAgentInstructions() {
  return request<{ instructions: string }>("/account/agent-instructions");
}

/** Save the caller's agent instructions; an empty text clears them. */
export function updateAgentInstructions(instructions: string) {
  return request<{ instructions: string }>("/account/agent-instructions", {
    method: "PUT",
    body: JSON.stringify({ instructions }),
  });
}

/** Fetch which providers may serve the caller's platform-paid model calls. */
export function getModelPrivacy() {
  return request<ModelPrivacySettings>("/account/model-privacy");
}

/** Persist the caller's model data-privacy policy. */
export function updateModelPrivacy(settings: ModelPrivacySettings) {
  return request<ModelPrivacySettings>("/account/model-privacy", {
    method: "PUT",
    body: JSON.stringify(settings),
  });
}

/**
 * Read the account's custom color theme. The backend that serves the app
 * answers; a linked Mac app's backend reads the hosted account's theme.
 * The value is unchecked: pass it through `parseCustomTheme`.
 */
export function getAppTheme() {
  return request<{ custom_theme: unknown }>("/account/app-theme");
}

/** Remove the account's custom color theme (Settings → Appearance → Remove colors). */
export function deleteAppTheme() {
  return request<{ custom_theme: null }>("/account/app-theme", { method: "DELETE" });
}

/** One saved look mod, as Settings → Mods lists it. */
export interface LookMod {
  name: string;
  version: string;
  description: string;
  label: string | null;
  on: boolean;
  updated_at: string | null;
}

/** A mod change; `client_patch.custom_theme` comes back when the app's colors change. */
export interface LookModResult {
  ok: boolean;
  client_patch?: { custom_theme: unknown };
}

/** List the account's look mods. A mod is on while the app's colors come from it. */
export function listMods() {
  return request<{ mods: LookMod[]; limit: number }>("/agent/mods");
}

/** Turn a look mod on (apply its colors) or off (clear them when it is on). */
export function setModEnabled(name: string, enabled: boolean) {
  return request<LookModResult>("/agent/mods/enabled", {
    method: "POST",
    body: JSON.stringify({ name, enabled }),
  });
}

/** Delete a look mod; deleting the mod that is on also clears the colors. */
export function deleteMod(name: string) {
  return request<LookModResult>("/agent/mods/delete", {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

/** One skill of the account, without its files (SKY-1404). */
export interface AccountSkill {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  /** False when the agent loads the skill only after the user types `$name`. */
  listed: boolean;
}

/** List the skills of the account, by name. */
export function listAccountSkills() {
  return request<{ skills: AccountSkill[] }>("/agent/skills");
}

/** Add one skill from its files; each path starts with the skill's folder, or is `SKILL.md`. */
export function addAccountSkill(files: ReadonlyArray<{ path: string; file: File }>) {
  const body = new FormData();
  for (const { file } of files) body.append("files", file);
  // A multipart filename keeps only its last part, so the paths go apart.
  body.append("paths", JSON.stringify(files.map(({ path }) => path)));
  return request<AccountSkill>("/agent/skills", { method: "POST", body });
}

/** Turn a skill on or off. */
export function setAccountSkillEnabled(id: string, enabled: boolean) {
  return request<AccountSkill>(`/agent/skills/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify({ enabled }),
  });
}

/** Delete a skill with its files. */
export function deleteAccountSkill(id: string) {
  return request<void>(`/agent/skills/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** How one BYOK key routes a run (SKY-959, SKY-960). */
export type ByokKeyMode = "prefer" | "required" | "exclusive";

/** One stored key's routing. */
export interface ByokKeyRouting {
  id: string;
  mode: ByokKeyMode;
}

/** The routing of each stored key. */
export interface ByokRouting {
  keys: ByokKeyRouting[];
}

/** A change to one key's routing; a field that is not sent stays as it is. */
export interface ByokKeyRoutingChanges {
  mode?: ByokKeyMode;
}

/** Read the routing of each of the caller's keys. */
export function getByokRouting() {
  return request<ByokRouting>("/account/byok-routing");
}

/** Change one key's routing mode. */
export function updateByokKeyRouting(id: string, changes: ByokKeyRoutingChanges) {
  return request<ByokKeyRouting>(`/billing/byok/keys/${encodeURIComponent(id)}/routing`, {
    method: "PATCH",
    body: JSON.stringify(changes),
  });
}

/** Fetch whether the caller's new runs bill setup checks to the balance only. */
export function getSetupBilling() {
  return request<SetupBillingSettings>("/account/setup-billing");
}

/** Persist whether the caller's new runs bill setup checks to the balance only. */
export function updateSetupBilling(settings: SetupBillingSettings) {
  return request<SetupBillingSettings>("/account/setup-billing", {
    method: "PUT",
    body: JSON.stringify(settings),
  });
}

export type AccountExportFormat = "json" | "csv" | "xlsx" | "parquet" | "feather" | "pkl";

export interface AccountExportStatus {
  state: "none" | "building" | "ready" | "failed";
  format: AccountExportFormat | null;
  /** When a ready file is deleted. */
  expires_at: string | null;
}

/** Build a file with every record the caller owns, on the server. A running build is not started twice. */
export function startAccountExport(format: AccountExportFormat) {
  return request<AccountExportStatus>(
    `/account/export/start?format=${encodeURIComponent(format)}`,
    { method: "POST" },
  );
}

/** Read whether the caller's export is being built, is ready or failed. */
export function getAccountExport() {
  return request<AccountExportStatus>("/account/export/status");
}

/** Make a link that downloads the caller's ready export for a short time without a sign-in. */
export async function createAccountExportLink(): Promise<string> {
  const { url } = await request<{ url: string }>("/account/export/link", { method: "POST" });
  return url.startsWith("/") ? `${apiBase()}${url}` : url;
}

/** Irreversibly delete the caller's account and all its data. */
export function deleteAccount() {
  return request<AccountDeletionResult>("/account/delete", { method: "POST" });
}

export interface BillingUsageEntry {
  id: string;
  at: string;
  label: string;
  model: string | null;
  cents: number;
  kind: string;
}

/** The backend's live pricing terms (markups, BYOK fee, top-up fee). */
interface BillingPricingTerms {
  usage_markup: number;
  /** Absent from an older backend, which applies `usage_markup` to sandbox usage too. */
  sandbox_markup?: number;
  byok_fee_fraction: number;
  purchase_fee_rate: number;
  purchase_fee_fixed_cents: number;
}

/** The caller's wallet as the backend reports it (snake_case mirrors the API). */
export interface BillingWalletResponse {
  balance_cents: number;
  usage: BillingUsageEntry[];
  /** Absent from a backend older than the frontend (e.g. mid-deploy). */
  pricing?: BillingPricingTerms;
}

/** Fetch the caller's wallet. Reads work even without Stripe. */
export function getWallet() {
  return cachedGet<BillingWalletResponse>("/billing/wallet", 0);
}

/** The token types and billed cost by type of a usage bucket or model. */
export interface BillingUsageSplit {
  input_tokens?: number;
  output_tokens?: number;
  /** The token types and billed cost by type behind the spend; absent from an older backend.
   *  The costs are micro-USD. Rows written before the split count as zero. */
  cache_read_tokens?: number;
  cache_write_tokens?: number;
  reasoning_tokens?: number;
  input_cost_micro_usd?: number;
  cache_read_cost_micro_usd?: number;
  cache_write_cost_micro_usd?: number;
  output_cost_micro_usd?: number;
  cache_savings_micro_usd?: number;
}

/** One day's (or hour's) billed run spend, calls and tokens (the usage dashboard's time series). */
export interface BillingUsageDay extends BillingUsageSplit {
  date: string;
  billed_cents: number;
  // Optional: a backend older than this frontend sends only date and cents.
  runs?: number;
  /** The hour start (ISO, UTC) of an hour bucket; absent on a day bucket. */
  hour_start?: string | null;
}

/** One model's share of run spend over the window. */
export interface BillingUsageModel extends BillingUsageSplit {
  model: string | null;
  cents: number;
  runs: number;
}

/** A date-ranged usage rollup for the Usage dashboard (snake_case mirrors the API). */
export interface BillingUsageResponse {
  start: string;
  end: string;
  billed_cents: number;
  runs: number;
  by_day: BillingUsageDay[];
  by_model: BillingUsageModel[];
  entries: BillingUsageEntry[];
  /** "hour" for a window of one day or less; absent from an older backend. */
  resolution?: "hour" | "day";
  /** One bucket per hour from ``start`` when ``resolution`` is "hour". */
  by_hour?: BillingUsageDay[];
}

/**
 * Fetch a date-ranged usage rollup (totals + per-day + per-model + recent rows).
 * `start`/`end` are ISO-8601; omit both for the backend's default 30-day window.
 * A linked Mac reads the hosted account's usage; otherwise the local backend's.
 */
/** Usage for a time range: the web account's by default, or this server's own with `source` "local".
 *  `tz` (IANA) picks the calendar days of the per-day series; the backend uses UTC without it. */
export function getUsage(start?: string, end?: string, source: ApiSource = "hosted", tz?: string) {
  const params = new URLSearchParams();
  if (start) params.set("start", start);
  if (end) params.set("end", end);
  if (tz) params.set("tz", tz);
  const qs = params.toString();
  const path = `/billing/usage${qs ? `?${qs}` : ""}`;
  return source === "hosted"
    ? accountRequest<BillingUsageResponse>(path)
    : request<BillingUsageResponse>(path);
}

/** Display-safe billing address fields stored on the Stripe customer. */
export interface BillingAddressResponse {
  line1: string | null;
  line2: string | null;
  city: string | null;
  state: string | null;
  postal_code: string | null;
  country: string | null;
}

/** Masked saved payment method. Full payment credentials never reach the app. */
interface BillingPaymentMethod {
  id: string;
  type: string;
  brand: string | null;
  last4: string | null;
  exp_month: number | null;
  exp_year: number | null;
  is_default: boolean;
  holder_name: string | null;
}

/** Stripe-backed billing details for the authenticated account. */
export interface BillingProfileResponse {
  available: boolean;
  has_customer: boolean;
  email: string | null;
  name: string | null;
  phone: string | null;
  address: BillingAddressResponse;
  payment_methods: BillingPaymentMethod[];
}

/** One completed Stripe Checkout purchase. Amount is in the currency's minor unit. */
export interface BillingTransaction {
  id: string;
  at: string;
  amount: number;
  currency: string;
  status: "paid" | "processing" | "refunded" | "partially_refunded" | "disputed";
  cents: number | null;
  pack_id: string | null;
  document_url: string | null;
}

/** Date-ranged Stripe purchase history for the authenticated account. */
export interface BillingTransactionsResponse {
  available: boolean;
  entries: BillingTransaction[];
}

/** Fetch billing contact details and masked saved payment methods from Stripe. */
export function getBillingProfile() {
  return accountRequest<BillingProfileResponse>("/billing/profile");
}

/** Fetch completed Stripe purchases over an optional ISO-8601 date window; a linked Mac reads hosted. */
export function getBillingTransactions(start?: string, end?: string) {
  const params = new URLSearchParams();
  if (start) params.set("start", start);
  if (end) params.set("end", end);
  const qs = params.toString();
  return accountRequest<BillingTransactionsResponse>(`/billing/transactions${qs ? `?${qs}` : ""}`);
}

/** Start a Stripe Customer Portal session for billing or payment-method management. */
export function createBillingPortalSession(flow: "manage" | "payment_method") {
  return request<{ url: string }>("/billing/portal", {
    method: "POST",
    body: JSON.stringify({ flow }),
  });
}

/** Edit a saved payment method's expiry and holder name, or make it the default. */
export function updatePaymentMethod(
  id: string,
  changes: {
    exp_month?: number;
    exp_year?: number;
    holder_name?: string;
    make_default?: boolean;
  },
) {
  return request<BillingProfileResponse>(`/billing/payment-methods/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(changes),
  });
}

/** Remove a saved payment method from the account. */
export function removePaymentMethod(id: string) {
  return request<BillingProfileResponse>(`/billing/payment-methods/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

/** Start a Stripe Checkout session for a top-up; redirect the browser to `.url`. */
export function createCheckoutSession(purchase: { packId: string } | { cents: number }) {
  return request<{ url: string }>("/billing/checkout", {
    method: "POST",
    body: JSON.stringify(
      "packId" in purchase ? { pack_id: purchase.packId } : { cents: purchase.cents },
    ),
  });
}

/**
 * Start an in-app Stripe Embedded Checkout for a top-up. The desktop app shows the card form
 * itself; the purchase belongs to the web account, so a local call goes to the hosted API.
 */
export function createEmbeddedCheckout(purchase: { packId: string } | { cents: number }) {
  return accountRequest<{ client_secret: string; publishable_key: string }>(
    "/billing/embedded-checkout",
    {
      method: "POST",
      body: JSON.stringify(
        "packId" in purchase ? { pack_id: purchase.packId } : { cents: purchase.cents },
      ),
    },
  );
}

/** One stored BYOK provider connection as the backend reports it — masked, never the secret. */
export interface ProviderKeyResponse {
  id: string;
  provider: string;
  label?: string | null;
  last4: string;
  /** How long the masked key looks: rounded down and capped. Absent from older backends. */
  shown_length?: number;
  api_base?: string | null;
  status: "verified" | "unverified" | "invalid";
  added_at: string;
  /** True when the key is turned off; runs never use it. Absent from older backends. */
  disabled?: boolean;
  /** Place in the account's key order; runs use the first enabled key of a provider. */
  sort_order?: number;
}

/** Optional connection metadata sent alongside a saved key. */
export interface SaveProviderKeyOptions {
  label?: string | null;
  apiBase?: string | null;
  params?: Record<string, unknown>;
}

/** The caller's stored BYOK provider keys, masked. */
export interface ProviderKeysResponse {
  keys: ProviderKeyResponse[];
  /** Whether "Continue with OpenRouter" can mint and store a key on this deployment. */
  openrouter_oauth_available?: boolean;
}

/** List the caller's stored BYOK provider keys (masked). Reads work without the vault key. */
export function getProviderKeys() {
  return request<ProviderKeysResponse>("/billing/byok/keys");
}

/** List BYOK models available through the caller's verified stored connections. */
/** The web account's managed model catalog, read through the Mac's hosted proxy (SKY-340). */
export function getHostedModels() {
  return request<ModelCatalogResponse>("/models", undefined, "hosted");
}

/** Start a metric-hardening job for one setup draft (SKY-355). */
export function createHardeningJob(body: CreateHardeningJobRequest) {
  return request<HardeningJob>("/hardening/jobs", { method: "POST", body: JSON.stringify(body) });
}

/** Read one metric-hardening job. */
export function getHardeningJob(jobId: string, signal?: AbortSignal) {
  return request<HardeningJob>(`/hardening/jobs/${encodeURIComponent(jobId)}`, { signal });
}

/** The draft's newest metric-hardening job, or null when it has none. */
export function getLatestHardeningJob(draftId: string, signal?: AbortSignal) {
  const query = new URLSearchParams({ draft_id: draftId });
  return request<HardeningJob | null>(`/hardening/jobs?${query}`, { signal });
}

/** Confirm or reject one exploit of the current round. */
export function setHardeningExploitVerdict(jobId: string, exploitId: string, confirmed: boolean) {
  return request<HardeningJob>(
    `/hardening/jobs/${encodeURIComponent(jobId)}/exploits/${encodeURIComponent(exploitId)}/verdict`,
    { method: "POST", body: JSON.stringify({ confirmed }) },
  );
}

/** Approve or reject the drafted metric fix; a reject with a note asks for a new draft, one without stops the loop. */
export function decideHardeningFix(jobId: string, approve: boolean, note?: string) {
  return request<HardeningJob>(`/hardening/jobs/${encodeURIComponent(jobId)}/fix`, {
    method: "POST",
    body: JSON.stringify(note === undefined ? { approve } : { approve, note }),
  });
}

/** End a job that waits for a review or a fix decision as a clean stop. */
export function stopHardeningJob(jobId: string) {
  return request<HardeningJob>(`/hardening/jobs/${encodeURIComponent(jobId)}/stop`, {
    method: "POST",
  });
}

/** Put a failed, stale or rejected job back to work. */
export function retryHardeningJob(jobId: string) {
  return request<HardeningJob>(`/hardening/jobs/${encodeURIComponent(jobId)}/retry`, {
    method: "POST",
  });
}

export function getByokModels(source?: ApiSource, chat = false) {
  return request<ModelCatalogResponse>(`/billing/byok/models${chat ? "?chat=true" : ""}`, undefined, source);
}

/**
 * Save (or rotate) a BYOK provider connection. The secret is encrypted at rest
 * on the backend and verified on entry — against `apiBase` when given, so a
 * custom endpoint is checked too. The response carries only the masked tail and
 * the entry-time verify verdict; the plaintext is never echoed back.
 */
export function saveProviderKey(provider: string, secret: string, opts?: SaveProviderKeyOptions) {
  return request<ProviderKeyResponse>("/billing/byok/keys", {
    method: "PUT",
    body: JSON.stringify({
      provider,
      secret,
      label: opts?.label ?? null,
      api_base: opts?.apiBase ?? null,
      params: opts?.params ?? {},
    }),
  });
}

/**
 * Add one more BYOK key. Unlike {@link saveProviderKey} it never replaces a
 * saved key, so an account can keep many keys for one provider.
 */
export function addProviderKey(provider: string, secret: string, opts?: SaveProviderKeyOptions) {
  return request<ProviderKeyResponse>("/billing/byok/keys", {
    method: "POST",
    body: JSON.stringify({
      provider,
      secret,
      label: opts?.label ?? null,
      api_base: opts?.apiBase ?? null,
      params: opts?.params ?? {},
    }),
  });
}

/** Fields of one stored key to change; omitted fields stay as they are. */
export interface UpdateProviderKeyChanges {
  /** New name; an empty string removes it. */
  label?: string;
  disabled?: boolean;
  /** New plaintext secret; it is verified again. */
  secret?: string;
  /** Endpoint for the new secret; only sent with `secret`. */
  apiBase?: string | null;
}

/** Change one stored BYOK key by id: its label, on or off, or a new secret. */
export function updateProviderKey(id: string, changes: UpdateProviderKeyChanges) {
  const body: Record<string, unknown> = {};
  if (changes.label !== undefined) body.label = changes.label;
  if (changes.disabled !== undefined) body.disabled = changes.disabled;
  if (changes.secret !== undefined) {
    body.secret = changes.secret;
    body.api_base = changes.apiBase ?? null;
  }
  return request<ProviderKeyResponse>(`/billing/byok/keys/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

/** Re-run the verify probe against one stored BYOK key (by id) and return the fresh verdict. */
export function verifyProviderKey(id: string) {
  return request<ProviderKeyResponse>(`/billing/byok/keys/${encodeURIComponent(id)}/verify`, { method: "POST" });
}

/**
 * Begin "Continue with OpenRouter": returns the OpenRouter sign-in URL. The
 * backend callback saves the minted key like a pasted one and redirects back to
 * the providers tab (with `?byok_error=<code>` on failure).
 */
export function startOpenRouterOAuth() {
  return request<{ authorize_url: string }>("/billing/byok/openrouter/oauth/start", {
    method: "POST",
  });
}

/** Forget one stored BYOK key (by id); returns the remaining masked keys. */
export function removeProviderKey(id: string) {
  return request<ProviderKeysResponse>(`/billing/byok/keys/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** One outside-service account link (a "connector") for the caller, never carrying the secret. */
export interface ConnectorStatus {
  provider: string;
  connected: boolean;
  status: "connected" | "invalid" | null;
  account_label: string | null;
  auth_method: "oauth" | "token" | "service_account" | "credentials" | null;
  /** Whether the deployment can offer "Continue with <provider>" (OAuth app configured). */
  oauth_available: boolean;
  connected_at: string | null;
}

/** Envelope for ``GET /connectors``. */
export interface ConnectorListResponse {
  connectors: ConnectorStatus[];
}

/** One Hugging Face Hub dataset search hit. */
export interface HubDataset {
  id: string;
  author: string | null;
  downloads: number;
  likes: number;
  private: boolean;
  gated: boolean;
  last_modified: string | null;
}

/** One ``(config, split)`` of a Hub dataset with its size when the viewer knows it. */
export interface HubSplit {
  config: string;
  split: string;
  num_rows: number | null;
  num_bytes: number | null;
}

/** The first rows of a Hub split, as the dataset viewer describes them. */
export interface HubPreview {
  columns: Array<{ name: string; type: string }>;
  rows: Array<Record<string, unknown>>;
  num_rows_total: number | null;
}

/** List the caller's connectors (one entry per supported provider). */
export function getConnectors(source?: ApiSource) {
  return request<ConnectorListResponse>("/connectors", undefined, source);
}

/** A secret saved on the account; its value never comes back from the server. */
export interface SavedSecret {
  id: string;
  name: string;
  /** The only hosts a run may send this secret to. The server enforces the list; empty means no host. */
  allowed_hosts: string[];
  /** A network secret's header: only the network of a web chat's sandbox adds it, and no run can use the secret. */
  header: string | null;
  created_at: string;
  updated_at: string;
}

export function listSavedSecrets() {
  return request<{ secrets: SavedSecret[] }>("/secrets");
}

/** Browser event fired when a saved secret is saved or deleted, so an open run setup reads the names again. */
export const SAVED_SECRETS_CHANGED_EVENT = "saved-secrets-changed";

function announceSavedSecretsChange(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(SAVED_SECRETS_CHANGED_EVENT));
}

/**
 * Save a secret under `name`, replacing the value and hosts of one already
 * saved under it. `allowedHosts` are the hosts the user approves; a run may
 * send the secret to no other host. A `header` makes it a network secret;
 * without one the saved secret has no header.
 */
export async function saveSecret(
  name: string,
  value: string,
  allowedHosts: string[],
  header?: string,
) {
  const saved = await request<SavedSecret>("/secrets", {
    method: "PUT",
    body: JSON.stringify({ name, value, allowed_hosts: allowedHosts, ...(header ? { header } : {}) }),
  });
  announceSavedSecretsChange();
  return saved;
}

/** Forget one saved secret. The route returns 204. */
export async function deleteSavedSecret(id: string): Promise<void> {
  const res = await fetchWithAuthRetry(`${apiBase()}/secrets/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  if (!res.ok) {
    const parsed = parseError(await res.text().catch(() => ""));
    throw new ApiError(
      parsed.message ?? formatMsg("auto.shared.lib.api.template.1", { p1: res.status }),
      { status: res.status, code: parsed.code, params: parsed.params },
    );
  }
  announceSavedSecretsChange();
}

/** How reading a local folder's root `.env` file went; only `found` carries names. */
export type LocalEnvStatus = "found" | "missing" | "unsafe" | "too_large" | "unreadable" | "not_picked";

/** A `.env` line the import does not use; `name` is null when it could be part of a value. */
export interface LocalEnvSkipped {
  line: number;
  name: string | null;
  reason: string;
}

/** The names in a local folder's `.env` file, never values. `clash` is true when the name is saved with another value. */
export interface LocalEnvPreview {
  status: LocalEnvStatus;
  entries: Array<{ name: string; clash: boolean }>;
  skipped: LocalEnvSkipped[];
}

/** What a `.env` import saved; `secrets` holds every `.env` name that is saved now. */
export interface LocalEnvImport {
  status: LocalEnvStatus;
  imported: string[];
  replaced: string[];
  kept: string[];
  secrets: SavedSecret[];
  skipped: LocalEnvSkipped[];
}

/** List the names in a local folder's root `.env` file (desktop app only, SKY-994). */
export function previewLocalEnvSecrets(path: string, signal?: AbortSignal) {
  return request<LocalEnvPreview>(`/secrets/local-env?path=${encodeURIComponent(path)}`, { signal });
}

/**
 * Save a local folder's `.env` pairs as saved secrets (desktop app only, SKY-994).
 * The server reads the file, so no value passes through the browser. A name
 * saved with another value changes only when `replace` names it.
 */
export async function importLocalEnvSecrets(path: string, replace: string[]) {
  const result = await request<LocalEnvImport>("/secrets/local-env/import", {
    method: "POST",
    body: JSON.stringify({ path, replace }),
  });
  if (result.imported.length + result.replaced.length > 0) announceSavedSecretsChange();
  return result;
}

/**
 * Link Hugging Face with a pasted access token. The token is verified against
 * the Hub and encrypted at rest on the backend; it is never echoed back.
 */
export function saveHuggingFaceToken(token: string) {
  return request<ConnectorListResponse>("/connectors/huggingface/token", {
    method: "PUT",
    body: JSON.stringify({ token }),
  });
}

/** Forget the caller's Hugging Face credentials; returns the updated list. */
export function removeHuggingFaceConnector() {
  return request<ConnectorListResponse>("/connectors/huggingface", { method: "DELETE" });
}

/** Mint the Hugging Face OAuth authorize URL the browser should be sent to. */
export function startHuggingFaceOAuth() {
  return request<{ authorize_url: string }>("/connectors/huggingface/oauth/start", {
    method: "POST",
  });
}

/** Search Hub datasets as the caller (anonymously when unlinked). */
export function searchHuggingFaceDatasets(search: string, limit = 30) {
  const params = new URLSearchParams({ search, limit: String(limit) });
  return request<{ datasets: HubDataset[] }>(`/connectors/huggingface/datasets?${params}`);
}

/** List the importable configs/splits of one Hub dataset. */
export function getHuggingFaceSplits(repoId: string) {
  return request<{ splits: HubSplit[] }>(`/connectors/huggingface/datasets/${repoId}/splits`);
}

/** Preview the first rows of a Hub split. */
export function previewHuggingFaceSplit(repoId: string, config: string, split: string) {
  const params = new URLSearchParams({ config, split });
  return request<HubPreview>(`/connectors/huggingface/datasets/${repoId}/preview?${params}`);
}

/** Import a whole Hub split into the caller's library (gated by the file cap and storage quota). */
export function importHuggingFaceDataset(body: {
  repo_id: string;
  config: string;
  split: string;
  name?: string;
}) {
  return changesStorage(
    request<SaveDatasetResponse>("/connectors/huggingface/import", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  );
}

/** Every connector the backend knows, in the order ``GET /connectors`` lists them. */
export type ConnectorProvider =
  | "huggingface"
  | "github"
  | "gitlab"
  | "langfuse"
  | "notion";

/** A host that Skynet can read, clone and publish a repository on. */
export type RepoHost = "github" | "gitlab";

/** Every repository host, in the order the picker shows them. */
export const REPO_HOSTS: readonly RepoHost[] = ["github", "gitlab"];

/** Each repository host's brand name, the same in every language. */
export const REPO_HOST_NAMES: Record<RepoHost, string> = {
  github: "GitHub",
  gitlab: "GitLab",
};

/** One row of a connector's browse listing: a folder to descend into or a file to import. */
export interface ConnectorEntry {
  ref: string;
  name: string;
  kind: "folder" | "file";
  size: number | null;
  modified: string | null;
}

/**
 * Link a provider with pasted credentials (token, service-account key, access
 * keys…). The backend verifies them against the service and encrypts them at
 * rest; they are never echoed back.
 */
export function saveConnectorCredentials(
  provider: ConnectorProvider,
  fields: Record<string, string>,
) {
  return request<ConnectorListResponse>(`/connectors/${provider}/credentials`, {
    method: "PUT",
    body: JSON.stringify({ fields }),
  });
}

/** Forget the caller's credentials for one provider; returns the updated list. */
export function removeConnector(provider: ConnectorProvider) {
  return request<ConnectorListResponse>(`/connectors/${provider}`, { method: "DELETE" });
}

/** Mint the OAuth authorize URL for a provider the browser should be sent to. */
export function startConnectorOAuth(provider: ConnectorProvider) {
  // A caller that wants the callback to return to it remembers its path after this resolves.
  forgetOAuthReturn();
  return request<{ authorize_url: string }>(`/connectors/${provider}/oauth/start`, {
    method: "POST",
  });
}

/** List what the linked account can see at ``location`` (empty for the root). */
export function browseConnector(provider: ConnectorProvider, location: string, search: string) {
  const params = new URLSearchParams({ location, search });
  return request<{ entries: ConnectorEntry[]; location_url?: string | null }>(
    `/connectors/${provider}/browse?${params}`,
  );
}

/** One repository the linked GitHub account can see, as the repository picker shows it. */
export interface GithubRepository {
  full_name: string;
  /** Null when the Mac's git reads a typed repository and cannot tell (SKY-1249). */
  private: boolean | null;
  description: string | null;
  language: string | null;
  default_branch: string | null;
  pushed_at: string | null;
}

/**
 * The linked account's repositories, most recently pushed first. A ``search``
 * written as ``owner/name`` also offers that public repository by itself.
 */
export async function listGithubRepositories(search: string, host: RepoHost = "github") {
  const params = new URLSearchParams({ search });
  return request<{ repositories: GithubRepository[] }>(
    `${pickerPath("repos", host)}?${params}`,
  );
}

/** What a new repository is seeded with: the task as README.md, plus the scorer and cases when given. */
export interface CreateGithubRepositoryRequest {
  name: string;
  private: boolean;
  description?: string | null;
  objective: string;
  scorer_code?: string | null;
  cases?: Array<Record<string, unknown>> | null;
}

/** The new repository, its default branch and the commit that seeds it. */
export interface CreatedGithubRepository {
  full_name: string;
  default_branch: string;
  commit: string;
}

/** Create a repository in the linked host account and push its first commit. */
export function createGithubRepository(
  body: CreateGithubRepositoryRequest,
  host: RepoHost = "github",
) {
  return request<CreatedGithubRepository>(`/connectors/${host}/repos`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

/** A repository's branch names and its default branch. */
export async function listGithubBranches(repo: string, host: RepoHost = "github") {
  const params = new URLSearchParams({ repo });
  return request<{ default_branch: string | null; branches: string[] }>(
    `${pickerPath("branches", host)}?${params}`,
  );
}

/** The picker list path; only the Mac app lists GitHub with its own git. */
function pickerPath(list: "repos" | "branches", host: RepoHost) {
  return gitPickerPath(list, host, isLocalMode());
}

/** What a web chat loads from its repository. Hooks and MCP servers run code from it. */
export interface ChatRepositoryConfig {
  instructions: boolean;
  skills: boolean;
  hooks: boolean;
  mcp_servers: boolean;
}

/** What a web chat's sandbox starts with (SKY-1406). */
export interface ChatEnvironmentBody {
  name: string;
  setup_script: string;
  /** The variables as `.env` text. */
  variables: string;
  network_level: "none" | "limited" | "full";
  /** The user's own hosts; only the level `limited` uses them. */
  allowed_hosts: string[];
  /** Whether `limited` also allows the package and container registries. */
  allow_package_managers: boolean;
  image: string | null;
  dockerfile: string | null;
  repository_config: ChatRepositoryConfig;
}

export interface ChatEnvironment extends ChatEnvironmentBody {
  id: string;
  is_default: boolean;
  /** When the files after the setup were saved; null when no copy can start a chat. */
  saved_at: string | null;
  setup: {
    state: "running" | "done" | "failed" | "stopped";
    reason: string | null;
    output: string;
    at: string;
  } | null;
}

const CHAT_ENVIRONMENTS_PATH = "/agent/environments";

/** List the user's environments, the default one included. */
export async function listChatEnvironments(signal?: AbortSignal): Promise<ChatEnvironment[]> {
  const list = await request<{ environments: ChatEnvironment[] }>(CHAT_ENVIRONMENTS_PATH, { signal });
  return list.environments;
}

/** Create an environment, or replace the one with this id. */
export async function saveChatEnvironment(id: string | null, body: ChatEnvironmentBody) {
  const path = id ? `${CHAT_ENVIRONMENTS_PATH}/${encodeURIComponent(id)}` : CHAT_ENVIRONMENTS_PATH;
  return request<ChatEnvironment>(path, { method: id ? "PUT" : "POST", body: JSON.stringify(body) });
}

/** Take an environment out of the list. Chats that use it go on. */
export async function archiveChatEnvironment(id: string) {
  return request<void>(`${CHAT_ENVIRONMENTS_PATH}/${encodeURIComponent(id)}/archive`, { method: "POST" });
}

/** Start only the setup of an environment, to test it. The list shows how it goes. */
export async function runChatEnvironmentSetup(id: string) {
  return request<ChatEnvironment>(`${CHAT_ENVIRONMENTS_PATH}/${encodeURIComponent(id)}/setup`, { method: "POST" });
}

/** One changed file of a web chat's repository copy (SKY-1409). */
export interface ChatChangedFile {
  path: string;
  /** Its path before a rename. */
  old_path: string | null;
  change: "added" | "edited" | "removed" | "renamed";
  /** Null when the file is too large to compare. */
  added: number | null;
  removed: number | null;
  /** Why there are no lines to show. */
  note: "too_large" | "binary" | "link" | "mode" | "private" | null;
  /** Some changed lines are left out. */
  cut: boolean;
  /** Neighboring lines; the first character of a line is " ", "+" or "-", as in git's patch. */
  hunks: Array<{ old_start: number; new_start: number; lines: string[] }>;
}

/** What a web chat changed since its copy left its branch. */
export interface ChatChanges {
  repository: string | null;
  /** The repository's folder in the sandbox. */
  folder: string;
  /** The chat's branch; null is the default branch. */
  branch: string | null;
  commit: string | null;
  /** All changed files; `files` holds only the first ones. */
  file_count: number;
  added: number;
  removed: number;
  /** Changed files that are in no total. */
  uncounted: number;
  max_files: number;
  max_lines: number;
  files: ChatChangedFile[];
  /** The turns of a local chat that have their own diff, oldest first. */
  turns?: number[];
}

/**
 * Compare the chat's copy of `repository` with its own branch, or with the branch `against`.
 * An empty `repository` is the folder of a local chat. `turn` shows only what that turn changed.
 */
export function getChatChanges(
  chatId: string,
  repository: string,
  against: string,
  source: ApiSource,
  signal?: AbortSignal,
  { turn = null, ignoreSpace = false }: { turn?: number | null; ignoreSpace?: boolean } = {},
) {
  const query = new URLSearchParams({
    repository,
    ...(against ? { against } : {}),
    ...(turn === null ? {} : { turn: String(turn) }),
    ...(ignoreSpace ? { ignore_space: "true" } : {}),
  });
  return request<ChatChanges>(
    `/agent/conversations/${encodeURIComponent(chatId)}/changes?${query}`,
    { signal },
    source,
  );
}

/** The branches of a local chat's folder. */
export interface ChatBranches {
  git: boolean;
  current: string | null;
  /** The branch that the changes compare with first. */
  base: string | null;
  branches: WorktreeBranch[];
  /** The titles of the chats that work in this folder now; the branch must not change under them. */
  busy_chats: string[];
}

/** Read the branches of a local chat's folder (desktop app only). */
export function getChatBranches(chatId: string, source: ApiSource) {
  return request<ChatBranches>(
    `/agent/conversations/${encodeURIComponent(chatId)}/branches`,
    {},
    source,
  );
}

/** Switch a local chat's folder to a branch, or make the branch first. */
export function switchChatBranch(chatId: string, branch: string, create: boolean, source: ApiSource) {
  return request<ChatBranches>(
    `/agent/conversations/${encodeURIComponent(chatId)}/branch`,
    { method: "POST", body: JSON.stringify({ branch, create }) },
    source,
  );
}

/** A pull request that a web chat opened. */
export interface ChatPullRequest {
  id: string;
  repository: string;
  number: number;
  url: string;
  branch: string;
  /** Whether failed checks and review comments start turns that push to `branch`. */
  follow_up: boolean;
  /** Why Skynet turned follow-up off, or null. */
  stopped: string | null;
}

/** What the follow-up turns of a pull request run with. */
export interface FollowUpOptions {
  model?: string;
  reasoning_effort?: string;
  locale: string;
  /** The permission mode of a local chat's turns; the web server ignores it. */
  trust_mode?: "supervised" | "auto_accept_edits" | "auto" | "full_access";
}

/** List the pull requests that the chat opened, the newest first. */
export function getChatPullRequests(chatId: string, signal?: AbortSignal) {
  return request<{ items: ChatPullRequest[] }>(
    `/agent/conversations/${encodeURIComponent(chatId)}/pull-requests`,
    { signal },
  );
}

/** Turn follow-up on, which approves later pushes to the pull request's branch, or off. */
export function setPullRequestFollowUp(id: string, followUp: boolean, options: FollowUpOptions) {
  return request<ChatPullRequest>(`/agent/pull-requests/${encodeURIComponent(id)}/follow-up`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ follow_up: followUp, ...options }),
  });
}

/** One recent commit of a repository branch, for the commit picker. */
export interface RepoCommit {
  sha: string;
  title: string;
  date: string | null;
}

/** List the recent commits of `branch` (the default branch when empty). */
export function listRepoCommits(repo: string, branch: string, host: RepoHost = "github") {
  const params = new URLSearchParams({ repo });
  if (branch) params.set("branch", branch);
  return request<{ commits: RepoCommit[] }>(`/connectors/${host}/commits?${params}`);
}

/** One file or folder of a GitHub repository tree. */
interface GithubTreeEntry {
  path: string;
  type: "file" | "dir";
}

/** Every file and folder of a repository; ``truncated`` when GitHub listed only part of it. */
export interface GithubTreeResponse {
  entries: GithubTreeEntry[];
  truncated: boolean;
}

/** One repository file's text, or the flag that explains why it has none. */
export interface GithubFileResponse {
  path: string;
  text: string | null;
  binary: boolean;
  too_large: boolean;
  missing: boolean;
}

/** A repository's whole tree at a branch or commit id (empty for the default branch). */
export function githubRepoTree(repo: string, ref: string, host: RepoHost = "github") {
  const params = new URLSearchParams({ repo, branch: ref });
  return request<GithubTreeResponse>(`/connectors/${host}/tree?${params}`);
}

/** One repository file at a branch or commit id (empty for the default branch), read when it is opened. */
export function githubRepoFile(repo: string, ref: string, path: string, host: RepoHost = "github") {
  const params = new URLSearchParams({ repo, ref, path });
  return request<GithubFileResponse>(`/connectors/${host}/file?${params}`);
}

/** A local folder's tree with the run's filter (desktop app only), in the host tree's shape. */
export function localFolderTree(folder: string) {
  const params = new URLSearchParams({ path: folder });
  return request<GithubTreeResponse>(`/connectors/local/tree?${params}`);
}

/** One file of a local folder (desktop app only), read when it is opened; `.env*` files are never served. */
export function localFolderFile(folder: string, path: string) {
  const params = new URLSearchParams({ path: folder, file: path });
  return request<GithubFileResponse>(`/connectors/local/file?${params}`);
}

/** One line of a file that holds the text. */
export interface FolderMatch {
  path: string;
  line: number;
  text: string;
}

/** Find text in the files that a local folder's tree lists (desktop app only). */
export function searchLocalFolder(folder: string, text: string, signal?: AbortSignal) {
  const params = new URLSearchParams({ path: folder, q: text });
  return request<{ matches: FolderMatch[]; truncated: boolean }>(
    `/connectors/local/search?${params}`,
    { signal },
  );
}

/** One branch that a new worktree can start from. */
export interface WorktreeBranch {
  name: string;
  remote: boolean;
  current: boolean;
  default: boolean;
  worktree_path: string | null;
}

/** What Git says about a local folder, for the worktree choice of a new chat. */
export interface WorktreeOptions {
  git: boolean;
  current_branch: string | null;
  default_base: string | null;
  branches: WorktreeBranch[];
}

/** The worktree settings for all local projects. An empty directory is the default folder. */
export interface WorktreeSettings {
  default_env_mode: "local" | "worktree";
  start_from_origin: boolean;
  worktrees_directory: string;
}

/** The worktree settings of one project; null follows the general setting. */
export interface ProjectWorktreeSettings {
  default_env_mode: "local" | "worktree" | null;
  setup_command: string | null;
}

/** The worktree of one chat. */
export interface ConversationWorktree {
  worktree_path: string;
  branch: string | null;
  /** No other chat uses this worktree. */
  only_chat: boolean;
  /** The worktree has changes that no commit holds. */
  dirty: boolean;
}

const inFolder = (path: string) => `?${new URLSearchParams({ path })}`;

/** A folder's branches and Git state (desktop app only). */
export function worktreeOptions(path: string) {
  return request<WorktreeOptions>(`/local/worktrees/options${inFolder(path)}`);
}

export function getWorktreeSettings() {
  return request<WorktreeSettings>("/local/worktrees/settings");
}

export function putWorktreeSettings(settings: WorktreeSettings) {
  return request<WorktreeSettings>("/local/worktrees/settings", {
    method: "PUT",
    body: JSON.stringify(settings),
  });
}

export function getProjectWorktreeSettings(path: string) {
  return request<ProjectWorktreeSettings>(`/local/worktrees/project${inFolder(path)}`);
}

export function putProjectWorktreeSettings(path: string, settings: ProjectWorktreeSettings) {
  return request<ProjectWorktreeSettings>(`/local/worktrees/project${inFolder(path)}`, {
    method: "PUT",
    body: JSON.stringify(settings),
  });
}

/** The worktree of a chat, or null when the chat works in the project folder. */
export function conversationWorktree(id: string) {
  return request<ConversationWorktree | null>(
    `/local/worktrees/conversations/${encodeURIComponent(id)}`,
  );
}

/** Remove a chat's worktree; it works after the chat is gone. `force` also drops unsaved changes. */
export function deleteConversationWorktree(id: string, force: boolean) {
  return request<unknown>(`/local/worktrees/conversations/${encodeURIComponent(id)}`, {
    method: "DELETE",
    body: JSON.stringify({ force }),
  });
}

/** What one storage cleanup removed, and the worktrees it had to keep. */
export interface StorageCleanupReport {
  worktrees: string[];
  kept: Array<{ path: string; reason: string }>;
}

/** The desktop app's own upkeep: the storage cleanup, and the turns that a restart cut. */
export type UpkeepSwitch = "storage-cleanup" | "chat-restart";

export function getUpkeepSwitch(name: UpkeepSwitch) {
  return request<{ enabled: boolean }>(`/local/upkeep/${name}`);
}

export function putUpkeepSwitch(name: UpkeepSwitch, enabled: boolean) {
  return request<{ enabled: boolean }>(`/local/upkeep/${name}`, {
    method: "PUT",
    body: JSON.stringify({ enabled }),
  });
}

export function runStorageCleanup() {
  return request<StorageCleanupReport>("/local/upkeep/storage-cleanup/run", { method: "POST" });
}

/** The bytes that each part of the app uses on this computer; null when a part does not say it. */
export interface StorageSizes {
  worktrees: number;
  engine_files: number;
  engine_database: number | null;
  /** The free space inside the engine's database file. */
  engine_database_free: number | null;
  app_files: number;
  app_database: number | null;
}

export function getStorageSizes() {
  return request<StorageSizes>("/local/upkeep/storage");
}

/** Save a pasted API key in a private file on this computer; the answer names the file. */
export function storePastedSecret(value: string) {
  return request<{ file: string }>("/local/pasted-secrets", {
    method: "POST",
    body: JSON.stringify({ value }),
  });
}

/** Give the values of a CLI chat's `request_secret` card to this Mac's backend. The route returns 204. */
export function answerChatSecret(callId: string, values: Record<string, string>) {
  return request<void>("/local/chat-secrets/answer", {
    method: "POST",
    body: JSON.stringify({ call_id: callId, values }),
  });
}

/** Decode the first rows of one browse entry. */
export function previewConnectorRef(provider: ConnectorProvider, ref: string) {
  const params = new URLSearchParams({ ref });
  return request<HubPreview>(`/connectors/${provider}/preview?${params}`);
}

/** Import one browse entry into the caller's library (gated by the file cap and storage quota). */
export function importConnectorRef(provider: ConnectorProvider, ref: string, name?: string) {
  return request<SaveDatasetResponse>(`/connectors/${provider}/import`, {
    method: "POST",
    body: JSON.stringify({ ref, name }),
  });
}

export interface DirectoryUserMatch {
  username: string;
  display_name?: string | null;
  email?: string | null;
  source: "db" | "directory";
}

export interface DirectoryUserSearchResponse {
  matches: DirectoryUserMatch[];
}

export function searchAdminUsers(query: string, limit = 10) {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  return request<DirectoryUserSearchResponse>(`/admin/users/search?${params.toString()}`);
}

export interface DashboardAnalyticsJob {
  optimization_id: string;
  name?: string | null;
  optimizer_name?: string | null;
  model_name?: string | null;
  status: string;
  baseline_test_metric?: number | null;
  optimized_test_metric?: number | null;
  metric_improvement?: number | null;
  elapsed_seconds?: number | null;
  dataset_rows?: number | null;
  optimization_type?: string | null;
  created_at?: string | null;
}

interface DashboardAnalyticsNameValue {
  name: string;
  value: number;
}

/**
 * Histogram bucket for `[lower, upper)`; `null` marks an open end so the first
 * and last buckets absorb every outlier.
 */
export interface DashboardAnalyticsRangeBucket {
  lower: number | null;
  upper: number | null;
  count: number;
  avg_improvement: number | null;
}

interface DashboardAnalyticsOptimizerStat {
  name: string;
  count: number;
  success_count: number;
  success_rate: number;
  avg_improvement: number | null;
  avg_runtime_minutes: number | null;
}

interface DashboardAnalyticsModelStat {
  name: string;
  count: number;
  success_count: number;
  success_rate: number;
  avg_improvement: number | null;
}

interface DashboardAnalyticsTimelineBucket {
  date: string;
  count: number;
  success_count: number;
  failed_count: number;
}

export type DashboardAnalyticsGranularity = "day" | "week" | "month";

export interface DashboardAnalytics {
  filtered_total: number;
  status_counts: Record<string, number>;
  optimizer_counts: Record<string, number>;
  job_type_counts: Record<string, number>;
  owner_usage: DashboardAnalyticsNameValue[];
  access_usage: DashboardAnalyticsNameValue[];
  module_counts: Record<string, number>;
  success_count: number;
  failed_count: number;
  running_count: number;
  terminal_count: number;
  success_rate: number;
  // Improvement aggregates are percentage points, mixed across metric kinds.
  avg_improvement: number | null;
  median_improvement: number | null;
  best_improvement: number | null;
  avg_runtime_seconds: number | null;
  total_dataset_rows: number;
  single_run_count: number;
  improvement_histogram: DashboardAnalyticsRangeBucket[];
  runtime_histogram: DashboardAnalyticsRangeBucket[];
  optimizer_stats: DashboardAnalyticsOptimizerStat[];
  model_stats: DashboardAnalyticsModelStat[];
  top_jobs_by_improvement: DashboardAnalyticsJob[];
  timeline: DashboardAnalyticsTimelineBucket[];
  timeline_granularity: DashboardAnalyticsGranularity;
  available_optimizers: string[];
  available_models: string[];
  truncated: boolean;
}

export function getDashboardAnalytics(params?: {
  username?: string;
  source?: ApiSource;
  optimizer?: string;
  model?: string;
  status?: string;
  date?: string;
  days?: number;
  include_shared?: boolean;
  owner?: string;
  access?: string;
  date_to?: string;
  job_type?: string;
  module?: string;
  improvement_min?: number | null;
  improvement_max?: number | null;
  runtime_min?: number | null;
  runtime_max?: number | null;
}) {
  const q = new URLSearchParams();
  // The web account scopes its rows by the linked token, not by the Mac's username.
  if (params?.username && params.source !== "hosted") q.set("username", params.username);
  if (params?.optimizer) q.set("optimizer", params.optimizer);
  if (params?.model) q.set("model", params.model);
  if (params?.status) q.set("status", params.status);
  if (params?.date) q.set("date", params.date);
  if (params?.date_to) q.set("date_to", params.date_to);
  if (params?.days) q.set("days", String(params.days));
  if (params?.include_shared) q.set("include_shared", "true");
  if (params?.owner) q.set("owner", params.owner);
  if (params?.access) q.set("access", params.access);
  if (params?.job_type) q.set("job_type", params.job_type);
  if (params?.module) q.set("module", params.module);
  for (const key of [
    "improvement_min",
    "improvement_max",
    "runtime_min",
    "runtime_max",
  ] as const) {
    const value = params?.[key];
    if (value != null) q.set(key, String(value));
  }
  const qs = q.toString();
  return cachedGet<DashboardAnalytics>(
    `/analytics/dashboard${qs ? `?${qs}` : ""}`,
    undefined,
    params?.source,
  );
}

export function getJob(
  optimizationId: string,
  cursor?: { sinceProgress: number; sinceLog: number },
  source?: ApiSource,
) {
  // A delta fetch asks only for stream rows past what the caller already
  // holds. The response is a tail slice (stateful w.r.t. the caller's buffer),
  // so it bypasses the value cache — replaying a cached tail against a
  // different local buffer would corrupt the splice. The full (no-cursor) path
  // stays cached so the detail gate's probe warms the view's first load.
  if (cursor) {
    const q = new URLSearchParams({
      since_progress: String(cursor.sinceProgress),
      since_log: String(cursor.sinceLog),
    });
    return request<OptimizationStatusResponse>(
      `/optimizations/${optimizationId}?${q.toString()}`,
      undefined,
      source,
    );
  }
  return cachedGet<OptimizationStatusResponse>(
    `/optimizations/${optimizationId}`,
    JOB_CACHE_MS,
    source,
  );
}

/** A run's charges and model activity, pre-aggregated per role, model, stage and candidate. */
export function getRunUsage(optimizationId: string) {
  return request<RunUsage>(`/optimizations/${encodeURIComponent(optimizationId)}/usage`);
}

/** Continuous optimization of one run: its plan (or null) and whether one can start. */
export function getContinuousState(optimizationId: string, source?: ApiSource) {
  return request<ContinuousState>(
    `/optimizations/${encodeURIComponent(optimizationId)}/continuous`,
    undefined,
    source,
  );
}

export function enableContinuous(
  optimizationId: string,
  body: ContinuousEnableRequest,
  source?: ApiSource,
) {
  return request<ContinuousPlan>(
    `/optimizations/${encodeURIComponent(optimizationId)}/continuous`,
    {
      method: "POST",
      body: JSON.stringify(body),
    },
    source,
  );
}

/** Pause or resume a plan. */
export function setContinuousPaused(planId: string, paused: boolean, source?: ApiSource) {
  return request<ContinuousPlan>(
    `/continuous/${encodeURIComponent(planId)}/${paused ? "pause" : "resume"}`,
    { method: "POST" },
    source,
  );
}

/** Check a plan once now; its state and its times stay as they are. */
export function runContinuousNow(planId: string, source?: ApiSource) {
  return request<ContinuousPlan>(
    `/continuous/${encodeURIComponent(planId)}/run`,
    { method: "POST" },
    source,
  );
}

/** Delete a plan and its check history; the runs it started stay. The route returns 204. */
export async function deleteContinuous(planId: string, source?: ApiSource): Promise<void> {
  const res = await fetchWithAuthRetry(
    apiUrl(`/continuous/${encodeURIComponent(planId)}`, source),
    {
      method: "DELETE",
    },
  );
  if (!res.ok) {
    const parsed = parseError(await res.text().catch(() => ""));
    throw new ApiError(
      parsed.message ?? formatMsg("auto.shared.lib.api.template.1", { p1: res.status }),
      { status: res.status, code: parsed.code, params: parsed.params },
    );
  }
}

/** Replace when a plan checks; a paused plan stays paused. */
export function updateContinuousSchedule(planId: string, rule: ScheduleRule, source?: ApiSource) {
  return request<ContinuousPlan>(
    `/continuous/${encodeURIComponent(planId)}/schedule`,
    { method: "PUT", body: JSON.stringify(rule) },
    source,
  );
}

/** Approve (the candidate becomes the incumbent) or reject a candidate in review. */
export function reviewContinuousCycle(
  planId: string,
  cycleId: string,
  approve: boolean,
  source?: ApiSource,
) {
  return request<ContinuousPlan>(
    `/continuous/${encodeURIComponent(planId)}/cycles/${encodeURIComponent(cycleId)}/${approve ? "approve" : "reject"}`,
    { method: "POST" },
    source,
  );
}

export function getOptimizationPayload(optimizationId: string, source?: ApiSource) {
  return request<OptimizationPayloadResponse>(
    `/optimizations/${optimizationId}/payload`,
    undefined,
    source,
  );
}

// A repository run's pinned commit never changes, so its tree and files are
// cached for the page's lifetime.
const REPOSITORY_CACHE_MS = Number.POSITIVE_INFINITY;

/** A repository run's file tree at its pinned commit. */
export function getRepositoryTree(optimizationId: string, source?: ApiSource) {
  return cachedGet<RepositoryTreeResponse>(
    `/optimizations/${encodeURIComponent(optimizationId)}/repository/tree`,
    REPOSITORY_CACHE_MS,
    source,
  );
}

/** One file of a repository run at its pinned commit. */
export function getRepositoryFile(optimizationId: string, path: string, source?: ApiSource) {
  const q = new URLSearchParams({ path });
  return cachedGet<RepositoryFileResponse>(
    `/optimizations/${encodeURIComponent(optimizationId)}/repository/file?${q.toString()}`,
    REPOSITORY_CACHE_MS,
    source,
  );
}

/**
 * Fetch one sandboxed agent run. ``sinceTranscript`` is a code-point offset
 * into the transcript: a live viewer asks only for what it has not seen.
 */
export function getAgentRun(
  optimizationId: string,
  runId: number,
  sinceTranscript = 0,
  source?: ApiSource,
) {
  const q = new URLSearchParams({ since_transcript: String(sinceTranscript) });
  return request<BlackboxAgentRunResponse>(
    `/optimizations/${optimizationId}/agent-runs/${runId}?${q.toString()}`,
    undefined,
    source,
  );
}

/** One flushed agent step of a run. Long text is cut on the server; `truncated` says so. */
export interface ReplayStep {
  step_id: string;
  seq: number;
  kind: string;
  tree_id: string | null;
  created_at: string;
  command: string | null;
  output: string | null;
  response: string | null;
  /** The tool the agent called through the relay, such as `evaluate`; null for a shell command. */
  call: string | null;
  exit_code: number | null;
  truncated: boolean;
}

/** One page of one agent's steps, oldest first, with the run's agents. */
export interface ReplayStepPage {
  agents: Array<{ agent_id: string; step_count: number }>;
  agent_id: string | null;
  steps: ReplayStep[];
  has_more: boolean;
  next_after_seq: number;
}

/** One page of a run's step log for one agent; no agent picks the first one. */
export function getReplaySteps(
  optimizationId: string,
  options: { agentId?: string | null; afterSeq?: number; since?: string; limit?: number } = {},
  source?: ApiSource,
) {
  const q = new URLSearchParams({ after_seq: String(options.afterSeq ?? -1) });
  if (options.agentId) q.set("agent_id", options.agentId);
  if (options.since) q.set("since", options.since);
  if (options.limit) q.set("limit", String(options.limit));
  return request<ReplayStepPage>(
    `/optimizations/${encodeURIComponent(optimizationId)}/steps?${q.toString()}`,
    undefined,
    source,
  );
}

/** One file that differs between two trees of a run. Text is null when the side has no file or no text. */
export interface ReplayFileChange {
  path: string;
  status: "added" | "removed" | "modified";
  before: string | null;
  after: string | null;
  binary: boolean;
}

/** The files that differ between two trees of a run. */
export interface ReplayTreeDiff {
  files: ReplayFileChange[];
  files_omitted: number;
  partial: boolean;
}

/** The file changes between two trees of a run's step log. */
export function getReplayTreeDiff(
  optimizationId: string,
  base: string,
  head: string,
  source?: ApiSource,
) {
  const q = new URLSearchParams({ base, head });
  return request<ReplayTreeDiff>(
    `/optimizations/${encodeURIComponent(optimizationId)}/steps/diff?${q.toString()}`,
    undefined,
    source,
  );
}

/**
 * Download a repository run's whole repository at its pinned commit with one
 * version's patch applied, as a zip. The version is named by its patch text,
 * which the server checks against the ones the run recorded.
 */
export async function downloadRepositoryArchive(
  optimizationId: string,
  patch: string,
  fileName: string,
  source?: ApiSource,
): Promise<void> {
  const res = await fetchWithAuthRetry(
    apiUrl(`/optimizations/${optimizationId}/repository/archive`, source),
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ patch }),
    },
  );
  if (!res.ok) {
    const parsed = parseError(await res.text().catch(() => ""));
    throw new ApiError(
      parsed.message ?? formatMsg("auto.shared.lib.api.template.1", { p1: res.status }),
      { status: res.status, code: parsed.code, params: parsed.params },
    );
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = fileName;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/** Whether a local folder run's best version is in its folder, and when it was first applied. */
export interface LocalApplyState {
  applied: boolean;
  applied_at: string | null;
  /** A failed Apply left part of the version in the folder, so the page offers Undo. */
  undo_needed?: boolean;
}

/**
 * Write a local folder run's best version into the folder on this computer.
 * Nothing is written when a file to change changed since the run started.
 */
export function applyLocalVersion(
  optimizationId: string,
  source?: ApiSource,
): Promise<LocalApplyState> {
  return request<LocalApplyState>(
    `/optimizations/${encodeURIComponent(optimizationId)}/repository/apply`,
    { method: "POST" },
    source,
  );
}

/** Put a local folder run's folder back as it was before Apply. */
export function undoLocalVersion(
  optimizationId: string,
  source?: ApiSource,
): Promise<LocalApplyState> {
  return request<LocalApplyState>(
    `/optimizations/${encodeURIComponent(optimizationId)}/repository/undo`,
    { method: "POST" },
    source,
  );
}

/**
 * Effective/resolved tier on a shared optimization. `owner` is the creator's
 * (and admins') resolved role; it is never a *grantable* member tier — see
 * {@link MemberRole}. Reassigned only via {@link transferOwnership}.
 */
export type ShareRole = "viewer" | "editor" | "owner";

/**
 * Grantable member tier. Single-owner model: ownership belongs to the creator
 * and moves only by transfer, so an invited member is always viewer or editor.
 */
export type MemberRole = Exclude<ShareRole, "owner">;

/** General-access policy on the active share link. */
export type GeneralAccess = "restricted" | "anyone";

/**
 * Tier an "anyone with the link" link grants a *signed-in* visitor. Tops out at
 * editor (ownership is never transferred by link, mirroring Google Drive).
 * Access is login-gated, so the link never grants a logged-out visitor.
 */
export type LinkRole = Exclude<ShareRole, "owner">;

/** One invited member of an optimization (username + grantable tier role). */
interface SharingMember {
  username: string;
  role: MemberRole;
}

/** Owner/editor-facing sharing config for one optimization. */
export interface SharingState {
  general_access: GeneralAccess;
  general_role: LinkRole;
  token: string | null;
  share_path: string | null;
  owner: string | null;
  members: SharingMember[];
  /**
   * Explore-corpus visibility — orthogonal to `general_access`. `true` hides the
   * job from the public /explore search; `general_access` governs link access.
   */
  is_private: boolean;
}

/** Envelope for ``GET /users/search`` — matching distinct usernames. */
export interface UserSearchResponse {
  usernames: string[];
}

/**
 * Composite, access-gated read behind a ``/share/<token>`` page.
 *
 * `role` is the caller's effective access (`viewer`/`editor`/`owner`); the read
 * is login-gated, so the floor is `viewer` (real owner shown). Cloning is
 * viewer+.
 */
export interface SharedOptimizationData {
  optimization_id: string;
  role: ShareRole;
  owner: string | null;
  status: OptimizationStatusResponse;
  payload: Record<string, unknown>;
}

/** Fetch the current sharing config (general access + members) for an optimization. */
export function getSharing(optimizationId: string, source?: ApiSource) {
  return request<SharingState>(`/optimizations/${optimizationId}/sharing`, undefined, source);
}

/**
 * Set the link policy: `general_access` (restricted vs anyone-with-link) and,
 * optionally, `general_role` — the tier an anyone-link grants signed-in
 * visitors (viewer/editor). Mints a link if needed.
 */
export function putSharing(
  optimizationId: string,
  body: { general_access: GeneralAccess; general_role?: LinkRole },
  source?: ApiSource,
) {
  return request<SharingState>(
    `/optimizations/${optimizationId}/sharing`,
    { method: "PUT", body: JSON.stringify(body) },
    source,
  );
}

/**
 * Flip an optimization's public-Explore visibility (owner-only). `isPrivate:
 * true` hides it from the public corpus; `false` lists it. Independent of the
 * share link's general access. Returns the refreshed sharing state.
 */
export function setOptimizationVisibility(
  optimizationId: string,
  isPrivate: boolean,
  source?: ApiSource,
) {
  return request<SharingState>(
    `/optimizations/${optimizationId}/visibility`,
    { method: "PUT", body: JSON.stringify({ is_private: isPrivate }) },
    source,
  );
}

/** Invite a user (add or replace a member grant). */
export function addShareMember(
  optimizationId: string,
  body: { username: string; role: MemberRole },
  source?: ApiSource,
) {
  return request<SharingState>(
    `/optimizations/${optimizationId}/sharing/members`,
    { method: "POST", body: JSON.stringify(body) },
    source,
  );
}

/** Change an existing member's tier role. */
export function updateShareMember(
  optimizationId: string,
  username: string,
  body: { role: MemberRole },
  source?: ApiSource,
) {
  return request<SharingState>(
    `/optimizations/${optimizationId}/sharing/members/${encodeURIComponent(username)}`,
    { method: "PATCH", body: JSON.stringify(body) },
    source,
  );
}

/** Remove a member's grant from the optimization. */
export function removeShareMember(optimizationId: string, username: string, source?: ApiSource) {
  return request<SharingState>(
    `/optimizations/${optimizationId}/sharing/members/${encodeURIComponent(username)}`,
    { method: "DELETE" },
    source,
  );
}

/**
 * Transfer ownership to an existing member (owner-only). Single-owner model:
 * the new owner must already be a member, the previous owner is demoted to an
 * editor, and the new owner's member grant is dropped. The model key stays
 * with the optimization, so this moves control, not billing. Returns the
 * refreshed sharing state (`owner` is now the new owner).
 */
export function transferOwnership(optimizationId: string, username: string, source?: ApiSource) {
  return request<SharingState>(
    `/optimizations/${optimizationId}/sharing/transfer`,
    { method: "POST", body: JSON.stringify({ username }) },
    source,
  );
}

/** Autocomplete distinct known usernames by prefix (any authed caller). */
export function searchUsers(q: string, source?: ApiSource) {
  return request<UserSearchResponse>(`/users/search?q=${encodeURIComponent(q)}`, undefined, source);
}

// ── Personal dataset library ────────────────────────────────────────────────

/** Per-column roles/kinds/order saved with a dataset so the wizard pre-fills. */
export interface DatasetColumnSchema {
  column_order?: string[];
  column_roles?: Record<string, "input" | "output" | "ignore">;
  column_kinds?: Record<string, "text" | "image">;
}

/** One library dataset's metadata. `role` distinguishes owned from shared-in. */
export interface DatasetSummary {
  id: string;
  name: string;
  source: string;
  row_count: number;
  column_count: number;
  byte_size: number;
  content_hash: string;
  owner_username: string;
  role: ShareRole;
  created_at: string;
  updated_at: string;
}

/** Aggregate library storage used by the caller against their quota. */
export interface DatasetUsageMeter {
  used_bytes: number;
  quota_bytes: number;
}

/** Envelope for ``GET /datasets/library`` — the caller's entries and usage. */
export interface DatasetListResponse {
  datasets: DatasetSummary[];
  usage: DatasetUsageMeter;
}

/** Envelope for ``GET /datasets/library/{id}/rows`` — columns, rows, saved schema. */
export interface DatasetRowsResponse {
  id: string;
  columns: string[];
  rows: Array<Record<string, unknown>>;
  row_count: number;
  column_schema: DatasetColumnSchema;
}

/** Envelope for a save/clone — the entry plus whether the bytes deduped. */
export interface SaveDatasetResponse {
  dataset: DatasetSummary;
  deduplicated: boolean;
}

/** One optimization that was submitted from a library dataset (reverse link). */
export interface DatasetOptimizationRef {
  optimization_id: string;
  name?: string | null;
  status?: string | null;
  optimization_type?: string | null;
  username?: string | null;
  created_at?: string | null;
}

/** Envelope for ``GET /datasets/library/{id}/optimizations`` — the reverse link. */
export interface DatasetOptimizationsResponse {
  optimizations: DatasetOptimizationRef[];
}

/** One invited member of a dataset (username + tier role). */
interface DatasetSharingMember {
  username: string;
  role: MemberRole;
}

/**
 * Owner-facing sharing config for one library dataset. Mirrors {@link SharingState}
 * minus the optimization-only Explore visibility (`is_private`).
 */
export interface DatasetSharingState {
  general_access: GeneralAccess;
  general_role: LinkRole;
  token: string | null;
  share_path: string | null;
  owner: string | null;
  members: DatasetSharingMember[];
}

/** List the caller's saved datasets plus those shared with them, with usage. */
export function listDatasets() {
  return cachedGet<DatasetListResponse>("/datasets/library", 0);
}

/** List the same datasets without the usage meter, which costs the server a full storage scan. */
export function listDatasetEntries() {
  return cachedGet<Pick<DatasetListResponse, "datasets">>("/datasets/library?include_usage=false", 0);
}

/** Fetch one saved dataset's rows and saved column schema (viewer+). */
export function getDatasetRows(datasetId: string) {
  return request<DatasetRowsResponse>(`/datasets/library/${encodeURIComponent(datasetId)}/rows`);
}

/** Save rows as a new library entry the caller owns. */
export function saveDataset(body: {
  name: string;
  source?: string;
  dataset: Array<Record<string, unknown>>;
  column_schema?: DatasetColumnSchema;
}) {
  return changesStorage(
    request<SaveDatasetResponse>("/datasets/library", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  );
}

/** Replace a saved dataset's rows in place, keeping its identity (editor+). */
export function editDatasetRows(
  datasetId: string,
  rows: Array<Record<string, unknown>>,
  columnSchema?: DatasetColumnSchema,
) {
  return changesStorage(
    request<DatasetSummary>(`/datasets/library/${encodeURIComponent(datasetId)}/rows`, {
      method: "PUT",
      body: JSON.stringify({ rows, column_schema: columnSchema }),
    }),
  );
}

/** Clone a dataset shared with the caller into their own library (viewer+). */
export function cloneDataset(datasetId: string) {
  return changesStorage(
    request<SaveDatasetResponse>(`/datasets/library/${encodeURIComponent(datasetId)}/clone`, {
      method: "POST",
    }),
  );
}

/**
 * The caller's account-wide storage usage against their budget. ``breakdown``
 * maps each storage category to its byte contribution; ``used_bytes`` is their
 * sum and the same total the save/run gate enforces.
 */
export interface StorageUsageResponse {
  used_bytes: number;
  quota_bytes: number;
  breakdown: Record<string, number>;
  /** How many deletable items each category holds, keyed like ``breakdown``. */
  counts?: Record<string, number>;
}

/** Fetch the caller's unified storage usage backing the meter and quota modal. */
/** Stored bytes: this server's own by default, or the web account's with `source` "hosted". */
export function getStorageUsage(source?: ApiSource) {
  return cachedGet<StorageUsageResponse>("/usage/storage", 0, source);
}

/**
 * One owned object ranked by its individual storage footprint. ``bytes`` is the
 * same per-row figure the meter attributes to it; ``id`` is the object's key so
 * the cleanup list can deep-link to it (optimizations and datasets) and delete
 * it (all types).
 */
export interface StorageItem {
  id: string;
  type: "optimization" | "dataset" | "chat" | "staged_upload";
  name: string;
  bytes: number;
}

/** Envelope for the cleanup item lists (biggest items and per-category drawers). */
export interface StorageItemsResponse {
  items: StorageItem[];
}

/**
 * List every deletable item in one storage category for that category's cleanup
 * drawer. ``category`` must be a deletable category (optimizations, datasets,
 * agent_chats, staged_uploads); byproduct categories 404.
 */
export function getStorageCategoryItems(category: string) {
  return request<StorageItemsResponse>(`/usage/storage/categories/${encodeURIComponent(category)}`);
}

/** Delete one of the caller's pending (staged) uploads to free its bytes. */
export function deleteStagedUpload(stagedId: string) {
  return request<{ deleted: boolean }>(`/usage/storage/staged/${encodeURIComponent(stagedId)}`, {
    method: "DELETE",
  });
}

/** Rename a saved dataset (owner only). */
export function renameDataset(datasetId: string, name: string) {
  return request<DatasetSummary>(`/datasets/library/${encodeURIComponent(datasetId)}`, {
    method: "PATCH",
    body: JSON.stringify({ name }),
  });
}

/** Delete a saved dataset and its bytes (owner only). */
export function deleteDataset(datasetId: string) {
  return changesStorage(
    request<{ deleted: boolean }>(`/datasets/library/${encodeURIComponent(datasetId)}`, {
      method: "DELETE",
    }),
  );
}

/** List the runs the caller can see that were submitted from a dataset. */
export function listDatasetOptimizations(datasetId: string) {
  return request<DatasetOptimizationsResponse>(`/datasets/library/${encodeURIComponent(datasetId)}/optimizations`);
}

/** Fetch the current sharing config (general access + members) for a dataset. */
export function getDatasetSharing(datasetId: string) {
  return request<DatasetSharingState>(`/datasets/library/${encodeURIComponent(datasetId)}/sharing`);
}

/** Set the dataset link policy (general access + optional anyone-link role). */
export function putDatasetSharing(
  datasetId: string,
  body: { general_access: GeneralAccess; general_role?: LinkRole },
) {
  return request<DatasetSharingState>(`/datasets/library/${encodeURIComponent(datasetId)}/sharing`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

/** Invite a user to a dataset (add or replace a member grant). */
export function addDatasetShareMember(
  datasetId: string,
  body: { username: string; role: MemberRole },
) {
  return request<DatasetSharingState>(`/datasets/library/${encodeURIComponent(datasetId)}/sharing/members`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

/** Change an existing dataset member's tier role. */
export function updateDatasetShareMember(
  datasetId: string,
  username: string,
  body: { role: MemberRole },
) {
  return request<DatasetSharingState>(
    `/datasets/library/${encodeURIComponent(datasetId)}/sharing/members/${encodeURIComponent(username)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  );
}

/** Remove a member's grant from a dataset. */
export function removeDatasetShareMember(datasetId: string, username: string) {
  return request<DatasetSharingState>(
    `/datasets/library/${encodeURIComponent(datasetId)}/sharing/members/${encodeURIComponent(username)}`,
    { method: "DELETE" },
  );
}

/** Transfer dataset ownership to an existing member (owner-only). */
export function transferDatasetOwnership(datasetId: string, username: string) {
  return request<DatasetSharingState>(`/datasets/library/${encodeURIComponent(datasetId)}/sharing/transfer`, {
    method: "POST",
    body: JSON.stringify({ username }),
  });
}

/** The owner's view of an agent chat's sharing, from ``/agent/conversations/{id}/sharing``. */
export type ChatSharingState = DatasetSharingState;

function chatSharingPath(conversationId: string, suffix = ""): string {
  return `/agent/conversations/${encodeURIComponent(conversationId)}/sharing${suffix}`;
}

export function getChatSharing(conversationId: string, source?: ApiSource) {
  return request<ChatSharingState>(chatSharingPath(conversationId), undefined, source);
}

export function putChatSharing(
  conversationId: string,
  body: { general_access: GeneralAccess; general_role?: LinkRole },
  source?: ApiSource,
) {
  return request<ChatSharingState>(
    chatSharingPath(conversationId),
    { method: "PUT", body: JSON.stringify(body) },
    source,
  );
}

export function addChatShareMember(
  conversationId: string,
  body: { username: string; role: MemberRole },
  source?: ApiSource,
) {
  return request<ChatSharingState>(
    chatSharingPath(conversationId, "/members"),
    { method: "POST", body: JSON.stringify(body) },
    source,
  );
}

export function updateChatShareMember(
  conversationId: string,
  username: string,
  body: { role: MemberRole },
  source?: ApiSource,
) {
  return request<ChatSharingState>(
    chatSharingPath(conversationId, `/members/${encodeURIComponent(username)}`),
    { method: "PATCH", body: JSON.stringify(body) },
    source,
  );
}

export function removeChatShareMember(
  conversationId: string,
  username: string,
  source?: ApiSource,
) {
  return request<ChatSharingState>(
    chatSharingPath(conversationId, `/members/${encodeURIComponent(username)}`),
    { method: "DELETE" },
    source,
  );
}

export function transferChatOwnership(
  conversationId: string,
  username: string,
  source?: ApiSource,
) {
  return request<ChatSharingState>(
    chatSharingPath(conversationId, "/transfer"),
    { method: "POST", body: JSON.stringify({ username }) },
    source,
  );
}

/** Result of redeeming a dataset share link — the target id and granted tier. */
export interface ClaimDatasetResult {
  dataset_id: string;
  role: ShareRole;
}

/** Redeem an ``anyone`` dataset link, durably granting its tier to the caller. */
export function claimSharedDataset(token: string) {
  return request<ClaimDatasetResult>(`/datasets/share/${encodeURIComponent(token)}/claim`, {
    method: "POST",
  });
}

/**
 * Scrubbed read-only composite for a PUBLIC (Explore-corpus) optimization, by id.
 * Returns the same shape as a shared read, so the detail view can render it
 * in read-only mode. 404s when the optimization is unknown or private — backs the
 * Explore "public" tab so a listed run is also openable.
 */
export function getPublicOptimization(optimizationId: string) {
  return request<SharedOptimizationData>(
    `/optimizations/${encodeURIComponent(optimizationId)}/public`,
  );
}

/** Resolved target of a redeemed share link: the optimization and the caller's role. */
export interface ClaimShareResult {
  optimization_id: string;
  role: ShareRole;
}

/**
 * Redeem a share link (Google-Drive semantics): an anyone-with-link URL durably
 * grants the signed-in caller the link's tier, so the run then lives in their
 * account and the normal `/optimizations/{id}` routes resolve them to that role.
 * Returns where to send them. Requires the bearer (the app is login-gated).
 */
export function claimSharedOptimization(token: string) {
  return request<ClaimShareResult>(`/share/${encodeURIComponent(token)}/claim`, { method: "POST" });
}

export async function cancelJob(optimizationId: string, source?: ApiSource) {
  const res = await request<{ optimization_id: string; status: string }>(
    `/optimizations/${optimizationId}/cancel`,
    { method: "POST" },
    source,
  );
  invalidateCache("/optimizations");
  return res;
}

export async function bulkCancelJobs(optimizationIds: string[]) {
  const res = await request<{
    cancelled: string[];
    skipped: Array<{ optimization_id: string; reason: string }>;
  }>("/optimizations/bulk-cancel", {
    method: "POST",
    body: JSON.stringify({ optimization_ids: optimizationIds }),
  });
  invalidateCache("/optimizations");
  return res;
}

// Pause suspends a running run at its checkpoint (status → "paused"), keeping it
// resumable. Like cancel it acts on the SAME run in place, so callers refresh the
// current view rather than navigating.
export async function pauseJob(optimizationId: string, source?: ApiSource) {
  const res = await request<{ optimization_id: string; status: string }>(
    `/optimizations/${optimizationId}/pause`,
    { method: "POST" },
    source,
  );
  invalidateCache("/optimizations");
  return res;
}

// Restart re-runs the SAME run from scratch in place: status flips to pending,
// the prior attempt's logs/progress/results are cleared, and the id is unchanged.
// Like resumeJob, callers refresh the current view rather than navigating to a
// new run.
export async function restartJob(optimizationId: string) {
  const res = await request<{ optimization_id: string; status: string }>(
    `/optimizations/${optimizationId}/restart`,
    { method: "POST" },
  );
  invalidateCache("/optimizations");
  return res;
}
// Resume continues the SAME run from its checkpoint (no new id), so callers
// refresh the current view rather than navigating.
export async function resumeJob(optimizationId: string, source?: ApiSource) {
  const res = await request<{ optimization_id: string; status: string }>(
    `/optimizations/${optimizationId}/resume`,
    { method: "POST" },
    source,
  );
  invalidateCache("/optimizations");
  return res;
}

export async function deleteJob(optimizationId: string) {
  const res = await request<{ optimization_id: string; deleted: boolean }>(
    `/optimizations/${optimizationId}`,
    { method: "DELETE" },
  );
  invalidateCache("/optimizations");
  return res;
}

export async function bulkDeleteJobs(optimizationIds: string[]) {
  const res = await request<{
    deleted: string[];
    skipped: Array<{ optimization_id: string; reason: string }>;
  }>("/optimizations/bulk-delete", {
    method: "POST",
    body: JSON.stringify({ optimization_ids: optimizationIds }),
  });
  invalidateCache("/optimizations");
  return res;
}

/** Outcome of an id-keyed bulk delete: the ids removed and the ones skipped (with a reason). */
export interface BulkDeleteResult {
  deleted: string[];
  skipped: Array<{ id: string; reason: string }>;
}

/** Bulk-delete saved library datasets (owner only). */
export async function bulkDeleteDatasets(ids: string[]): Promise<BulkDeleteResult> {
  const res = await request<BulkDeleteResult>("/datasets/library/bulk-delete", {
    method: "POST",
    body: JSON.stringify({ ids }),
  });
  invalidateCache("/datasets/library", "/usage/storage");
  window.dispatchEvent(new Event(STORAGE_CHANGED_EVENT));
  return res;
}

/** Transcript of one dictated clip plus which STT provider produced it. */
export interface TranscriptionResult {
  text: string;
  provider: string;
}

/** Transcribe one recorded clip; ``language`` is a soft BCP-47 locale hint;
 *  ``signal`` aborts the request. */
export async function transcribeAudio(
  audio: Blob,
  filename: string,
  language?: string,
  options?: { signal?: AbortSignal },
): Promise<TranscriptionResult> {
  const form = new FormData();
  form.append("audio", audio, filename);
  if (language) form.append("language", language);
  return request<TranscriptionResult>("/transcribe", {
    method: "POST",
    body: form,
    signal: options?.signal,
  });
}

/** Where one live dictation streams its audio, and the single-use key for it. */
export interface LiveTranscriptionSession {
  url: string;
  model: string;
  api_key: string;
  max_seconds: number;
  /** The WebSocket protocol that carries the key; the hosted provider's own when absent. */
  protocol?: string;
}

/** What offline dictation can do on this computer, and the state of one language's model. */
export interface LocalDictation {
  available: boolean;
  languages: string[];
  model: "ready" | "missing" | "downloading" | "failed" | "unsupported";
  done?: number;
  total?: number;
}

/** Read the state of offline dictation. Local mode only, as are the two calls below. */
export async function getLocalDictation(language = ""): Promise<LocalDictation> {
  return request<LocalDictation>(`/local/dictation?language=${encodeURIComponent(language)}`);
}

/** Start the download of a language's offline model. */
export async function downloadLocalDictationModel(language: string): Promise<void> {
  await request("/local/dictation/model", { method: "POST", body: JSON.stringify({ language }) });
}

/** Ask this computer's own backend for one dictation stream. */
export async function startLocalDictation(
  language: string,
  signal?: AbortSignal,
): Promise<LiveTranscriptionSession> {
  return request<LiveTranscriptionSession>("/local/dictation/start", {
    method: "POST",
    body: JSON.stringify({ language }),
    signal,
  });
}

/** Ask for one live dictation stream; it fails where live dictation is not set up. */
export async function startLiveTranscription(
  signal?: AbortSignal,
): Promise<LiveTranscriptionSession> {
  return request<LiveTranscriptionSession>("/transcribe/live", { method: "POST", signal });
}

/** Bulk-delete the caller's pending (staged) uploads. */
async function bulkDeleteStagedUploads(ids: string[]): Promise<BulkDeleteResult> {
  const res = await request<BulkDeleteResult>("/usage/storage/staged/bulk-delete", {
    method: "POST",
    body: JSON.stringify({ ids }),
  });
  invalidateCache("/usage/storage");
  return res;
}

/** Bulk-delete the caller's saved agent conversations. */
async function bulkDeleteConversations(ids: string[]): Promise<BulkDeleteResult> {
  const res = await request<BulkDeleteResult>("/agent/conversations/bulk-delete", {
    method: "POST",
    body: JSON.stringify({ ids }),
  });
  invalidateCache("/agent/conversations", "/usage/storage");
  return res;
}

/**
 * Route a batch of storage items of one ``type`` to its bulk-delete endpoint,
 * normalizing the optimizations response onto the shared ``{id, reason}`` shape so
 * the cleanup drawer can treat every category uniformly.
 */
export async function bulkDeleteStorageItems(
  type: StorageItem["type"],
  ids: string[],
): Promise<BulkDeleteResult> {
  if (type === "optimization") {
    const res = await bulkDeleteJobs(ids);
    invalidateCache("/usage/storage");
    return {
      deleted: res.deleted,
      skipped: res.skipped.map((s) => ({ id: s.optimization_id, reason: s.reason })),
    };
  }
  if (type === "dataset") return bulkDeleteDatasets(ids);
  if (type === "staged_upload") return bulkDeleteStagedUploads(ids);
  return bulkDeleteConversations(ids);
}

export async function renameOptimization(optimizationId: string, name: string) {
  const res = await request<{ optimization_id: string; name: string }>(
    `/optimizations/${optimizationId}/name`,
    {
      method: "PATCH",
      body: JSON.stringify({ name }),
    },
  );
  invalidateCache("/optimizations");
  return res;
}

export async function togglePinOptimization(optimizationId: string) {
  const res = await request<{ optimization_id: string; pinned: boolean }>(
    `/optimizations/${optimizationId}/pin`,
    { method: "PATCH" },
  );
  invalidateCache("/optimizations");
  return res;
}

export async function bulkPinOptimizations(optimizationIds: string[], value: boolean) {
  const res = await request<{
    updated: string[];
    skipped: Array<{ optimization_id: string; reason: string }>;
  }>("/optimizations/bulk-pin", {
    method: "POST",
    body: JSON.stringify({ optimization_ids: optimizationIds, value }),
  });
  invalidateCache("/optimizations");
  return res;
}

export function stageDatasetForAgent(payload: {
  dataset: Array<Record<string, unknown>>;
  dataset_filename: string;
}) {
  return request<{ staged_dataset_id: string; row_count: number }>("/datasets/stage-for-agent", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface StagedDatasetResponse {
  staged_dataset_id: string;
  columns: string[];
  rows: Array<Record<string, unknown>>;
  row_count: number;
}

/**
 * Fetch the rows a chat-side upload staged, by id, so the /submit wizard can
 * mirror the exact dataset the agent is working with. The shared wizard state
 * only carries the opaque `staged_dataset_id`; this materialises its rows.
 */
export function getStagedDataset(stagedDatasetId: string) {
  return request<StagedDatasetResponse>(`/datasets/staged/${encodeURIComponent(stagedDatasetId)}`);
}

/** A chat's setup draft as the server keeps it. */
export interface ServerSetupDraft {
  left_at: number;
  values: Record<string, string>;
  chat: Record<string, unknown> | null;
  staged_dataset_id: string | null;
}

/** A chat's draft slot: a save or delete changes it only from its current revision. */
export interface ServerSetupDraftSlot {
  revision: number;
  /** False when the call named a revision that was no longer current. */
  changed: boolean;
  draft: ServerSetupDraft | null;
  /** The page and count of the save that made this revision, when the server still lists it. */
  writer?: string | null;
  seq?: number | null;
}

/** The edit lease on a chat's setup draft after a lock call. */
export interface SetupDraftLock {
  /** The calling page holds the lease now. */
  held: boolean;
  holder: string | null;
  /** An agent turn holds the lease. */
  agent: boolean;
  expires_at: string | null;
}

/** The page and count of a save; the page id is also its edit lease id. */
export interface SetupDraftSaveMark {
  writer: string;
  seq: number;
}

/** The setup draft calls of one chat (SKY-1148). */
export const setupDraftApi = {
  get: (conversationId: string, signal?: AbortSignal) =>
    request<ServerSetupDraftSlot>(
      `/wizard/setup-draft?${new URLSearchParams({ conversation_id: conversationId })}`,
      { signal },
    ),
  put: (
    conversationId: string,
    draft: ServerSetupDraft,
    baseRevision: number,
    mark: SetupDraftSaveMark,
    keepalive = false,
    signal?: AbortSignal,
  ) => {
    const params = new URLSearchParams({
      conversation_id: conversationId,
      base_revision: String(baseRevision),
      writer: mark.writer,
      seq: String(mark.seq),
    });
    // keepalive lets the save of a closing page land.
    return request<ServerSetupDraftSlot>(`/wizard/setup-draft?${params}`, {
      method: "PUT",
      body: JSON.stringify(draft),
      keepalive,
      signal,
    });
  },
  delete: (conversationId: string, revision: number, writer: string, signal?: AbortSignal) => {
    const params = new URLSearchParams({
      conversation_id: conversationId,
      revision: String(revision),
      writer,
    });
    return request<ServerSetupDraftSlot>(`/wizard/setup-draft?${params}`, {
      method: "DELETE",
      signal,
    });
  },
  lock: (conversationId: string, writer: string, takeOver = false, signal?: AbortSignal) =>
    request<SetupDraftLock>("/wizard/setup-draft/lock", {
      method: "POST",
      body: JSON.stringify({ conversation_id: conversationId, writer, take_over: takeOver }),
      signal,
    }),
};

/**
 * Finish an OAuth sign-in at ``path`` (from ``oauthFinishPath``) with the state
 * and code that the callback passed in the URL fragment. The backend links the
 * account only for the user who started the sign-in. A connector finish
 * answers with the full connector list.
 */
export function finishOAuth(path: string, { state, code }: { state: string; code: string }) {
  return request<{ connectors?: ConnectorStatus[] } | undefined>(path, {
    method: "POST",
    body: JSON.stringify({ state, code }),
  });
}

/** How a run may call one tool of an MCP server. */
export type McpToolApproval = "auto" | "prompt" | "approve";

/** The app that starts an MCP sign-in; the callback returns to it. */
export type McpClientApp = "web" | "mac" | "mac-staging";

/** One remote MCP server connection, without tokens (``GET /mcp/connections``). */
export interface McpConnection {
  id: string;
  name: string;
  title: string;
  server_url: string;
  /** ``pending``, ``connected``, ``needs_auth`` or ``failed``. */
  status: string;
  enabled: boolean;
  /** An i18n error key, or null. */
  last_error: string | null;
  tool_approvals: Record<string, McpToolApproval>;
  /** True when the connection uses an access key that the user gave, so it has no sign-in. */
  uses_key?: boolean;
  /** True when the connection holds an OAuth sign-in that the user can end. */
  signed_in?: boolean;
  /** Set by the Mac app: an old remote row in the Mac's own database, to connect again on the hosted account. */
  legacy?: boolean;
}

/**
 * The backend that owns a connection. On the Mac a remote server lives on the
 * linked hosted account; dataset links and old remote rows stay on the Mac.
 * The web app always resolves to its own API.
 */
export function mcpConnectionSource(connection: McpConnection): ApiSource {
  return connection.server_url && !connection.legacy ? "hosted" : "local";
}

/** One preset of the connectors directory. */
export interface McpDirectoryEntry {
  name: string;
  title: string;
  url: string;
  connected: boolean;
  /** The directory group; an older backend sends none. */
  category?: string;
}

/** One tool that an MCP server lists, with its approval mode. */
export interface McpTool {
  name: string;
  description?: string | null;
  approval: McpToolApproval;
}

/** The connection and the sign-in URL, or null when the server needs no sign-in. */
export interface McpConnectionStart {
  connection: McpConnection;
  authorize_url: string | null;
}

/** List the caller's MCP server connections. */
export function listMcpConnections(source?: ApiSource) {
  return request<{ connections: McpConnection[] }>("/mcp/connections", undefined, source);
}

/** List the MCP server presets, each marked connected or not. */
export function getMcpDirectory(source?: ApiSource) {
  return request<{ presets: McpDirectoryEntry[] }>("/mcp/connections/directory", undefined, source);
}

/**
 * Add a connection from a preset, or from a name and an HTTPS URL, and start its sign-in.
 * An access key in ``credentials`` connects at once, with no sign-in.
 * ``tool_approvals`` gives a new connection its first tool modes; ``*`` is the mode of every other tool.
 * ``must_be_new`` refuses a name that a connection has already, and changes nothing.
 */
export function addMcpConnection(
  body: (
    | { preset: string; client: McpClientApp }
    | { name: string; url: string; client: McpClientApp; credentials?: { token: string } }
  ) & { tool_approvals?: Record<string, McpToolApproval>; must_be_new?: boolean },
  source?: ApiSource,
) {
  return request<McpConnectionStart>(
    "/mcp/connections",
    { method: "POST", body: JSON.stringify(body) },
    source,
  );
}

/** Start a new sign-in for one connection. */
export function reconnectMcpConnection(id: string, client: McpClientApp, source?: ApiSource) {
  return request<McpConnectionStart>(
    `/mcp/connections/${encodeURIComponent(id)}/reconnect`,
    { method: "POST", body: JSON.stringify({ client }) },
    source,
  );
}

/**
 * Finish a sign-in with the one-time handle from the callback. The handle goes
 * only in the body, never in the URL, so no server log keeps it.
 */
export function finishMcpConnection(id: string, handle: string, source?: ApiSource) {
  return request<McpConnection>(
    `/mcp/connections/${encodeURIComponent(id)}/finish`,
    { method: "POST", body: JSON.stringify({ handle }) },
    source,
  );
}

/** Turn a connection on or off, or set the approval mode of some tools. */
export function updateMcpConnection(
  id: string,
  patch: { enabled?: boolean; tool_approvals?: Record<string, McpToolApproval> },
  source?: ApiSource,
) {
  return request<McpConnection>(
    `/mcp/connections/${encodeURIComponent(id)}`,
    { method: "PATCH", body: JSON.stringify(patch) },
    source,
  );
}

/** Ask the server for its tools, each with its approval mode. */
export function listMcpTools(id: string, source?: ApiSource) {
  return request<{ tools: McpTool[] }>(
    `/mcp/connections/${encodeURIComponent(id)}/tools`,
    undefined,
    source,
  );
}

/** Revoke the tokens when the server allows it, and delete the connection. */
/** End the OAuth sign-in of a connection; the connection and its settings stay. */
export function signOutMcpConnection(id: string, source?: ApiSource) {
  return request<McpConnection>(
    `/mcp/connections/${encodeURIComponent(id)}/logout`,
    { method: "POST" },
    source,
  );
}

export function deleteMcpConnection(id: string, source?: ApiSource) {
  return request<void>(`/mcp/connections/${encodeURIComponent(id)}`, { method: "DELETE" }, source);
}

/** What a plugin's server runs and which values go where; a part that it does not have is left out. */
export type LocalMcpApproval = Partial<
  Record<"command" | "headers_helper" | "cwd" | "url" | "environment" | "values", string[]>
>;

/** One MCP server that the Mac app runs itself (``GET /local/mcp/servers``); never a secret. */
export interface LocalMcpServer {
  name: string;
  type: "stdio" | "http";
  command: string | null;
  args: string[];
  /** Environment variable names only; the values stay in the Mac's environment. */
  env: string[];
  url: string | null;
  enabled: boolean;
  /** The CLI on this Mac that the server came from, or null for one the user added. */
  source?: string | null;
  /** The server's name in that CLI's config, when it differs from ``name``. */
  cli_name?: string | null;
  /** The plugin that brings the server, and the server's name in it; null for the user's own. */
  plugin?: string | null;
  plugin_server?: string | null;
  /** Names what a plugin's server runs now; "turn on" sends it, so it is for the command that the user saw. */
  plugin_revision?: string | null;
  /** The user did not approve yet what the plugin's server runs, so it is off until the user turns it on. */
  waits_for_user?: boolean;
  /** What the user approves with "turn on"; only for a server that waits. */
  approval?: LocalMcpApproval | null;
  /** The variables or headers whose values the Keychain holds. */
  secret_names?: string[];
  bearer_token_env_var?: string | null;
  headers?: Record<string, string>;
  headers_helper?: string | null;
  scopes?: string[] | null;
  oauth_resource?: string | null;
  oauth?: { client_id: string | null } | null;
  /** The only tools that a run can use, or null for all. */
  enabled_tools?: string[] | null;
  disabled_tools?: string[];
  tool_approvals: Record<string, McpToolApproval>;
  /** ``connected``, ``needs_auth``, ``failed``, ``disabled``, or null before the first probe. */
  status: string | null;
  /** An i18n error key, or null. */
  error: string | null;
  tools: string[] | null;
  /** Set while a browser sign-in runs; the backend opens it in the system browser. */
  authorization_url: string | null;
}

/** The fields of a new local server: a stdio command, or a URL. */
export type LocalMcpServerInput =
  | { name: string; type: "stdio"; command: string; args: string[]; env: string[] }
  | { name: string; type: "http"; url: string };

const localMcpPath = (name: string) => `/local/mcp/servers/${encodeURIComponent(name)}`;

/** List the Mac's local MCP servers; the backend probes each one with no known state. */
export function listLocalMcpServers() {
  return request<{ servers: LocalMcpServer[] }>("/local/mcp/servers");
}

/** The logo of an MCP server as a data URL, or null: by name on this Mac, by host for an account server. */
export function getMcpServerIcon(server: { name: string } | { host: string }) {
  return request<{ icon: string | null }>(
    "name" in server
      ? `${localMcpPath(server.name)}/icon`
      : `/local/mcp/icon?host=${encodeURIComponent(server.host)}`,
  );
}

/** One vendor setting of a CLI on this Mac. A secret's value is never sent: `stored` tells if there is one. */
export type CliSettingsField = {
  key: string;
  kind: "toggle" | "number" | "text" | "path" | "folder" | "paths" | "flags" | "choice" | "secret";
  group: "settings" | "sign_in";
  value: boolean | number | string | string[] | null;
  stored: boolean;
  options: string[] | null;
  min: number | null;
  max: number | null;
  available: boolean;
  default: boolean | number | string | string[] | null;
};

export type CliSettings = {
  provider_id: string;
  /** The user's path to the program; null lets Skynet find it. */
  program: string | null;
  found_program: string | null;
  env: Array<{ name: string; value: string }>;
  fields: CliSettingsField[];
};

/** `env` replaces the whole set; a null in `values` clears that field. */
export type CliSettingsChange = {
  program?: string | null;
  env?: Record<string, string>;
  values?: Record<string, CliSettingsField["value"]>;
};

const cliSettingsPath = (id: string) => `/local/host-cli/providers/${encodeURIComponent(id)}/settings`;

/** Read the settings of one CLI on this Mac. */
export function getCliSettings(id: string) {
  return request<CliSettings>(cliSettingsPath(id));
}

/** Change the settings of one CLI. A refused value rejects with `ApiError.code`, such as `env_credential`. */
export function updateCliSettings(id: string, change: CliSettingsChange) {
  return request<CliSettings>(cliSettingsPath(id), {
    method: "PUT",
    body: JSON.stringify(change),
  });
}

/** Add one local MCP server. */
export function addLocalMcpServer(body: LocalMcpServerInput) {
  return request<LocalMcpServer>("/local/mcp/servers", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

/** Replace some fields of one local server; ``tool_approvals`` replaces the whole map. */
export function updateLocalMcpServer(
  name: string,
  patch: {
    enabled?: boolean;
    plugin_revision?: string | null;
    tool_approvals?: Record<string, McpToolApproval>;
  },
) {
  return request<LocalMcpServer>(localMcpPath(name), {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

/** Remove one local server and its stored secrets. */
export function deleteLocalMcpServer(name: string) {
  return request<void>(localMcpPath(name), { method: "DELETE" });
}

/** Reconnect one local server; the backend opens the browser sign-in when it needs one. */
export function connectLocalMcpServer(name: string) {
  return request<LocalMcpServer>(`${localMcpPath(name)}/connect`, { method: "POST" });
}

/** Sign out of one local server: the backend deletes its stored tokens. */
export function logoutLocalMcpServer(name: string) {
  return request<LocalMcpServer>(`${localMcpPath(name)}/logout`, { method: "POST" });
}

export function getQueueStatus() {
  return cachedGet<QueueStatusResponse>("/queue", QUEUE_CACHE_MS);
}

export interface SidebarJobItem {
  optimization_id: string;
  status: string;
  name?: string | null;
  module_name?: string | null;
  optimizer_name?: string | null;
  model_name?: string | null;
  username?: string | null;
  created_at?: string | null;
  pinned?: boolean;
  optimization_type?: string | null;
  /** True when this run stopped mid-optimization and can be resumed in place; drives Resume vs Restart. */
  resumable?: boolean;
  /** True when this running job has a checkpoint and can pause without losing progress. */
  pausable?: boolean;
  /** Caller's share role on a "shared with me" item; absent on own optimizations. */
  role?: ShareRole | null;
  /** True when the run belongs to a continuous plan (an automation). */
  automated?: boolean;
  /** Set by the Mac app's merged lists: which backend owns the run. */
  source?: ApiSource;
  /** Where the run's repository lives; "local" is a folder on this computer. */
  repo_provider?: "github" | "gitlab" | "local" | null;
  /** `owner/name` on a hosted provider; null for a local folder. */
  repository?: string | null;
  /** The folder path for provider "local"; null otherwise. */
  repo_path?: string | null;
}

export function listJobsSidebar(params?: {
  username?: string;
  limit?: number;
  offset?: number;
  source?: ApiSource;
}) {
  const q = new URLSearchParams();
  if (params?.username && params.source !== "hosted") q.set("username", params.username);
  if (params?.limit) q.set("limit", String(params.limit));
  if (params?.offset) q.set("offset", String(params.offset));
  const qs = q.toString();
  return cachedGet<{ items: SidebarJobItem[]; total: number }>(
    `/optimizations/sidebar${qs ? `?${qs}` : ""}`,
    SIDEBAR_CACHE_MS,
    params?.source,
  );
}

/** List optimizations another user shared with the caller (Drive-style). */
export function listJobsSharedWithMe(params?: {
  limit?: number;
  offset?: number;
  source?: ApiSource;
}) {
  const q = new URLSearchParams();
  if (params?.limit) q.set("limit", String(params.limit));
  if (params?.offset) q.set("offset", String(params.offset));
  const qs = q.toString();
  return cachedGet<{ items: SidebarJobItem[]; total: number }>(
    `/optimizations/shared-with-me${qs ? `?${qs}` : ""}`,
    SIDEBAR_CACHE_MS,
    params?.source,
  );
}

/** A kind of item another user can share with the caller. */
export type SharedItemKind = "optimizations" | "datasets";

function invalidateSharedLists() {
  invalidateCache("/optimizations", "/datasets/library");
}

/** Hide a shared item from the caller's own lists. Access does not change. */
export async function hideSharedItem(kind: SharedItemKind, id: string) {
  await request<void>(`/shared-with-me/${kind}/${encodeURIComponent(id)}/hide`, { method: "POST" });
  invalidateSharedLists();
}

/** Show a hidden shared item again. A no-op when nothing is hidden. */
export async function unhideSharedItem(kind: SharedItemKind, id: string, source?: ApiSource) {
  await request<void>(
    `/shared-with-me/${kind}/${encodeURIComponent(id)}/hide`,
    { method: "DELETE" },
    source,
  );
  invalidateSharedLists();
}

/** Lower the caller's own role on a shared item. The server refuses a raise. */
export async function lowerSharedRole(kind: SharedItemKind, id: string, role: MemberRole) {
  await request<void>(`/shared-with-me/${kind}/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify({ role }),
  });
  invalidateSharedLists();
}

/** Remove the caller's own access to a shared item. */
export async function removeSharedAccess(kind: SharedItemKind, id: string) {
  await request<void>(`/shared-with-me/${kind}/${encodeURIComponent(id)}`, { method: "DELETE" });
  invalidateSharedLists();
}

/** Deliver a message into the running turn opened with `steerKey`; resolves
 *  the message's id, which a later `steer_applied` event or withdraw names. */
export async function postAgentSteer(
  steerKey: string,
  message: Message,
  source?: ApiSource,
): Promise<string> {
  const written = asWritten(message);
  const res = await request<{ id: string }>(
    "/optimizations/agent-steer",
    {
      method: "POST",
      signal: AbortSignal.timeout(30_000),
      body: JSON.stringify({
        steer_key: steerKey,
        text: written.text,
        model_parts: partsToWire(written),
      }),
    },
    source,
  );
  return String(res.id);
}

/** Ask for the message the user would likely send next, for the composer's
 *  Tab-to-accept hint. Resolves "" when there is none; the server returns ""
 *  instead of an error when the balance or the model blocks it. */
export async function fetchNextPromptSuggestion(
  body: {
    turns: Array<{ role: "user" | "assistant"; content: string }>;
    actions: string[];
    locale: string;
    model?: string | null;
    /** The stored chat, so a CLI writes the suggestion on the account of that chat. */
    conversation_id?: string | null;
  },
  signal?: AbortSignal,
): Promise<string> {
  const res = await request<{ suggestion?: string }>("/optimizations/agent-suggest", {
    method: "POST",
    body: JSON.stringify(body),
    signal,
  });
  return typeof res.suggestion === "string" ? res.suggestion : "";
}

/** Take back explicit ids and report which messages the agent already read. */
export async function withdrawAgentSteers(
  steerKey: string,
  ids: string[],
  source?: ApiSource,
): Promise<{ ids: string[]; delivered?: string[] }> {
  const res = await request<{ ids: string[]; delivered?: string[] }>(
    "/optimizations/agent-steer/withdraw",
    {
      method: "POST",
      signal: AbortSignal.timeout(30_000),
      body: JSON.stringify({ steer_key: steerKey, ids }),
    },
    source,
  );
  if (!Array.isArray(res.ids)) throw new Error("Invalid withdrawal outcome");
  if (res.delivered !== undefined && !Array.isArray(res.delivered))
    throw new Error("Invalid withdrawal outcome");
  return {
    ids: res.ids.map(String),
    ...(res.delivered === undefined ? {} : { delivered: res.delivered.map(String) }),
  };
}

/**
 * One pickable answer for a closed interview question — structurally the
 * `QuestionChoice` the answer picker renders. The UI always adds its own
 * free-text path, so this never carries an "other" option.
 */
export interface InterviewOption {
  label: string;
  description: string;
}

export interface PublicDashboardPoint {
  optimization_id: string;
  optimization_type: string | null;
  winning_model: string | null;
  baseline_metric: number | null;
  optimized_metric: number | null;
  summary_text: string | null;
  task_name: string | null;
  module_name: string | null;
  optimizer_name: string | null;
  created_at: string | null;
}

export interface PublicDashboardResponse {
  points: PublicDashboardPoint[];
}

export function getPublicDashboard(): Promise<PublicDashboardResponse> {
  return cachedGet("/dashboard/public", 15000);
}

export interface FacetOption {
  value: string;
  /** Runs this value would leave when combined with every other active filter. */
  count: number;
}

interface FacetTotals {
  models: number;
  optimizers: number;
  modules: number;
  types: number;
}

/**
 * The busiest values per dimension (capped server-side, never the full list —
 * a corpus can hold thousands of distinct models) plus, per dimension, how
 * many distinct values are available in total so the UI can say "top 8 of
 * 1,240" and offer search for the rest.
 */
export interface CorpusFacets {
  models: FacetOption[];
  optimizers: FacetOption[];
  modules: FacetOption[];
  types: FacetOption[];
  totals: FacetTotals;
}

export type FacetDimension = "models" | "optimizers";

/** The active structured filters, echoed back so facet counts are contextual. */
export interface FacetContext {
  models?: string[];
  optimizers?: string[];
  optimization_types?: string[];
  modules?: string[];
  date_from?: string; // ISO date (YYYY-MM-DD)
  date_to?: string; // ISO date (YYYY-MM-DD)
}

const FACET_LIST_KEYS = ["models", "optimizers", "optimization_types", "modules"] as const;

/**
 * The busiest filter values (models / optimizers / modules / run types) in
 * one corpus scope, each with the number of runs it would leave alongside the
 * other active filters, so each /explore tab offers exactly the values it can
 * filter to. `query` narrows the values to those containing that text
 * (case-insensitive, matched server-side), `limit` caps each list, and
 * `dimension` restricts the work to the one picker that is open (the other
 * lists come back empty). Pass no scope for the public archive; pass `owner_username` for the caller's
 * own runs or `shared_with_username` for runs shared with them (the backend
 * requires the bearer token to match the requested username).
 */
export function getCorpusFacets(
  scope: { owner_username?: string; shared_with_username?: string } = {},
  context: FacetContext = {},
  options: { query?: string; limit?: number; dimension?: FacetDimension } = {},
): Promise<CorpusFacets> {
  const params = new URLSearchParams();
  if (scope.owner_username) params.set("owner_username", scope.owner_username);
  else if (scope.shared_with_username)
    params.set("shared_with_username", scope.shared_with_username);
  for (const key of FACET_LIST_KEYS) {
    for (const value of context[key] ?? []) params.append(key, value);
  }
  if (context.date_from) params.set("date_from", context.date_from);
  if (context.date_to) params.set("date_to", context.date_to);
  if (options.query?.trim()) params.set("q", options.query.trim());
  if (options.limit) params.set("limit", String(options.limit));
  if (options.dimension) params.set("dim", options.dimension);
  const qs = params.toString();
  return cachedGet(`/dashboard/facets${qs ? `?${qs}` : ""}`, 15000);
}

export type SearchSort = "relevance" | "recent" | "oldest";

export interface SearchFilters {
  query?: string;
  models?: string[];
  optimizers?: string[];
  optimization_types?: string[];
  tasks?: string[];
  modules?: string[];
  date_from?: string; // ISO date (YYYY-MM-DD)
  date_to?: string; // ISO date (YYYY-MM-DD)
  sort?: SearchSort;
  page?: number;
  size?: number;
  /**
   * Scope the search to the caller's own jobs (including private rows). The
   * backend requires the bearer token to match this username, so only the
   * logged-in user can set this to their own name.
   */
  owner_username?: string;
  /**
   * Scope the search to runs shared with the caller via a member grant
   * (mutually exclusive with `owner_username`). Same session-match
   * requirement: only the logged-in user can set this to their own name.
   */
  shared_with_username?: string;
}

export interface SearchResult {
  optimization_id: string;
  optimization_type: string | null;
  winning_model: string | null;
  baseline_metric: number | null;
  optimized_metric: number | null;
  summary_text: string | null;
  task_name: string | null;
  module_name: string | null;
  optimizer_name: string | null;
  created_at: string | null;
  relevance: number | null;
}

export interface SearchResponse {
  results: SearchResult[];
  total: number;
  matched_ids: string[];
  /** Which backend branch served the response — drives per-row source badges. */
  search_type?: "semantic" | "lexical";
}

export function searchPublicDashboard(
  filters: SearchFilters,
  init?: { signal?: AbortSignal },
): Promise<SearchResponse> {
  return request<SearchResponse>("/dashboard/search", {
    method: "POST",
    body: JSON.stringify(filters),
    signal: init?.signal,
  });
}

export interface PopularQuery {
  query: string;
  count: number;
}

export interface PopularQueriesResponse {
  queries: PopularQuery[];
}

/** Trending public-corpus search queries, ranked by frequency over a recent window. */
export function getPopularQueries(): Promise<PopularQueriesResponse> {
  return cachedGet("/dashboard/search/popular", 60000);
}

/**
 * Record an explicitly-committed public search query for trending. Fire-and-
 * forget: only call on an explicit commit (Enter / opening a result), never on
 * debounced typing, and never for the "mine" corpus.
 *
 * Uses ``keepalive`` so the request still completes when the result-open click
 * navigates the page away mid-flight. The 204 response is ignored and all
 * errors are swallowed — a failed log never affects the user.
 */
export function logSearchQuery(query: string): void {
  try {
    void fetch(`${apiBase()}/dashboard/search/log`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query }),
      keepalive: true,
    }).catch(() => {
      // Best-effort telemetry; ignore network failures.
    });
  } catch {
    // Ignore synchronous fetch construction errors.
  }
}
