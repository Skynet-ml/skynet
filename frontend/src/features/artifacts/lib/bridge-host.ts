/**
 * The host side of the artifact bridge (SKY-1049). It answers only the frame
 * it created, checks each message against the protocol's schemas, limits
 * each frame to 30 messages in 5 seconds, and calls the bridge routes for
 * the frame. The frame never gets the token, the cookies or the API origin:
 * the host makes every request and posts back only the result.
 */

import {
  BRIDGE_RESPONSE,
  createRateLimiter,
  parseBridgeMessage,
  type BridgeError,
  type BridgeErrorCode,
  type BridgeParams,
  type BridgeRequest,
  type BridgeResponse,
  type BridgeRowWrite,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "./bridge-protocol.ts";

/** The bridge routes the host calls, one function for each method. */
export interface BridgeApi {
  dataRead(artifactId: string, params: BridgeParams["data.read"]): Promise<unknown>;
  writeColumns(artifactId: string, rows: BridgeRowWrite[]): Promise<unknown>;
  storageGet(artifactId: string, key: string): Promise<unknown>;
  storageSet(artifactId: string, key: string, value: unknown): Promise<unknown>;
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
  now?: () => number;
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
};

// The backend has no body limit, so the host does not send a request body larger than
// an artifact's whole storage allowance.
export const MAX_PARAMS_CHARS = 5 * 1024 * 1024;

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
  const e = (error ?? {}) as { status?: unknown; code?: unknown; params?: unknown };
  const mapped = typeof e.code === "string" ? ROUTE_CODES[e.code] : undefined;
  if (mapped === "conflict") {
    const params = (e.params && typeof e.params === "object" ? e.params : {}) as Record<string, unknown>;
    return {
      code: "conflict",
      row_id: typeof params.row_id === "number" ? params.row_id : undefined,
      current: params.current ?? null,
      rev: typeof params.rev === "string" ? params.rev : null,
    };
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
  const { token, artifactId, frame, api, onNoDataset } = options;
  const now = options.now ?? Date.now;
  const leaves = options.leaves ?? (() => 0);
  const allow = createRateLimiter();
  let asked = false;

  return async (event) => {
    const source = frame();
    if (!source || event.source !== source) return;
    const parsed = parseBridgeMessage(event.data, token);
    if (parsed.kind === "ignore") return;
    // The frame's origin is opaque, so "*" is the only target that reaches it. The
    // window stays the same when the frame moves to another page, so a reply after
    // the document left is dropped: dataset rows must not reach that page.
    const left = leaves();
    const reply = (response: BridgeResponse) => {
      if (leaves() === left) source.postMessage(response, "*");
    };
    const id = parsed.kind === "reject" ? parsed.id : parsed.request.id;
    const fail = (error: BridgeError) => reply({ type: BRIDGE_RESPONSE, id, ok: false, error });

    if (!allow(now())) return fail({ code: "rate_limited" });
    if (parsed.kind === "reject") return fail({ code: parsed.code });
    if (!artifactId) return fail({ code: "unavailable" });
    if (JSON.stringify(parsed.request.params).length > MAX_PARAMS_CHARS) return fail({ code: "invalid_message" });
    try {
      const result = await run(api, artifactId, parsed.request);
      reply({ type: BRIDGE_RESPONSE, id, ok: true, result });
    } catch (error) {
      const mapped = bridgeError(error);
      if (mapped.code === "no_dataset" && !asked) {
        asked = true;
        onNoDataset?.(artifactId);
      }
      fail(mapped);
    }
  };
}
