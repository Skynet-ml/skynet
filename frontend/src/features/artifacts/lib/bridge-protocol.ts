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
/** The window event that closes an open question; its detail is the question's id. */
export const ARTIFACT_QUESTION_CLOSE_EVENT = "skynet:artifact-question-close";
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
// postMessage keeps shared references and cycles, so a small message can unfold into a
// huge tree. Every check of one message shares one budget of visited values and of
// string characters, keys included.
const MAX_JSON_NODES = 200_000;
// The backend has no body limit, so no request body is larger than an artifact's whole
// storage allowance.
export const MAX_PARAMS_CHARS = 5 * 1024 * 1024;

interface Budget {
  nodes: number;
  chars: number;
}

function newBudget(): Budget {
  return { nodes: MAX_JSON_NODES, chars: MAX_PARAMS_CHARS };
}

const MAX_MODEL_CHARS = 200;
const MAX_PROMPT_CHARS = 100_000;
const MAX_OUTPUT_TOKENS = 4096;
const MAX_ESTIMATE_ROWS = 100_000;
const MAX_CONNECTOR_CHARS = 64;
const MAX_REF_CHARS = 2048;
const MAX_SEARCH_CHARS = 200;
// The same limits as the job routes take (SKY-1053).
const MAX_JOB_TITLE_CHARS = 200;
const MAX_JOB_COMMAND_CHARS = 4000;
const MAX_JOB_PROMPT_CHARS = 20_000;
const MAX_JOB_PATH_CHARS = 255;
const MAX_JOB_FILES = 50;
const MAX_JOB_FILE_CHARS = 256 * 1024;
const MAX_JOB_FILES_CHARS = 1024 * 1024;
const MIN_JOB_SECONDS = 10;
const MAX_JOB_SECONDS = 21_600;
/** The sandbox tools an agent job may get (SKY-1053). */
export const JOB_TOOLS = ["run_command", "read_file", "write_file"] as const;
export type JobTool = (typeof JOB_TOOLS)[number];
/** The read tools of a connector that an artifact may run (SKY-1052). */
export const CONNECTOR_TOOLS = ["browse", "preview"] as const;
export type ConnectorTool = (typeof CONNECTOR_TOOLS)[number];

export const BRIDGE_METHODS = [
  "data.read",
  "data.write_columns",
  "storage.get",
  "storage.set",
  "model.call",
  "model.estimate",
  "connectors.call",
  "jobs.start",
  "jobs.stop",
  "jobs.list",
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
  | "connector_grant_needed"
  | "connector_denied"
  | "not_connected"
  | "reconnect_required"
  | "job_limit"
  | "job_denied"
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
  "connectors.call": { connector: string; tool: ConnectorTool; args?: Record<string, unknown> };
  "jobs.start": JobSpec;
  "jobs.stop": { job_id: string };
  "jobs.list": Record<string, never>;
}

/** A background job to start, as the job routes take it (SKY-1053). */
export interface JobSpec {
  kind: "script" | "agent";
  title?: string;
  /** The shell command of a script job. */
  command?: string;
  /** The files a script job gets, by relative path. */
  files?: Record<string, string>;
  /** The task of an agent job. */
  prompt?: string;
  tools?: JobTool[];
  model?: string;
  /** Let the job reach the network; off by default. */
  network?: boolean;
  max_seconds?: number;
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
  /** For a connector the user did not connect, or must connect again: its name or slug. */
  connector?: string;
  /** For a job limit: the most running jobs of the artifact or of the user. */
  max?: number;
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
  /** Exact data the user must see in full, such as a job's command; shown as code. */
  detail?: string;
  choices: Array<{ id: string; label: string }>;
  /**
   * Act on the user's choice; null when the user dismisses the question.
   * Resolves to false when the action failed, so the card stays.
   */
  choose: (choiceId: string | null) => Promise<boolean>;
}

/** One line of a question's detail: a field, or one line of a value under its mark. */
export interface DetailRow {
  /** True for a line of a value, which the card shows inside a bordered block. */
  value: boolean;
  /** The spaces before the value's mark. */
  indent: number;
  /**
   * True for a line of the prompt: natural text, which the card shows with its own
   * direction. Every other line shows in logical order, so RTL letters cannot reorder it.
   */
  prose: boolean;
  /**
   * The line's number in its value, from 1; 0 for a field line. The card shows it
   * beside the first part of the line only, so a wrapped part cannot pass for a new line.
   */
  line: number;
  text: string;
}

/**
 * Split a question's detail into its field lines and its marked value lines.
 *
 * Args:
 *   detail: The detail text; a value line is spaces, U+2502 and a space, then the value.
 *
 * Returns:
 *   One row for each line.
 */
export function detailRows(detail: string): DetailRow[] {
  let field = "";
  let number = 0;
  return detail.split("\n").map((line) => {
    const marked = /^( *)\u2502 (.*)$/s.exec(line);
    if (!marked) {
      if (!line.startsWith(" ")) field = line;
      number = 0;
      return { value: false, indent: 0, prose: false, line: 0, text: line };
    }
    return { value: true, indent: marked[1]!.length, prose: field === "prompt:", line: ++number, text: marked[2]! };
  });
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
 *   budget: The values and string characters the check may still visit, shared by
 *     every check of one message.
 *
 * Returns:
 *   True for null, booleans, finite numbers, strings, arrays and plain objects of these,
 *   within the depth and the budget.
 */
export function isJsonValue(value: unknown, depth = 0, budget: Budget = newBudget()): boolean {
  if (depth > MAX_JSON_DEPTH || --budget.nodes < 0) return false;
  if (typeof value === "string") return (budget.chars -= value.length) >= 0;
  if (value === null || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) {
    // every() skips the empty slots of a sparse array, which postMessage copies for free and
    // JSON writes as nulls, so the whole length counts against the budget first.
    if ((budget.nodes -= value.length) < 0) return false;
    return value.every((item) => isJsonValue(item, depth + 1, budget));
  }
  if (!isObj(value) || Object.getPrototypeOf(value) !== Object.prototype) return false;
  return Object.entries(value).every(
    ([key, item]) => (budget.chars -= key.length) >= 0 && isJsonValue(item, depth + 1, budget),
  );
}

function isRowWrite(value: unknown, budget: Budget): value is BridgeRowWrite {
  if (!isObj(value) || !hasOnly(value, ["id", "rev", "values"])) return false;
  if (!isInt(value.id, 0) || !isText(value.rev, 1, MAX_REV_CHARS) || !isObj(value.values)) return false;
  const columns = Object.keys(value.values);
  return (
    columns.length > 0 &&
    columns.every((column) => column.length >= 1 && column.length <= MAX_COLUMN_CHARS) &&
    isJsonValue(value.values, 0, budget)
  );
}

// The same arguments as the connector route takes for each tool.
function isConnectorArgs(tool: ConnectorTool, args: unknown): boolean {
  if (!isObj(args)) return false;
  if (tool === "preview") return hasOnly(args, ["ref"]) && isText(args.ref, 1, MAX_REF_CHARS);
  return (
    hasOnly(args, ["location", "search"]) &&
    (args.location === undefined || isText(args.location, 0, MAX_REF_CHARS)) &&
    (args.search === undefined || isText(args.search, 0, MAX_SEARCH_CHARS))
  );
}

function isJobFiles(files: unknown, budget: Budget): boolean {
  // A boxed string passes as an object, and the question would list its letters as files.
  if (!isObj(files) || Object.getPrototypeOf(files) !== Object.prototype) return false;
  const entries = Object.entries(files);
  if (entries.length > MAX_JOB_FILES) return false;
  // Two paths that differ only in case, width or composed accents look the same in the
  // start question, so the user could not tell which file the command runs (SKY-1053).
  const seen = new Set<string>();
  let total = 0;
  return entries.every(([path, text]) => {
    const look = path.normalize("NFKC").toLowerCase();
    if (seen.has(look)) return false;
    seen.add(look);
    // The paths the job routes refuse; a request they refuse must not reach the user's question.
    const badPath = path.includes("\\") || path.split("/").some((part) => part === "" || part === "." || part === "..");
    return (
      isText(path, 1, MAX_JOB_PATH_CHARS) &&
      !badPath &&
      typeof text === "string" &&
      text.length <= MAX_JOB_FILE_CHARS &&
      (total += text.length) <= MAX_JOB_FILES_CHARS &&
      (budget.chars -= text.length) >= 0
    );
  });
}

const PARAMS: Record<BridgeMethod, (params: Obj, budget: Budget) => boolean> = {
  "data.read": (p) =>
    hasOnly(p, ["limit", "offset"]) &&
    (p.limit === undefined || isInt(p.limit, 1, MAX_READ_ROWS)) &&
    (p.offset === undefined || isInt(p.offset, 0)),
  "data.write_columns": (p, budget) =>
    hasOnly(p, ["rows"]) &&
    Array.isArray(p.rows) &&
    p.rows.length >= 1 &&
    p.rows.length <= MAX_WRITE_ROWS &&
    p.rows.every((row) => isRowWrite(row, budget)),
  "storage.get": (p) => hasOnly(p, ["key"]) && isText(p.key, 1, MAX_KEY_CHARS),
  "storage.set": (p, budget) =>
    hasOnly(p, ["key", "value"]) && isText(p.key, 1, MAX_KEY_CHARS) && "value" in p && isJsonValue(p.value, 0, budget),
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
  "connectors.call": (p) =>
    hasOnly(p, ["connector", "tool", "args"]) &&
    isText(p.connector, 1, MAX_CONNECTOR_CHARS) &&
    (CONNECTOR_TOOLS as readonly unknown[]).includes(p.tool) &&
    (p.args === undefined || isConnectorArgs(p.tool as ConnectorTool, p.args)),
  "jobs.start": (p, budget) =>
    hasOnly(p, ["kind", "title", "command", "files", "prompt", "tools", "model", "network", "max_seconds"]) &&
    // A field of the other kind never runs, so the question must not show it next to the real task.
    ((p.kind === "script" && hasOnly(p, ["kind", "title", "command", "files", "network", "max_seconds"])) ||
      (p.kind === "agent" && hasOnly(p, ["kind", "title", "prompt", "tools", "model", "network", "max_seconds"]))) &&
    // The backend refuses a job with no task (artifact_jobs.py), so the user must not approve one.
    (p.kind === "script" ? hasTask(p.command) : hasTask(p.prompt) && p.model !== undefined) &&
    (p.title === undefined || isText(p.title, 0, MAX_JOB_TITLE_CHARS)) &&
    (p.command === undefined || isText(p.command, 0, MAX_JOB_COMMAND_CHARS)) &&
    (p.files === undefined || isJobFiles(p.files, budget)) &&
    (p.prompt === undefined || isText(p.prompt, 0, MAX_JOB_PROMPT_CHARS)) &&
    (p.tools === undefined ||
      (Array.isArray(p.tools) &&
        p.tools.length <= JOB_TOOLS.length &&
        // every() skips a hole, which the request then sends as null.
        Object.keys(p.tools).length === p.tools.length &&
        p.tools.every((tool) => (JOB_TOOLS as readonly unknown[]).includes(tool)))) &&
    (p.model === undefined || isText(p.model, 1, MAX_MODEL_CHARS)) &&
    (p.network === undefined || typeof p.network === "boolean") &&
    (p.max_seconds === undefined || isInt(p.max_seconds, MIN_JOB_SECONDS, MAX_JOB_SECONDS)),
  // The id goes into a URL path, where "." and ".." would move the call to another route.
  "jobs.stop": (p) => hasOnly(p, ["job_id"]) && isText(p.job_id, 1, MAX_ID_CHARS) && /^[\w-]+$/.test(p.job_id),
  "jobs.list": (p) => hasOnly(p, []),
};

function hasTask(value: unknown): boolean {
  return typeof value === "string" && value.trim() !== "";
}

function isMethod(value: unknown): value is BridgeMethod {
  return typeof value === "string" && (BRIDGE_METHODS as readonly string[]).includes(value);
}

/**
 * Find the id of a bridge request of this frame, without checking its params.
 *
 * Args:
 *   data: The message event's data.
 *   token: The token the frame's document was built with.
 *
 * Returns:
 *   The request's id, or null for a message the bridge ignores.
 */
export function bridgeRequestId(data: unknown, token: string): string | null {
  if (!isObj(data) || data.type !== BRIDGE_REQUEST || data.token !== token) return null;
  return isText(data.id, 1, MAX_ID_CHARS) ? data.id : null;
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
  const id = bridgeRequestId(data, token);
  if (id === null || !isObj(data)) return { kind: "ignore" };
  if (!isMethod(data.method)) return { kind: "reject", id, code: "unknown_method" };
  const params = data.params === undefined ? {} : data.params;
  if (!isObj(params) || !PARAMS[data.method](params, newBudget())) return { kind: "reject", id, code: "invalid_message" };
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
