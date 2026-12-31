"use client";

import * as React from "react";
import { toast } from "react-toastify";

import type { ChatStreamFrame } from "@/features/local-engine/chat-stream";
import { EngineError, engineCall } from "@/features/local-engine";
import type { ChatMessage } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { MediaUrlContext } from "@/shared/ui/agent/media-attachments";
import { emptyAnswers, type AskAnswer } from "@/shared/ui/agent/types";

import { ApprovalCard } from "./components/ApprovalCard";
import { ChatSourceContext } from "./components/JobSummaryCard";
import { UserInputCard } from "./components/UserInputCard";
import { useInputFiles } from "./hooks/use-input-files";
import { resolveChatMediaUrl } from "./lib/chat-media";
import { dispatchGeneralistEvent } from "./lib/stream-events";
import type { GeneralistAgentHandlers } from "./lib/stream";
import type { ApprovalChoice, PendingApprovalPayload, UserInputRequestPayload } from "./lib/types";
import { userInputAnswers } from "./lib/user-input";
import { answerFiles } from "./lib/window-files";

const EVENTS: readonly string[] = [
  "pending_approval",
  "approval_resolved",
  "user_input_request",
  "user_input_resolved",
] satisfies Array<ChatStreamFrame["event"]>;

const ALLOW = { once: "accept", conversation: "accept_for_session", always: "accept_always" } as const;

/** The approvals and questions that still wait, in the order in which the agent asked. */
function openRequests(messages: readonly ChatMessage[]) {
  const approvals = new Map<string, PendingApprovalPayload>();
  const inputs = new Map<string, UserInputRequestPayload>();
  const handlers = {
    // The engine names the answers in `options`. The card shows "Always allow in this chat" only with `chat_rule`.
    onPendingApproval: (each) =>
      void approvals.set(each.id, { ...each, chat_rule: each.options?.includes("accept_for_session") }),
    onApprovalResolved: ({ id }) => void approvals.delete(id),
    onUserInputRequest: (each) => void inputs.set(each.requestId, each),
    onUserInputResolved: (id) => void inputs.delete(id),
  } satisfies Partial<GeneralistAgentHandlers> as unknown as GeneralistAgentHandlers;
  for (const { frames } of messages)
    for (const { event, data } of frames ?? [])
      if (EVENTS.includes(event)) dispatchGeneralistEvent(handlers, event, data as unknown as Record<string, unknown>, () => "");
  return { approvals: [...approvals.values()], inputs: [...inputs.values()] };
}

/** The request has its answer already, or its turn ended. A problem of the link has a reason. */
const isOver = (error: unknown) =>
  error instanceof EngineError && !error.reason && (error.code === "not_found" || error.code === "refused");

/** The open approvals and questions of a chat on another computer. The answers go to that computer. */
export default function EngineRequests({
  chatId,
  messages,
  working,
}: {
  chatId: string;
  messages: readonly ChatMessage[];
  /** The agent does a turn now. */
  working: boolean;
}) {
  const latestWorking = React.useRef(working);
  React.useLayoutEffect(() => {
    latestWorking.current = working;
  }, [working]);
  const open = React.useMemo(() => openRequests(messages), [messages]);
  // An answered card goes away before the other computer says so.
  const [done, setDone] = React.useState<ReadonlySet<string>>(new Set());
  const approvals = open.approvals.filter(({ id }) => !done.has(id));
  const request = open.inputs.find(({ requestId }) => !done.has(requestId)) ?? null;
  const [drafts, setDrafts] = React.useState<Record<string, { answers: AskAnswer[]; step: number }>>({});
  const draft = request ? drafts[request.requestId] : undefined;
  const step = draft?.step ?? 0;
  const files = useInputFiles(request, step, true, true);
  const answering = React.useRef(new Set<string>());

  /** Sends one answer at a time for a request. True when the request is over. */
  const answer = async (id: string, work: () => Promise<void>): Promise<boolean> => {
    if (answering.current.has(id)) return false;
    answering.current.add(id);
    try {
      await work();
    } catch (error) {
      if (!isOver(error)) {
        toast.error(msg("machine_handoff.there.request_failed"), { toastId: "machine-handoff" });
        return false;
      }
      toast.info(msg("machine_handoff.there.request_over"), { toastId: "machine-handoff" });
    } finally {
      answering.current.delete(id);
    }
    setDone((all) => new Set(all).add(id));
    return true;
  };

  const decide = async (id: string, approved: boolean, choice?: ApprovalChoice) => {
    const scope = choice?.scope ?? "once";
    const decision = approved && scope !== "cancel" ? ALLOW[scope] : "decline";
    const decideWith = (feedback?: string) =>
      engineCall<void>("movedChat", "answerApproval", chatId, { requestId: id, decision, ...(feedback ? { feedback } : {}) });
    await answer(id, () =>
      decideWith(choice?.note).catch((error: unknown) => {
        // This CLI takes no note with the answer. The answer itself must still arrive.
        if (!choice?.note || !(error instanceof EngineError) || error.code !== "unsupported") throw error;
        return decideWith();
      }),
    );
  };

  /** Refuses the action and ends the turn, also for a CLI that would go on after the refusal. */
  const cancelTurn = async (id: string) => {
    const over = await answer(id, () =>
      engineCall<void>("movedChat", "answerApproval", chatId, { requestId: id, decision: "cancel" }),
    );
    if (!over || !latestWorking.current) return;
    try {
      await engineCall<void>("movedChat", "stop", chatId);
    } catch {
      toast.error(msg("machine_handoff.there.stop_failed"), { toastId: "machine-handoff" });
    }
  };

  const submit = async (given: AskAnswer[]) => {
    if (!request) return;
    const { requestId, questions } = request;
    if (files.blockedStep >= 0) {
      setDrafts((all) => ({ ...all, [requestId]: { answers: given, step: files.blockedStep } }));
      return;
    }
    const many = new Set(questions.flatMap((question) => (question.multiSelect ? [question.id] : [])));
    const answers = Object.fromEntries(
      Object.entries(userInputAnswers(questions, given))
        .filter(([, values]) => values.length > 0)
        .map(([id, values]) => [id, many.has(id) ? values : values.join(", ")]),
    );
    const sent = await answer(requestId, async () => {
      const own = await answerFiles(chatId, files.attachments);
      if (Object.keys(answers).length === 0 && Object.keys(own).length === 0)
        await engineCall<void>("movedChat", "dismissQuestion", chatId, requestId);
      else
        await engineCall<void>("movedChat", "answerQuestion", chatId, {
          requestId,
          answers,
          ...own,
        });
    });
    if (sent) files.discard();
  };

  if (!request && approvals.length === 0) return null;
  return (
    <ChatSourceContext.Provider value="local">
      <MediaUrlContext.Provider value={resolveChatMediaUrl}>
        <div className="max-h-[45%] shrink-0 space-y-2 overflow-y-auto">
          {request && (
            <UserInputCard
              key={request.requestId}
              request={request}
              answers={draft?.answers ?? emptyAnswers(request.questions.length)}
              step={step}
              files={files}
              onChange={(given, at) =>
                setDrafts((all) => ({ ...all, [request.requestId]: { answers: given, step: at } }))
              }
              onSubmit={(given) => void submit(given)}
            />
          )}
          {approvals.map((each) => (
            <ApprovalCard
              key={each.id}
              payload={each}
              onResolve={(approved, choice) => decide(each.id, approved, choice)}
              onCancel={() => cancelTurn(each.id)}
            />
          ))}
        </div>
      </MediaUrlContext.Provider>
    </ChatSourceContext.Provider>
  );
}
