"use client";

import * as React from "react";
import { createPortal } from "react-dom";
import { toast } from "react-toastify";

import { publishSideChats, useSideChatsShown } from "@/features/artifacts/tabs/side-chats-tab";
import { EngineError, engineCall } from "@/features/local-engine";
import {
  dropUnusedSideChat,
  knownEngineChat,
  knownEngineChats,
  onEngineChats,
  startSideChat,
} from "@/features/local-engine/chats";
import type { ChatSummary } from "@/features/local-engine/types";
import { cliAccountName, useChatCliAccount, useChatCliAccounts } from "@/features/local-runtime";
import { SideChats, type SideChat, type SideChatsProps } from "@/features/side-chats";
import { runCliLabel } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import { emptyAnswers, type AskAnswer } from "@/shared/ui/agent/types";
import { MediaUrlContext } from "@/shared/ui/agent/media-attachments";

import { useGeneralistAgent, type UseGeneralistAgentArgs } from "../hooks/use-generalist-agent";
import { useInputFiles } from "../hooks/use-input-files";
import { useToolNames } from "../hooks/use-tool-names";
import { resolveChatMediaUrl } from "../lib/chat-media";
import { loadConversation } from "../lib/conversation-api";
import { hideKickoffs } from "../lib/screen-agent";
import { menuPick, type MenuPick } from "../lib/side-chat-model";
import type { InteractionMode } from "../lib/types";
import { userInputAnswers } from "../lib/user-input";
import { ApprovalCard } from "./ApprovalCard";
import { ChatThreadSkeleton } from "./ChatThreadSkeleton";
import { ChatSourceContext } from "./JobSummaryCard";
import { UserInputCard } from "./UserInputCard";

/** What a side chat takes from its main chat. */
export interface SideChatsHostProps {
  /** The main chat. */
  chatId: string;
  /** The main chat's folder on this Mac. */
  folder: string | null;
  wizardState: UseGeneralistAgentArgs["wizardState"];
  trustMode: UseGeneralistAgentArgs["trustMode"];
  interactionMode: InteractionMode;
  /** The main chat's picks, with which a new side chat starts. */
  pick: MenuPick;
  cliAccounts: Readonly<Record<string, string>>;
  fast: boolean;
  ultrafast: boolean;
  /** The main chat's model menu, without the parts that belong to one chat. */
  modelMenu: ReturnType<SideChatsProps["modelMenu"]>;
  transcript: Omit<SideChatsProps["transcript"], "toolNames">;
  formatElapsed: SideChatsProps["formatElapsed"];
  /** Opens the settings of a CLI's accounts. */
  onManageAccounts: (cli: string) => void;
}

interface Question {
  readonly chatId: string;
  readonly text: string;
}

// A question of `/side` waits here until the side chats of its chat are on screen.
let asked: Question | null = null;
const listeners = new Set<() => void>();
const setAsked = (next: Question | null) => {
  asked = next;
  for (const cb of [...listeners]) cb();
};

/** Send a question in a new side chat of `chatId`. */
export function askSideChat(chatId: string, text: string): void {
  setAsked({ chatId, text });
}

function useAsked(): Question | null {
  return React.useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => {
        listeners.delete(cb);
      };
    },
    () => asked,
    () => null,
  );
}

/**
 * The side chats of the open chat. They cost a second chat session, so they start when the user first
 * opens their tab or asks with `/side`, and then stay while this chat is open.
 */
export function SideChatsHost(props: SideChatsHostProps) {
  return <LazyHost key={props.chatId} {...props} />;
}

function LazyHost(props: SideChatsHostProps) {
  const shown = useSideChatsShown();
  const question = useAsked();
  const wanted = shown || question?.chatId === props.chatId;
  const [started, setStarted] = React.useState(false);
  if (wanted && !started) setStarted(true);
  return started ? <Host {...props} /> : null;
}

const isBusy = (chat: ChatSummary) =>
  chat.status === "starting" || chat.status === "running" || chat.status === "queued";

const NO_MESSAGES: SideChat["messages"] = [];

function Host({
  chatId,
  folder,
  wizardState,
  trustMode,
  interactionMode,
  pick: mainPick,
  cliAccounts,
  fast,
  ultrafast,
  modelMenu,
  transcript,
  formatElapsed,
  onManageAccounts,
}: SideChatsHostProps) {
  const side = useGeneralistAgent({ wizardState, trustMode, side: true });
  const [element] = React.useState(() => {
    const div = document.createElement("div");
    div.className = "flex min-h-0 flex-1 flex-col";
    return div;
  });
  React.useEffect(() => publishSideChats(element), [element]);

  const known = React.useSyncExternalStore(onEngineChats, knownEngineChats, knownEngineChats);
  const rows = React.useMemo(
    () =>
      known
        .filter((chat) => chat.sideChat && chat.parentId === chatId)
        .sort((a, b) => b.createdAt.localeCompare(a.createdAt)),
    [known, chatId],
  );
  const [openId, setOpenId] = React.useState<string | null>(null);
  const [failed, setFailed] = React.useState<string | null>(null);
  // The picks the user made here, or a new side chat got from the main chat. The engine has them after a message.
  const [picks, setPicks] = React.useState<Readonly<Record<string, MenuPick>>>({});
  const live = openId !== null && side.conversationId === openId;
  const latest = React.useRef({ side, picks, mainPick, cliAccounts, fast, ultrafast, interactionMode, openId });
  React.useLayoutEffect(() => {
    latest.current = { side, picks, mainPick, cliAccounts, fast, ultrafast, interactionMode, openId };
  });

  /** Closes a side chat here. One without a message goes away; the turn of another one goes on. */
  const leave = React.useCallback((id: string) => {
    const { side: agent } = latest.current;
    const empty = agent.conversationId === id && agent.messages.length === 0;
    agent.leaveConversation(id);
    if (empty && knownEngineChat(id)?.started === false) void dropUnusedSideChat(id).catch(() => {});
  }, []);

  /** Puts the modes and picks of a side chat in the session that just opened. */
  const prepare = React.useCallback((chat: ChatSummary) => {
    const now = latest.current;
    const own = now.picks[chat.id] ?? (chat.started ? menuPick(chat.model) : now.mainPick);
    setPicks((all) => ({ ...all, [chat.id]: own }));
    now.side.setModel(own.model);
    now.side.setReasoningEffort(own.effort);
    now.side.setInteractionMode(now.interactionMode);
    if (chat.started) return;
    now.side.setFastMode(now.fast);
    now.side.setUltrafastMode(now.ultrafast);
    for (const [cli, account] of Object.entries(now.cliAccounts)) now.side.setCliAccount(cli, account);
  }, []);

  const load = React.useCallback(
    async (id: string) => {
      setFailed(null);
      const kept = knownEngineChat(id);
      // Its first turn can still wait here for the engine.
      if (kept && latest.current.side.activateConversation(id)) {
        prepare(kept);
        return;
      }
      const { detail } = await loadConversation(id).catch(() => ({ detail: null }));
      // The user left it while it loaded.
      if (latest.current.openId !== id) return;
      const chat = knownEngineChat(id);
      if (!detail || !chat) {
        setFailed(id);
        return;
      }
      latest.current.side.openConversation(id, hideKickoffs(detail.messages), {
        savedAt: detail.updatedAt,
        keyPick: detail.keyPick,
        goal: detail.goal,
      });
      prepare(chat);
    },
    [prepare],
  );

  const open = React.useCallback(
    (id: string | null) => {
      const before = latest.current.openId;
      if (before === id) return;
      if (before) leave(before);
      latest.current.openId = id;
      setOpenId(id);
      setFailed(null);
      if (id) void load(id);
      else latest.current.side.newSession();
    },
    [leave, load],
  );

  const create = React.useCallback(async (): Promise<boolean> => {
    let chat: ChatSummary;
    try {
      chat = await startSideChat(chatId);
    } catch (error) {
      toast.error(
        msg(
          error instanceof EngineError && error.code === "refused"
            ? "side_chats.create_refused"
            : "side_chats.create_failed",
        ),
      );
      return false;
    }
    const before = latest.current.openId;
    if (before) leave(before);
    latest.current.openId = chat.id;
    setOpenId(chat.id);
    setFailed(null);
    latest.current.side.openConversation(chat.id, []);
    prepare(chat);
    return true;
  }, [chatId, leave, prepare]);

  const question = useAsked();
  React.useEffect(() => {
    if (question?.chatId !== chatId) return;
    setAsked(null);
    void create().then((ok) => {
      if (ok) latest.current.side.send(question.text);
    });
  }, [question, chatId, create]);

  // A side chat with no message goes away when the user opens another main chat.
  React.useEffect(
    () => () => {
      if (latest.current.openId) leave(latest.current.openId);
    },
    [leave],
  );

  const setInteractionMode = side.setInteractionMode;
  React.useEffect(() => {
    if (live) setInteractionMode(interactionMode);
  }, [live, interactionMode, setInteractionMode]);

  const accounts = useChatCliAccounts({
    chat: openId,
    picks: side.cliAccounts,
    folder,
    turn: side.status,
    onPick: side.setCliAccount,
  });
  const { provider, account, failed: accountsFailed } = useChatCliAccount({
    accounts,
    model: live ? side.model : null,
    picks: side.cliAccounts,
  });
  const menu: ReturnType<SideChatsProps["modelMenu"]> = {
    ...modelMenu,
    fast: side.fastMode,
    onFastChange: side.setFastMode,
    ultrafast: side.ultrafastMode,
    onUltrafastChange: side.setUltrafastMode,
    accounts:
      provider && (account || accountsFailed)
        ? {
            rows: (account?.rows ?? []).map((row, _, all) => ({ ...row, name: cliAccountName(row, all) })),
            current: account?.current?.id ?? null,
            note: !account
              ? msg("cli_accounts.load_failed")
              : account.unreadable
                ? msg("cli_accounts.menu.unreadable")
                : !account.current
                  ? msg("cli_accounts.menu.removed")
                  : account.switches
                    ? msg("cli_accounts.menu.switch", {
                        cli: runCliLabel(provider),
                        name: cliAccountName(account.current, account.rows),
                      })
                    : null,
            onRetry: account ? undefined : accounts.reload,
            onPick: (id) => side.setCliAccount(provider, id),
            onManage: () => onManageAccounts(provider),
          }
        : undefined,
  };

  const request = live ? (side.pendingInputs[0] ?? side.lateInputs[0] ?? null) : null;
  const late = request !== null && side.lateInputs.includes(request);
  const [answers, setAnswers] = React.useState<Record<string, { answers: AskAnswer[]; step: number }>>({});
  const state = request ? answers[request.requestId] : undefined;
  const step = state?.step ?? 0;
  const files = useInputFiles(request, step, !late);
  const submitAnswers = (given: AskAnswer[]) => {
    if (!request) return;
    const { requestId, questions } = request;
    if (files.blockedStep >= 0) {
      setAnswers((all) => ({ ...all, [requestId]: { answers: given, step: files.blockedStep } }));
      return;
    }
    void side
      .answerInput(requestId, userInputAnswers(questions, given), files.attachments)
      .then((done) => done && files.discard());
  };

  const toolNames = useToolNames(live ? side.messages : undefined, live ? openId : null);
  const working = side.status === "streaming";
  const chats = rows.map((chat): SideChat => {
    const shown = live && chat.id === openId;
    const messages = shown ? side.messages : NO_MESSAGES;
    const own = picks[chat.id] ?? (chat.started ? menuPick(chat.model) : mainPick);
    const asks = side.pendingApprovals.length + side.pendingInputs.length > 0;
    const waiting = shown && working ? asks : chat.status === "waiting" || chat.needsAnswer;
    const failedTurn = shown && side.error ? true : chat.status === "failed";
    const begun = chat.started || messages.length > 0;
    return {
      id: chat.id,
      name: chat.started ? chat.title : null,
      state: !begun
        ? null
        : (shown && working) || waiting || isBusy(chat)
          ? "running"
          : failedTurn
            ? "failed"
            : "done",
      waiting,
      elapsedMs: messages.findLast((each) => each.role === "assistant")?.stats?.durationMs ?? null,
      messages,
      load: shown ? "ready" : failed === chat.id ? "failed" : "loading",
      error: (shown && side.error) || undefined,
      model: shown ? side.model : own.model,
      effort: shown ? side.reasoningEffort : own.effort,
    };
  });

  const notePick = (id: string, change: Partial<MenuPick>) =>
    setPicks((all) => ({ ...all, [id]: { ...(all[id] ?? mainPick), ...change } }));

  return createPortal(
    <ChatSourceContext.Provider value="local">
      <MediaUrlContext.Provider value={resolveChatMediaUrl}>
        <SideChats
          chats={chats}
          openId={openId}
          onOpen={open}
          actions={{
            create: () => void create(),
            send: (_id, text) => void side.send(text),
            stop: (id) => {
              if (live && id === openId && working) side.stop();
              else
                void engineCall("turns", "stop", id).catch(() => toast.error(msg("side_chats.stop_failed")));
            },
            setModel: (id, model) => {
              side.setModel(model);
              notePick(id, { model });
            },
            setEffort: (id, effort) => {
              side.setReasoningEffort(effort);
              notePick(id, { effort });
            },
            addToChat: (id) =>
              void engineCall("threads", "mergeBack", id).then(
                () => toast.success(msg("side_chats.added")),
                (error: unknown) =>
                  toast.error(
                    msg(
                      error instanceof EngineError && error.code === "refused"
                        ? "side_chats.add_refused"
                        : "side_chats.add_failed",
                    ),
                  ),
              ),
            reload: (id) => void load(id),
          }}
          modelMenu={() => menu}
          formatElapsed={formatElapsed}
          transcript={{ ...transcript, toolNames }}
          loading={<ChatThreadSkeleton />}
          approvals={() =>
            (request || (live && side.pendingApprovals.length > 0)) && (
              <div className="shrink-0 space-y-2 px-3 pb-2">
                {request && (
                  <UserInputCard
                    key={request.requestId}
                    request={request}
                    late={late}
                    answers={state?.answers ?? emptyAnswers(request.questions.length)}
                    step={step}
                    files={files}
                    onChange={(given, at) =>
                      setAnswers((all) => ({ ...all, [request.requestId]: { answers: given, step: at } }))
                    }
                    onSubmit={submitAnswers}
                  />
                )}
                {side.pendingApprovals.map((each) => (
                  <ApprovalCard
                    key={each.id}
                    payload={each}
                    onResolve={(approved, choice) => side.confirmApproval(each.id, approved, choice)}
                    onCancel={() => side.cancelApproval(each.id)}
                  />
                ))}
              </div>
            )
          }
        />
      </MediaUrlContext.Provider>
    </ChatSourceContext.Provider>,
    element,
  );
}
