/**
 * The host side of the artifact bridge (SKY-1049). It answers only the frame
 * it created, checks each message against the protocol's schemas, limits
 * each frame to 30 messages in 5 seconds, and calls the bridge routes for
 * the frame. The frame never gets the token, the cookies or the API origin:
 * the host makes every request and posts back only the result.
 *
 * A paid model call (SKY-1050) that needs a first cap, or that does not fit
 * in the cap, fails to the frame with a typed code and asks the chat for the
 * cap. The frame has no method that sets or raises a cap; only the user does.
 *
 * A connector call (SKY-1052) that needs a grant waits while the chat asks
 * the user. The chat keeps an allow, and the host runs the call again; a deny fails
 * to the frame with `connector_denied` and keeps nothing, so the next call
 * asks again. The frame has no method that grants a connector.
 */

import {
  ARTIFACT_BUDGET_EVENT,
  BRIDGE_RESPONSE,
  MAX_PARAMS_CHARS,
  bridgeRequestId,
  createRateLimiter,
  parseBridgeMessage,
  type ArtifactBudgetRequest,
  type BridgeError,
  type BridgeErrorCode,
  type BridgeParams,
  type BridgeRequest,
  type BridgeResponse,
  type BridgeRowWrite,
  type ModelEstimate,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "./bridge-protocol.ts";

/** The bridge routes the host calls, one function for each method. */
export interface BridgeApi {
  dataRead(artifactId: string, params: BridgeParams["data.read"]): Promise<unknown>;
  writeColumns(artifactId: string, rows: BridgeRowWrite[]): Promise<unknown>;
  storageGet(artifactId: string, key: string): Promise<unknown>;
  storageSet(artifactId: string, key: string, value: unknown): Promise<unknown>;
  modelCall(artifactId: string, params: BridgeParams["model.call"]): Promise<unknown>;
  modelEstimate(artifactId: string, params: BridgeParams["model.estimate"]): Promise<unknown>;
  connectorCall(artifactId: string, params: BridgeParams["connectors.call"]): Promise<unknown>;
}

/** A connector call that needs the user's allow before it runs (SKY-1052). */
export interface ConnectorGrantRequest {
  artifactId: string;
  /** The connector's slug, as the route takes it. */
  connector: string;
  /** The connector's display name. */
  connectorName: string;
  tool: string;
}

export interface BridgeHostOptions {
  /** The token of the frame's current document. */
  token: string;
  /** The saved artifact the frame shows; null for a draft, which has no routes. */
  artifactId: string | null;
  /** The window of the frame this host created. */
  frame: () => Window | null | undefined;
  api: BridgeApi;
  /** Called once when a request finds no dataset, so the chat can ask for one. */
  onNoDataset?: (artifactId: string) => void;
  /** How many times the frame's document left; a reply after a leave would reach another page. */
  leaves?: () => number;
  /**
   * Called when a model call needs a cap or does not fit in it, while no
   * earlier budget question of this host is open. The default asks the chat.
   */
  onBudget?: (request: ArtifactBudgetRequest) => void;
  /**
   * Ask the user to allow a connector for the artifact. Resolves to true once
   * the allow is kept. Without it, the host denies every grant.
   */
  onGrant?: (request: ConnectorGrantRequest) => Promise<boolean>;
  now?: () => number;
}

// The open budget request of each artifact. A new question with the same id
// replaces the old card in the chat, so the old request is answered here;
// otherwise its host never asks again.
const openBudgets = new Map<string, () => void>();

function askChatForBudget(request: ArtifactBudgetRequest): void {
  if (typeof window === "undefined") return;
  const id = request.artifactId;
  const done = () => {
    if (openBudgets.get(id) === done) openBudgets.delete(id);
    request.done();
  };
  openBudgets.get(id)?.();
  openBudgets.set(id, done);
  window.dispatchEvent(new CustomEvent(ARTIFACT_BUDGET_EVENT, { detail: { ...request, done } }));
}

// The route error codes that have their own bridge code. Other errors map by status.
const ROUTE_CODES: Record<string, BridgeErrorCode> = {
  "artifacts.bridge.no_dataset": "no_dataset",
  "artifacts.bridge.conflict": "conflict",
  // Another write holds the dataset; the frame may try again, as after a rate limit.
  "artifacts.bridge.busy": "rate_limited",
  "artifacts.bridge.storage_key_too_large": "storage_key_too_large",
  "artifacts.bridge.storage_full": "storage_full",
  "dataset.library.too_large": "storage_full",
  "user.storage.quota_exceeded": "storage_full",
  "artifacts.bridge.budget_needed": "budget_needed",
  "artifacts.bridge.cap_reached": "cap_reached",
  "billing.insufficient_funds": "no_credit",
  "artifacts.bridge.connector_grant_needed": "connector_grant_needed",
  "connectors.not_connected": "not_connected",
};

function paramsOf(error: unknown): Record<string, unknown> {
  const params = (error as { params?: unknown } | null)?.params;
  return params && typeof params === "object" ? (params as Record<string, unknown>) : {};
}

function cents(value: unknown): number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : 0;
}

function estimateOf(value: unknown): ModelEstimate | null {
  const e = value as Partial<ModelEstimate> | null;
  if (!e || typeof e !== "object" || typeof e.byok !== "boolean") return null;
  return { low_cents: cents(e.low_cents), high_cents: cents(e.high_cents), byok: e.byok };
}

/**
 * Turn a failed route call into a bridge error.
 *
 * Args:
 *   error: What the API call threw; an artifact API error has status, code and params.
 *
 * Returns:
 *   The typed error for the frame. A conflict carries the row's current value.
 */
export function bridgeError(error: unknown): BridgeError {
  const e = (error ?? {}) as { status?: unknown; code?: unknown };
  const mapped = typeof e.code === "string" ? ROUTE_CODES[e.code] : undefined;
  const params = paramsOf(error);
  if (mapped === "cap_reached") {
    return { code: "cap_reached", spent_cents: cents(params.spent_cents), cap_cents: cents(params.cap_cents) };
  }
  if (mapped === "conflict") {
    return {
      code: "conflict",
      row_id: typeof params.row_id === "number" ? params.row_id : undefined,
      current: params.current ?? null,
      rev: typeof params.rev === "string" ? params.rev : null,
    };
  }
  if (mapped === "not_connected") {
    return { code: "not_connected", connector: typeof params.provider === "string" ? params.provider : undefined };
  }
  if (mapped) return { code: mapped };
  if (e.status === 403) return { code: "forbidden" };
  if (e.status === 404) return { code: "not_found" };
  if (e.status === 422) return { code: "invalid_message" };
  return { code: "failed" };
}

function run(api: BridgeApi, artifactId: string, request: BridgeRequest): Promise<unknown> {
  switch (request.method) {
    case "data.read":
      return api.dataRead(artifactId, { limit: request.params.limit ?? 100, offset: request.params.offset ?? 0 });
    case "data.write_columns":
      return api.writeColumns(artifactId, request.params.rows);
    case "storage.get":
      return api.storageGet(artifactId, request.params.key);
    case "storage.set":
      return api.storageSet(artifactId, request.params.key, request.params.value);
    case "model.call":
      return api.modelCall(artifactId, request.params);
    case "model.estimate":
      return api.modelEstimate(artifactId, request.params);
    case "connectors.call":
      return api.connectorCall(artifactId, { ...request.params, args: request.params.args ?? {} });
  }
}

/**
 * Make the message handler for one frame document.
 *
 * Args:
 *   options: The frame, its token, its artifact and the routes to call.
 *
 * Returns:
 *   A handler for the window's message events. It ignores every message
 *   that is not from this frame, and answers the others on the frame's window.
 */
export function createBridgeHost(options: BridgeHostOptions): (event: { source: unknown; data: unknown }) => Promise<void> {
  const { token, artifactId, frame, api, onNoDataset, onGrant } = options;
  const onBudget = options.onBudget ?? askChatForBudget;
  const now = options.now ?? Date.now;
  const leaves = options.leaves ?? (() => 0);
  const allow = createRateLimiter();
  let asked = false;
  // One budget question at a time; a raise can later hit the cap again, so it asks again.
  let budgetOpen = false;

  const askBudget = (id: string, error: unknown, mapped: BridgeError) => {
    if (budgetOpen) return;
    budgetOpen = true;
    const done = () => {
      budgetOpen = false;
    };
    if (mapped.code === "cap_reached") {
      onBudget({
        artifactId: id,
        done,
        kind: "cap_reached",
        spentCents: mapped.spent_cents ?? 0,
        capCents: mapped.cap_cents ?? 0,
      });
    } else {
      const params = paramsOf(error);
      onBudget({
        artifactId: id,
        done,
        kind: "budget_needed",
        defaultCapCents: cents(params.default_cap_cents),
        estimate: estimateOf(params.estimate),
      });
    }
  };

  // One open question for each connector; the calls that wait share its answer.
  const grants = new Map<string, Promise<boolean>>();
  const askGrant = (id: string, error: unknown): Promise<boolean> => {
    const params = paramsOf(error);
    const connector = typeof params.connector === "string" ? params.connector : "";
    if (!onGrant || !connector) return Promise.resolve(false);
    let open = grants.get(connector);
    if (!open) {
      open = onGrant({
        artifactId: id,
        connector,
        connectorName: typeof params.connector_name === "string" ? params.connector_name : connector,
        tool: typeof params.tool === "string" ? params.tool : "",
      })
        .catch(() => false)
        .finally(() => grants.delete(connector));
      grants.set(connector, open);
    }
    return open;
  };

  return async (event) => {
    const source = frame();
    if (!source || event.source !== source) return;
    const id = bridgeRequestId(event.data, token);
    if (id === null) return;
    // The frame's origin is opaque, so "*" is the only target that reaches it. The
    // window stays the same when the frame moves to another page, so a reply after
    // the document left is dropped: dataset rows must not reach that page.
    const left = leaves();
    const reply = (response: BridgeResponse) => {
      if (leaves() === left) source.postMessage(response, "*");
    };
    const fail = (error: BridgeError) => reply({ type: BRIDGE_RESPONSE, id, ok: false, error });

    // The limit comes before the full check, so a flood does not cost a full check each.
    if (!allow(now())) return fail({ code: "rate_limited" });
    const parsed = parseBridgeMessage(event.data, token);
    if (parsed.kind === "ignore") return;
    if (parsed.kind === "reject") return fail({ code: parsed.code });
    if (!artifactId) return fail({ code: "unavailable" });
    if (JSON.stringify(parsed.request.params).length > MAX_PARAMS_CHARS) return fail({ code: "invalid_message" });
    try {
      const result = await run(api, artifactId, parsed.request);
      reply({ type: BRIDGE_RESPONSE, id, ok: true, result });
    } catch (error) {
      let mapped = bridgeError(error);
      if (mapped.code === "connector_grant_needed") {
        if (!(await askGrant(artifactId, error))) return fail({ code: "connector_denied" });
        try {
          const result = await run(api, artifactId, parsed.request);
          return reply({ type: BRIDGE_RESPONSE, id, ok: true, result });
        } catch (again) {
          mapped = bridgeError(again);
        }
      }
      if (mapped.code === "no_dataset" && !asked) {
        asked = true;
        onNoDataset?.(artifactId);
      }
      if (mapped.code === "budget_needed" || mapped.code === "cap_reached") askBudget(artifactId, error, mapped);
      fail(mapped);
    }
  };
}
