/**
 * The message protocol between an artifact's frame and Skynet (SKY-1049).
 * The frame posts a request with its document's token; the host checks the
 * message against these schemas before it calls any route, and answers each
 * request with a result or a typed error. Nothing here imports the app, so
 * the frame's client script and the tests can use it.
 */

/** The `type` of a request the frame posts to the host. */
export const BRIDGE_REQUEST = "skynet-bridge-request";
/** The `type` of the answer the host posts back to the frame. */
export const BRIDGE_RESPONSE = "skynet-bridge-response";
/** The window event that asks the chat a question for an artifact. */
export const ARTIFACT_QUESTION_EVENT = "skynet:artifact-question";
/** The window event that asks the chat for an artifact's budget cap (SKY-1050). */
export const ARTIFACT_BUDGET_EVENT = "skynet:artifact-budget";

/** Each frame may post this many requests in each window of time. */
export const RATE_LIMIT = { count: 30, windowMs: 5_000 } as const;

// The same limits as the bridge routes, so a bad request stops in the browser.
const MAX_READ_ROWS = 500;
const MAX_WRITE_ROWS = 500;
const MAX_KEY_CHARS = 200;
const MAX_COLUMN_CHARS = 255;
const MAX_REV_CHARS = 64;
const MAX_ID_CHARS = 64;
const MAX_JSON_DEPTH = 64;
const MAX_MODEL_CHARS = 200;
const MAX_PROMPT_CHARS = 100_000;
const MAX_OUTPUT_TOKENS = 4096;
const MAX_ESTIMATE_ROWS = 100_000;

export const BRIDGE_METHODS = [
  "data.read",
  "data.write_columns",
  "storage.get",
  "storage.set",
  "model.call",
  "model.estimate",
] as const;
export type BridgeMethod = (typeof BRIDGE_METHODS)[number];

export type BridgeErrorCode =
  | "invalid_message"
  | "unknown_method"
  | "rate_limited"
  | "unavailable"
  | "no_dataset"
  | "conflict"
  | "forbidden"
  | "not_found"
  | "storage_key_too_large"
  | "storage_full"
  | "budget_needed"
  | "cap_reached"
  | "no_credit"
  | "failed";

export interface BridgeRowWrite {
  id: number;
  /** The row's revision from the read; a changed row refuses the write. */
  rev: string;
  values: Record<string, unknown>;
}

export interface BridgeParams {
  "data.read": { limit?: number; offset?: number };
  "data.write_columns": { rows: BridgeRowWrite[] };
  "storage.get": { key: string };
  "storage.set": { key: string; value: unknown };
  "model.call": { model: string; prompt: string; max_tokens?: number };
  "model.estimate": { model: string; prompt: string; rows?: number; max_tokens?: number };
}

export type BridgeRequest = {
  [M in BridgeMethod]: { id: string; method: M; params: BridgeParams[M] };
}[BridgeMethod];

export interface BridgeError {
  code: BridgeErrorCode;
  /** For a conflict: the row, its current value and its current revision. */
  row_id?: number;
  current?: unknown;
  rev?: string | null;
  /** For a reached cap: the spend and the cap, in cents. */
  spent_cents?: number;
  cap_cents?: number;
}

/** A cost range in cents; a BYOK call has no Skynet model fee. */
export interface ModelEstimate {
  low_cents: number;
  high_cents: number;
  byok: boolean;
}

/**
 * The detail of `ARTIFACT_BUDGET_EVENT`: a paid call of an artifact needs a
 * first cap, or does not fit in its cap. The chat turns it into a question.
 */
export type ArtifactBudgetRequest = { artifactId: string; done: () => void } & (
  | { kind: "budget_needed"; defaultCapCents: number; estimate: ModelEstimate | null }
  | { kind: "cap_reached"; spentCents: number; capCents: number }
);

export type BridgeResponse =
  | { type: typeof BRIDGE_RESPONSE; id: string; ok: true; result: unknown }
  | { type: typeof BRIDGE_RESPONSE; id: string; ok: false; error: BridgeError };

export type ParsedBridgeMessage =
  | { kind: "ignore" }
  | { kind: "reject"; id: string; code: "invalid_message" | "unknown_method" }
  | { kind: "request"; request: BridgeRequest };

/**
 * A question the host asks in the chat for an artifact, as the detail of
 * `ARTIFACT_QUESTION_EVENT`. The chat shows it as one generic card.
 */
export interface ArtifactQuestion {
  /** A new question with the same id replaces the old one. */
  id: string;
  artifactId: string;
  title: string;
  text: string;
  choices: Array<{ id: string; label: string }>;
  /**
   * Act on the user's choice; null when the user dismisses the question.
   * Resolves to false when the action failed, so the card stays.
   */
  choose: (choiceId: string | null) => Promise<boolean>;
}

type Obj = Record<string, unknown>;

function isObj(value: unknown): value is Obj {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function hasOnly(value: Obj, keys: readonly string[]): boolean {
  return Object.keys(value).every((key) => keys.includes(key));
}

function isInt(value: unknown, min: number, max = Number.MAX_SAFE_INTEGER): value is number {
  return Number.isInteger(value) && (value as number) >= min && (value as number) <= max;
}

function isText(value: unknown, min: number, max: number): value is string {
  return typeof value === "string" && value.length >= min && value.length <= max;
}

/**
 * Check that a value is plain JSON, as the routes store it.
 *
 * Args:
 *   value: The value to check.
 *   depth: How deep the check is in the value.
 *
 * Returns:
 *   True for null, booleans, finite numbers, strings, arrays and plain objects of these.
 */
export function isJsonValue(value: unknown, depth = 0): boolean {
  if (depth > MAX_JSON_DEPTH) return false;
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every((item) => isJsonValue(item, depth + 1));
  if (!isObj(value) || Object.getPrototypeOf(value) !== Object.prototype) return false;
  return Object.values(value).every((item) => isJsonValue(item, depth + 1));
}

function isRowWrite(value: unknown): value is BridgeRowWrite {
  if (!isObj(value) || !hasOnly(value, ["id", "rev", "values"])) return false;
  if (!isInt(value.id, 0) || !isText(value.rev, 1, MAX_REV_CHARS) || !isObj(value.values)) return false;
  const columns = Object.keys(value.values);
  return (
    columns.length > 0 &&
    columns.every((column) => column.length >= 1 && column.length <= MAX_COLUMN_CHARS) &&
    isJsonValue(value.values)
  );
}

const PARAMS: Record<BridgeMethod, (params: Obj) => boolean> = {
  "data.read": (p) =>
    hasOnly(p, ["limit", "offset"]) &&
    (p.limit === undefined || isInt(p.limit, 1, MAX_READ_ROWS)) &&
    (p.offset === undefined || isInt(p.offset, 0)),
  "data.write_columns": (p) =>
    hasOnly(p, ["rows"]) &&
    Array.isArray(p.rows) &&
    p.rows.length >= 1 &&
    p.rows.length <= MAX_WRITE_ROWS &&
    p.rows.every(isRowWrite),
  "storage.get": (p) => hasOnly(p, ["key"]) && isText(p.key, 1, MAX_KEY_CHARS),
  "storage.set": (p) =>
    hasOnly(p, ["key", "value"]) && isText(p.key, 1, MAX_KEY_CHARS) && "value" in p && isJsonValue(p.value),
  "model.call": (p) =>
    hasOnly(p, ["model", "prompt", "max_tokens"]) &&
    isText(p.model, 1, MAX_MODEL_CHARS) &&
    isText(p.prompt, 1, MAX_PROMPT_CHARS) &&
    (p.max_tokens === undefined || isInt(p.max_tokens, 1, MAX_OUTPUT_TOKENS)),
  "model.estimate": (p) =>
    hasOnly(p, ["model", "prompt", "rows", "max_tokens"]) &&
    isText(p.model, 1, MAX_MODEL_CHARS) &&
    isText(p.prompt, 1, MAX_PROMPT_CHARS) &&
    (p.rows === undefined || isInt(p.rows, 1, MAX_ESTIMATE_ROWS)) &&
    (p.max_tokens === undefined || isInt(p.max_tokens, 1, MAX_OUTPUT_TOKENS)),
};

function isMethod(value: unknown): value is BridgeMethod {
  return typeof value === "string" && (BRIDGE_METHODS as readonly string[]).includes(value);
}

/**
 * Read a message that a frame posted, against the bridge's schemas.
 *
 * Args:
 *   data: The message event's data.
 *   token: The token the frame's document was built with.
 *
 * Returns:
 *   "ignore" for a message that is not a bridge request of this frame, or
 *   that has no id to answer; "reject" with a typed code for a bad method or
 *   bad params; else the checked request.
 */
export function parseBridgeMessage(data: unknown, token: string): ParsedBridgeMessage {
  if (!isObj(data) || data.type !== BRIDGE_REQUEST || data.token !== token) return { kind: "ignore" };
  if (!isText(data.id, 1, MAX_ID_CHARS)) return { kind: "ignore" };
  const id = data.id;
  if (!isMethod(data.method)) return { kind: "reject", id, code: "unknown_method" };
  const params = data.params === undefined ? {} : data.params;
  if (!isObj(params) || !PARAMS[data.method](params)) return { kind: "reject", id, code: "invalid_message" };
  return { kind: "request", request: { id, method: data.method, params } as BridgeRequest };
}

/**
 * Make a sliding-window limiter for one frame.
 *
 * Args:
 *   count: The most messages in one window.
 *   windowMs: The window's length in milliseconds.
 *
 * Returns:
 *   A function that takes the time now and says whether one more message may pass.
 */
export function createRateLimiter(
  count: number = RATE_LIMIT.count,
  windowMs: number = RATE_LIMIT.windowMs,
): (now: number) => boolean {
  const times: number[] = [];
  return (now) => {
    while (times.length && now - times[0]! >= windowMs) times.shift();
    if (times.length >= count) return false;
    times.push(now);
    return true;
  };
}
