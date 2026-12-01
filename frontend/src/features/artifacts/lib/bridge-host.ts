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
 *
 * A frame can start, stop and list the background jobs of its own artifact
 * (SKY-1053). Each start from a frame waits for the user's allow in the chat
 * first, because a job runs code or an agent on the user's data and budget;
 * a deny fails with `job_denied`, and nothing is kept. A job start that needs
 * a first cap asks the chat, as a model call does.
 */

import {
  ARTIFACT_BUDGET_EVENT,
  ARTIFACT_QUESTION_CLOSE_EVENT,
  ARTIFACT_QUESTION_EVENT,
  BRIDGE_RESPONSE,
  JOB_TOOLS,
  MAX_PARAMS_CHARS,
  bridgeRequestId,
  createRateLimiter,
  parseBridgeMessage,
  type ArtifactBudgetRequest,
  type ArtifactQuestion,
  type BridgeError,
  type BridgeErrorCode,
  type BridgeParams,
  type BridgeRequest,
  type BridgeResponse,
  type BridgeRowWrite,
  type ModelEstimate,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "./bridge-protocol.ts";
import type { MessageKey } from "@/shared/lib/generated/ui-catalog";

/** The bridge routes the host calls, one function for each method. */
export interface BridgeApi {
  dataRead(artifactId: string, params: BridgeParams["data.read"]): Promise<unknown>;
  writeColumns(artifactId: string, rows: BridgeRowWrite[]): Promise<unknown>;
  storageGet(artifactId: string, key: string): Promise<unknown>;
  storageSet(artifactId: string, key: string, value: unknown): Promise<unknown>;
  modelCall(artifactId: string, params: BridgeParams["model.call"]): Promise<unknown>;
  modelEstimate(artifactId: string, params: BridgeParams["model.estimate"]): Promise<unknown>;
  connectorCall(artifactId: string, params: BridgeParams["connectors.call"]): Promise<unknown>;
  jobStart(artifactId: string, spec: BridgeParams["jobs.start"]): Promise<unknown>;
  jobStop(artifactId: string, jobId: string): Promise<unknown>;
  jobList(artifactId: string): Promise<unknown>;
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

/** A job start of a frame that needs the user's allow before it runs (SKY-1053). */
export interface JobStartRequest {
  artifactId: string;
  /** The exact spec the host runs after an allow; the question shows all of it. */
  spec: BridgeParams["jobs.start"];
  /** Aborts when the frame's host goes away; the open question then denies. */
  signal?: AbortSignal;
}

// The calls of one frame that may wait for the same grant question.
const MAX_GRANT_WAITERS = 5;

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
  /**
   * Ask the user to allow one job start of the frame. Resolves to true for an
   * allow. Without it, the host denies every job start.
   */
  onJobStart?: (request: JobStartRequest) => Promise<boolean>;
  /** Aborts when the frame's document is gone, so a late allow starts no job. */
  signal?: AbortSignal;
  /** The signal of the frame's current page; it aborts when that page leaves. */
  pageSignal?: () => AbortSignal;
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

// A grant question that gets no answer in this time answers "deny", so the host's wait ends
// before the frame's own wait for a connector call (600 s) runs out.
const GRANT_WAIT_MS = 540_000;

// The open grant question of each artifact and connector. A new question with the same
// id replaces the old card in the chat, so the hosts that ask again share one answer;
// otherwise the replaced card's answer would never come.
const openGrants = new Map<string, { question: ArtifactQuestion; answer: Promise<boolean> }>();

/** What `askChatForGrant` needs from the app. */
export interface GrantQuestionDeps {
  /** Keep the user's allow for the artifact and the connector. */
  grant: (artifactId: string, connector: string) => Promise<unknown>;
  /** The translated text of a UI message. */
  text: (key: MessageKey, params?: Record<string, string>) => string;
  /** Show the question in the chat. The default sends the chat's question event. */
  dispatch?: (question: ArtifactQuestion) => void;
  /** Close a question that nobody may answer any more. The default sends the close event. */
  withdraw?: (id: string) => void;
  waitMs?: number;
}

/**
 * Ask in the chat whether the artifact may use one of the user's connectors (SKY-1052).
 *
 * Args:
 *   request: The artifact, the connector and the tool the call runs.
 *   deps: The grant route, the translations and the chat.
 *
 * Returns:
 *   True once the allow is kept; false for a deny, a dismiss, or no answer in time.
 */
export function askChatForGrant(request: ConnectorGrantRequest, deps: GrantQuestionDeps): Promise<boolean> {
  const { artifactId, connector, connectorName, tool } = request;
  const { grant, text } = deps;
  const dispatch =
    deps.dispatch ??
    ((question: ArtifactQuestion) => window.dispatchEvent(new CustomEvent(ARTIFACT_QUESTION_EVENT, { detail: question })));
  const withdraw =
    deps.withdraw ?? ((id: string) => window.dispatchEvent(new CustomEvent(ARTIFACT_QUESTION_CLOSE_EVENT, { detail: id })));
  const id = `connector:${artifactId}:${connector}`;
  let open = openGrants.get(id);
  // The chat shows one card of an artifact; a grant card hidden behind a job card would
  // take its place on the user's click and could get the next click (SKY-1053).
  if (!open && openJobQuestions.has(artifactId)) return Promise.resolve(false);
  if (!open) {
    let resolve: (allowed: boolean) => void = () => {};
    const answer = new Promise<boolean>((done) => {
      resolve = done;
    });
    let answered = false;
    const finish = (allowed: boolean) => {
      answered = true;
      clearTimeout(timer);
      if (openGrants.get(id) === entry) openGrants.delete(id);
      resolve(allowed);
    };
    // A card left open after its timeout would hide a job question of the same artifact (SKY-1053).
    const timer = setTimeout(() => {
      finish(false);
      withdraw(id);
    }, deps.waitMs ?? GRANT_WAIT_MS);
    const question: ArtifactQuestion = {
      id,
      artifactId,
      title: text("artifacts.question.connector.title", { connector: connectorName }),
      text: text("artifacts.question.connector.text", {
        connector: connectorName,
        tool: text(
          tool === "preview" ? "artifacts.question.connector.tool.preview" : "artifacts.question.connector.tool.browse",
        ),
      }),
      choices: [
        { id: "allow", label: text("artifacts.question.connector.allow") },
        { id: "deny", label: text("artifacts.question.connector.deny") },
      ],
      choose: async (choiceId) => {
        // A question that timed out only closes: no call waits for its grant any more.
        if (answered) return true;
        if (choiceId !== "allow") {
          finish(false);
          return true;
        }
        // A failed grant keeps the card, so the user can try again.
        return grant(artifactId, connector).then(
          () => {
            finish(true);
            return true;
          },
          () => false,
        );
      },
    };
    const entry = { question, answer };
    open = entry;
    openGrants.set(id, entry);
  }
  dispatch(open.question);
  return open.answer;
}

/** What `askChatForJobStart` needs from the app. */
export interface JobQuestionDeps {
  /** The translated text of a UI message. */
  text: (key: MessageKey, params?: Record<string, string>) => string;
  /** Show the question in the chat. The default sends the chat's question event. */
  dispatch?: (question: ArtifactQuestion) => void;
  /** Close a question that nobody may answer any more. The default sends the close event. */
  withdraw?: (id: string) => void;
  waitMs?: number;
}

// One open job question per artifact, and none beside a grant question: a new start
// waits for no card swap, so a click always answers the request its card shows (SKY-1053).
const openJobQuestions = new Set<string>();
let jobQuestions = 0;

// Bidi controls could make the shown text read unlike the text that runs, and
// blank-looking characters could push the real text out of view (SKY-1053).
// Unassigned and private-use characters draw as nothing or as any glyph a font picks.
const HIDDEN_CHARS =
  /(?![ \t\n])[\p{Cc}\p{Cf}\p{Z}\p{Cn}\p{Co}\p{Default_Ignorable_Code_Point}\u115f\u1160\u2800\u3164\uffa0]/gu;
// A letter with many marks draws its ink over the lines around it; real text, such as
// pointed Hebrew, needs four at most.
const STACKED_MARKS = /\p{M}{5,}/gu;
// Every break the card's <pre> can show as a new line.
const LINE_BREAKS = /\r\n|[\n\r\v\f\u0085\u2028\u2029]/;
// Outside ASCII, a letter can look like another one, such as a Cyrillic "р" in a path or a host.
const NON_ASCII = /[^\x00-\x7f]/;
// A control character shows as the non-ASCII U+FFFD, so the warning covers it too.
const CONTROL = /(?![\t\n])\p{Cc}/u;
// The worker's defaults, shown when the frame leaves a field out.
const DEFAULT_JOB_SECONDS = 3600;
// The most rows a start question may show; nobody reads more before a click.
const MAX_JOB_QUESTION_LINES = 10_000;

/**
 * Write a one-line field, so its value cannot start a line of its own.
 *
 * Args:
 *   value: The field's value.
 *
 * Returns:
 *   The value with each line break shown as a return sign.
 */
function oneLine(value: string): string {
  return value.split(LINE_BREAKS).join("\u23ce");
}

/**
 * Write a multi-line value under a mark, so no line of it looks like a field.
 *
 * Args:
 *   value: The value.
 *   indent: The spaces before the mark.
 *
 * Returns:
 *   Each line of the value after the indent and the mark.
 */
function marked(value: string, indent: string): string {
  // The shell starts a new line only at a line feed; any other break shows as U+FFFD, or
  // "a\v# ; curl x" would look like a comment on a line of its own.
  return value
    .split("\n")
    .map((line) => `${indent}\u2502 ${line}`)
    .join("\n");
}

/**
 * Write the full job spec for the start question.
 *
 * The code and the task come first. Every line of a value starts with a mark,
 * so a value cannot fake a field line. Hidden characters, and marks after the
 * fourth on one letter, show as U+FFFD.
 *
 * Args:
 *   spec: The job the frame asks to start.
 *
 * Returns:
 *   The task, the files with their contents, and every other field the job gets.
 */
function jobSpecText(spec: BridgeParams["jobs.start"]): string {
  const lines: string[] = [];
  if (spec.command !== undefined) lines.push(`command:\n${marked(spec.command, "  ")}`);
  if (spec.prompt !== undefined) lines.push(`prompt:\n${marked(spec.prompt, "  ")}`);
  const files = Object.entries(spec.files ?? {});
  if (files.length > 0) {
    const encoder = new TextEncoder();
    lines.push("files:");
    for (const [path, body] of files) {
      lines.push(`  - ${oneLine(path)} (${encoder.encode(body).length} B)`);
      if (body) lines.push(marked(body, "    "));
    }
  }
  if (spec.kind === "agent") {
    if (spec.model !== undefined) lines.push(`model: ${oneLine(spec.model)}`);
    lines.push(`tools: ${spec.tools === undefined ? `${JOB_TOOLS.join(", ")} (default)` : spec.tools.join(", ") || "-"}`);
  }
  lines.push(`network: ${spec.network === true}`);
  lines.push(`max_seconds: ${spec.max_seconds ?? `${DEFAULT_JOB_SECONDS} (default)`}`);
  if (spec.title) lines.push(`title: ${oneLine(spec.title)}`);
  return lines
    .join("\n")
    .replace(HIDDEN_CHARS, "\ufffd")
    .replace(STACKED_MARKS, (run) => {
      const marks = Array.from(run);
      return marks.slice(0, 4).join("") + "\ufffd".repeat(marks.length - 4);
    });
}

/**
 * Write the start question's text, with a warning when the request has non-ASCII or control characters.
 *
 * The page writes the prompt too, so it gets the warning like the code. The title
 * only names the job, so it gets no warning; the card marks the other rows.
 *
 * Args:
 *   spec: The job the frame asks to start.
 *   text: The translated text of a UI message.
 *
 * Returns:
 *   The question's text.
 */
function jobQuestionText(spec: BridgeParams["jobs.start"], text: JobQuestionDeps["text"]): string {
  const base = text(spec.network ? "artifacts.question.job.text_network" : "artifacts.question.job.text");
  const code = [spec.command ?? "", spec.prompt ?? "", spec.model ?? "", ...Object.entries(spec.files ?? {}).flat()];
  // The base text ends with a colon before the request, so the warning goes first.
  return code.some((part) => NON_ASCII.test(part) || CONTROL.test(part)) ? `${text("artifacts.question.job.non_ascii")} ${base}` : base;
}

/**
 * Ask in the chat whether the artifact may start one background job (SKY-1053).
 *
 * The question shows the whole spec that runs, and the allow is for this
 * start only: each start asks again, because each job runs new code or a new
 * prompt. While one job question of the artifact is open, another start gets
 * no question and is denied.
 *
 * Args:
 *   request: The artifact and the job it asks to start.
 *   deps: The translations and the chat.
 *
 * Returns:
 *   True for an allow; false for a deny, a dismiss, an abort, a question
 *   that is already open, or no answer in time.
 */
export function askChatForJobStart(request: JobStartRequest, deps: JobQuestionDeps): Promise<boolean> {
  const { artifactId, spec, signal } = request;
  const { text } = deps;
  const grantOpen = [...openGrants.values()].some((grant) => grant.question.artifactId === artifactId);
  if (openJobQuestions.has(artifactId) || grantOpen || signal?.aborted) return Promise.resolve(false);
  const dispatch =
    deps.dispatch ??
    ((question: ArtifactQuestion) => window.dispatchEvent(new CustomEvent(ARTIFACT_QUESTION_EVENT, { detail: question })));
  const withdraw =
    deps.withdraw ?? ((id: string) => window.dispatchEvent(new CustomEvent(ARTIFACT_QUESTION_CLOSE_EVENT, { detail: id })));
  const detail = jobSpecText(spec);
  // Each line is a row in the chat; a request far too long to read would freeze the page.
  if (detail.split("\n").length > MAX_JOB_QUESTION_LINES) return Promise.resolve(false);
  const id = `job:${artifactId}:${++jobQuestions}`;
  openJobQuestions.add(artifactId);
  return new Promise<boolean>((resolve) => {
    let answered = false;
    const finish = (allowed: boolean) => {
      if (answered) return;
      answered = true;
      clearTimeout(timer);
      signal?.removeEventListener("abort", abort);
      openJobQuestions.delete(artifactId);
      resolve(allowed);
    };
    // A card that outlives its request would look like a start the user can still allow.
    const abort = () => {
      if (answered) return;
      finish(false);
      withdraw(id);
    };
    const timer = setTimeout(abort, deps.waitMs ?? GRANT_WAIT_MS);
    signal?.addEventListener("abort", abort);
    dispatch({
      id,
      artifactId,
      title: text(spec.kind === "agent" ? "artifacts.question.job.title_agent" : "artifacts.question.job.title_script"),
      text: jobQuestionText(spec, text),
      detail,
      choices: [
        { id: "allow", label: text("artifacts.question.job.allow") },
        { id: "deny", label: text("artifacts.question.job.deny") },
      ],
      choose: async (choiceId) => {
        finish(choiceId === "allow");
        return true;
      },
    });
  });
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
  "connectors.expired": "reconnect_required",
  "connectors.reconnect_required": "reconnect_required",
  "connectors.invalid_ref": "invalid_message",
  "artifacts.jobs.limit_artifact": "job_limit",
  "artifacts.jobs.limit_user": "job_limit",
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
  if (mapped === "not_connected" || mapped === "reconnect_required") {
    return { code: mapped, connector: typeof params.provider === "string" ? params.provider : undefined };
  }
  if (mapped === "job_limit") return { code: mapped, max: cents(params.max) };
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
    case "jobs.start":
      return api.jobStart(artifactId, request.params);
    case "jobs.stop":
      return api.jobStop(artifactId, request.params.job_id);
    case "jobs.list":
      return api.jobList(artifactId);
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
  const { token, artifactId, frame, api, onNoDataset, onGrant, onJobStart, signal, pageSignal } = options;
  const onBudget = options.onBudget ?? askChatForBudget;
  const now = options.now ?? Date.now;
  const leaves = options.leaves ?? (() => 0);
  const allow = createRateLimiter();
  let asked = false;
  // One budget question at a time; a raise can later hit the cap again, so it asks again.
  let budgetOpen = false;
  // One job question at a time, so a frame cannot fill the chat with them.
  let jobOpen = false;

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

  // One open question for each connector; the calls that wait share its answer. Only a
  // few calls may wait, so an allow does not run a burst of held calls at once.
  const grants = new Map<string, { answer: Promise<boolean>; waiting: number }>();
  const askGrant = (id: string, error: unknown): Promise<boolean> | null => {
    const params = paramsOf(error);
    const connector = typeof params.connector === "string" ? params.connector : "";
    if (!onGrant || !connector) return Promise.resolve(false);
    let open = grants.get(connector);
    if (open && open.waiting >= MAX_GRANT_WAITERS) return null;
    if (!open) {
      const answer = onGrant({
        artifactId: id,
        connector,
        connectorName: typeof params.connector_name === "string" ? params.connector_name : connector,
        tool: typeof params.tool === "string" ? params.tool : "",
      })
        .catch(() => false)
        .finally(() => grants.delete(connector));
      open = { answer, waiting: 0 };
      grants.set(connector, open);
    }
    open.waiting += 1;
    return open.answer;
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
    if (parsed.request.method === "jobs.start") {
      if (!onJobStart) return fail({ code: "job_denied" });
      if (jobOpen) return fail({ code: "rate_limited" });
      jobOpen = true;
      // The question ends when the host goes or the page that asked leaves, so its card closes.
      const ended = new AbortController();
      const end = () => ended.abort();
      const ends = [signal, pageSignal?.()].filter((item): item is AbortSignal => item !== undefined);
      for (const item of ends) item.addEventListener("abort", end);
      if (ends.some((item) => item.aborted)) end();
      const allowed = await onJobStart({ artifactId, spec: parsed.request.params, signal: ended.signal })
        .catch(() => false)
        .finally(() => {
          jobOpen = false;
          for (const item of ends) item.removeEventListener("abort", end);
        });
      // The page that made the call left, or its host is gone, so nobody would get the job.
      if (leaves() !== left || ended.signal.aborted) return;
      if (!allowed) return fail({ code: "job_denied" });
    }
    try {
      const result = await run(api, artifactId, parsed.request);
      reply({ type: BRIDGE_RESPONSE, id, ok: true, result });
    } catch (error) {
      let mapped = bridgeError(error);
      if (mapped.code === "connector_grant_needed") {
        const answer = askGrant(artifactId, error);
        if (!answer) return fail({ code: "rate_limited" });
        if (!(await answer)) return fail({ code: "connector_denied" });
        // The page that made the call left, so nobody would get the result.
        if (leaves() !== left) return;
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
