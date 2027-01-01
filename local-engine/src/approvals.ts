/** Permission requests and questions from the CLI. */
import { randomUUID } from "node:crypto";
import { storeAttachments, type Stored } from "./attachments.ts";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import type { ApprovalOption } from "./chat-stream.ts";
import { derivePendingThreadRequests, id, ORCHESTRATION, type T3Projection } from "./t3.ts";
import { LocalChatError, type ApprovalAnswer, type ApprovalsApi } from "./types.ts";

const DECISIONS = {
  accept: "accept",
  accept_for_session: "acceptForSession",
  accept_always: "acceptAlways",
  decline: "decline",
  cancel: "cancel",
} as const satisfies Record<ApprovalOption, string>;

type PendingApproval = ReturnType<typeof derivePendingThreadRequests>["approvals"][number];

// T3's ACP adapter answers `acceptForSession` with the CLI's `allow_always`, which can outlive the chat.
const ACP_DRIVERS: ReadonlySet<string> = new Set(["acpRegistry", "fx", "kiro", "antigravity"]);

const driverOf = (projection: T3Projection, requestId: string) =>
  projection.runtimeRequests.find((request) => request.id === requestId)?.nativeRequestRef?.driver;

/** The answers that a request takes. No answer in the list gives more than its name says. */
export function offeredApprovalOptions(projection: T3Projection, approval: PendingApproval): ReadonlyArray<ApprovalOption> {
  const driver = driverOf(projection, approval.requestId);
  const acp = driver !== undefined && ACP_DRIVERS.has(driver);
  if (approval.options) {
    const offered = new Set(approval.options.map((option) => (acp && option.decision === "acceptForSession" ? "acceptAlways" : option.decision)));
    return (Object.keys(DECISIONS) as ApprovalOption[]).filter((name) => offered.has(DECISIONS[name]));
  }
  // Without a list, T3 does not tell what an ACP CLI offers. OpenCode 1 treats "for session" as "once".
  if (acp || driver === undefined || driver === "opencode") return ["accept", "decline", "cancel"];
  return ["accept", "accept_for_session", "decline", "cancel"];
}

export function createApprovals({ connection }: Context): ApprovalsApi {
  /** Reads the server, not a cache: an answer must match a request that waits now. */
  const pending = async (chatId: string) => {
    const projection = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId) });
    return { ...derivePendingThreadRequests(projection), projection };
  };

  const question = async (chatId: string, requestId: string) => {
    const { userInputs, projection } = await pending(chatId);
    const found = userInputs.find((request) => request.requestId === requestId);
    if (!found) throw new LocalChatError("not_found", "This question is not open any more.");
    if (found.responseCapability === "not_resumable") throw new LocalChatError("refused", "The CLI that asked this question is gone. Send a new message.");
    return { ...found, driver: driverOf(projection, requestId) };
  };

  return {
    async answerApproval(chatId, answer) {
      if (!Object.hasOwn(DECISIONS, answer.decision)) throw new LocalChatError("invalid", `Unknown decision ${JSON.stringify(answer.decision)}.`);
      const { approvals, projection } = await pending(chatId);
      const request = approvals.find((approval) => approval.requestId === answer.requestId);
      if (!request) throw new LocalChatError("not_found", "This permission request is not open any more.");
      if (request.responseCapability !== "live") throw new LocalChatError("refused", "The CLI that asked for permission is gone. Send a new message.");
      const refusal = answer.decision === "decline" || answer.decision === "cancel";
      if (!refusal && !offeredApprovalOptions(projection, request).includes(answer.decision)) {
        throw new LocalChatError("unsupported", `This CLI does not offer ${answer.decision} for this request.`);
      }
      if (answer.feedback !== undefined && !(answer.decision === "decline" && request.supportsFeedback)) {
        throw new LocalChatError("unsupported", "Feedback works only with decline, and only for a CLI that reads it.");
      }
      // An ACP CLI reads T3's `acceptAlways` as a refusal. Its `allow_always` goes by `acceptForSession`.
      const always = answer.decision === "accept_always" && ACP_DRIVERS.has(driverOf(projection, answer.requestId) ?? "");
      await connection.command({
        type: "runtime-request.respond",
        commandId: newCommandId(),
        threadId: id(chatId),
        requestId: id(answer.requestId),
        decision: always ? "acceptForSession" : DECISIONS[answer.decision],
        ...(answer.feedback === undefined ? {} : { feedback: answer.feedback }),
      });
    },

    async answerQuestion(chatId, answer) {
      const { questions } = await question(chatId, answer.requestId);
      const known = new Set(questions.map((entry) => entry.id));
      const files = Object.entries(answer.attachments ?? {}).filter(([, own]) => own.length > 0);
      const uploads = Object.entries(answer.uploads ?? {}).filter(([, own]) => own.length > 0);
      const withFiles = new Set([...files, ...uploads].map(([key]) => key));
      for (const key of [...Object.keys(answer.answers), ...withFiles]) {
        if (!known.has(key)) throw new LocalChatError("invalid", `There is no question ${JSON.stringify(key)}.`);
      }
      for (const entry of questions) {
        const value = Object.hasOwn(answer.answers, entry.id) ? answer.answers[entry.id] : undefined;
        if (value === undefined || value.length === 0) {
          if (entry.required !== false && !withFiles.has(entry.id)) throw new LocalChatError("invalid", `Answer the question ${JSON.stringify(entry.question)}.`);
        } else if (typeof value !== "string" && !entry.multiSelect) {
          throw new LocalChatError("invalid", `The question ${JSON.stringify(entry.question)} takes one answer.`);
        } else if (typeof value !== "string" && entry.maxSelections !== undefined && value.length > entry.maxSelections) {
          throw new LocalChatError("invalid", `Choose at most ${entry.maxSelections} for ${JSON.stringify(entry.question)}.`);
        }
      }
      const stored: Record<string, Stored[]> = {};
      for (const [key, own] of files) stored[key] = await storeAttachments(connection, chatId, randomUUID(), own);
      for (const [key, own] of uploads) stored[key] = [...(stored[key] ?? []), ...own.map((file) => ({ ...file, id: id<never>(file.id) }))];
      await connection.command({
        type: "runtime-request.respond",
        commandId: newCommandId(),
        threadId: id(chatId),
        requestId: id(answer.requestId),
        answers: answer.answers,
        ...(withFiles.size > 0 ? { attachmentsByQuestionId: stored } : {}),
      });
    },

    async dismissQuestion(chatId, requestId) {
      const target = { commandId: newCommandId(), threadId: id<never>(chatId), requestId: id<never>(requestId) };
      const { dismissible, driver } = await question(chatId, requestId);
      if (dismissible) {
        await connection.command({ type: "thread.user-input.dismiss", ...target });
        return;
      }
      // T3 refuses its own dismiss while the CLI waits, so the CLI gets a cancel without answers.
      // T3's Codex and OpenCode adapters want an empty set of answers for that. Its Muse adapter takes neither.
      if (driver === "muse") throw new LocalChatError("unsupported", "Muse needs an answer. Answer the question or stop the turn.");
      const empty = driver === "codex" || driver === "opencode" ? { answers: {} } : {};
      await connection.command({ type: "runtime-request.respond", ...target, decision: "cancel", ...empty });
    },
  };
}
