"use client";

import { type ComponentProps, useState } from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import {
  AGENT_STOP_CLASS,
  AgentChatHeader,
  AgentChatRow,
} from "@/shared/ui/agent/agent-chat-frame";
import { AgentThread } from "@/shared/ui/agent/agent-thread";
import { ChatErrorBanner } from "@/shared/ui/agent/chat-error-banner";
import { ChatTranscript } from "@/shared/ui/agent/chat-transcript";
import { Composer } from "@/shared/ui/agent/composer";
import { ComposerModelMenu } from "@/shared/ui/agent/composer-model-menu";
import { EmptyState } from "@/shared/ui/empty-state";
import { ArrowSquareOut, ArrowUUpLeft, ChatsCircle, Plus } from "@/shared/ui/icons";
import { ListDetail } from "@/shared/ui/list-detail";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import type { SideChat, SideChatActions } from "../types";

type TranscriptParts = Pick<
  ComponentProps<typeof ChatTranscript>,
  "toolNames" | "renderToolCall" | "isStepCall" | "stepKind" | "stepLabel"
>;

/** All that the main chat gives its model menu, except the pick itself. */
type ModelMenu = Omit<
  ComponentProps<typeof ComposerModelMenu>,
  "value" | "onChange" | "effort" | "onEffortChange"
>;

export interface SideChatsProps {
  chats: SideChat[];
  /** The open side chat, or null for the list. */
  openId: string | null;
  onOpen: (id: string | null, alternate?: boolean) => void;
  /** A text for the message box of one side chat. Each new object goes in once. */
  seed?: { id: string; text: string } | null;
  actions: SideChatActions;
  /** The browser may only read the chats: nothing here sends, stops or changes. */
  readOnly?: boolean;
  /** The model menu of the main chat for a side chat: every CLI, account and key. */
  modelMenu: (chat: SideChat) => ModelMenu;
  formatElapsed: (ms: number) => string;
  /** How the main chat draws tool calls. */
  transcript: TranscriptParts;
  /** The skeleton of a chat that loads. */
  loading: React.ReactNode;
  /** The approval and question cards of a side chat, as the main chat draws them. */
  approvals?: (chat: SideChat) => React.ReactNode;
}

/** The side chats of a chat: the subagent list and view, with a message box. */
export function SideChats({ chats, openId, onOpen, seed = null, ...rest }: SideChatsProps) {
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [seeded, setSeeded] = useState<SideChatsProps["seed"]>(null);
  if (seed !== seeded) {
    setSeeded(seed);
    if (seed) setDrafts((all) => ({ ...all, [seed.id]: seed.text }));
  }
  const open = chats.find((chat) => chat.id === openId);
  return (
    <ListDetail id={open?.id ?? null}>
      {open ? (
        <SideChatView
          key={open.id}
          chat={open}
          draft={drafts[open.id] ?? ""}
          onDraft={(draft) => setDrafts((all) => ({ ...all, [open.id]: draft }))}
          onBack={() => onOpen(null)}
          {...rest}
        />
      ) : (
        <SideChatList chats={chats} onOpen={onOpen} {...rest} />
      )}
    </ListDetail>
  );
}

function IconAction({
  label,
  onClick,
  children,
}: {
  label: string;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        aria-label={label}
        onClick={onClick}
        className={AGENT_STOP_CLASS}
      >
        {children}
      </Button>
    </TooltipButton>
  );
}

function SideChatList({
  chats,
  onOpen,
  actions,
  modelMenu,
  formatElapsed,
  readOnly,
}: Pick<SideChatsProps, "chats" | "onOpen" | "actions" | "modelMenu" | "formatElapsed" | "readOnly">) {
  if (!chats.length)
    return (
      <div className="flex min-h-0 flex-1 items-center justify-center p-3">
        <EmptyState
          icon={ChatsCircle}
          variant="compact"
          title={msg("side_chats.empty_title")}
          description={msg("side_chats.empty_body")}
          action={readOnly ? undefined : { label: msg("side_chats.new"), onClick: actions.create }}
        />
      </div>
    );
  const running = chats.filter((chat) => chat.state === "running").length;
  return (
    <div data-list-scroll className="flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto p-3">
      <div className="flex items-center justify-between gap-2 px-2 text-xs text-muted-foreground">
        <span className="font-medium">
          {running > 0 && formatMsg("agent.background.running_count", { count: running })}
        </span>
        {!readOnly && (
          <IconAction label={msg("side_chats.new")} onClick={actions.create}>
            <Plus className="size-3.5" aria-hidden="true" />
          </IconAction>
        )}
      </div>
      <ul className="flex flex-col">
        {chats.map((chat) => {
          const name = chat.name ?? msg("side_chats.new");
          const { allModels, models } = modelMenu(chat);
          return (
            <AgentChatRow
              key={chat.id}
              id={chat.id}
              name={name}
              icon={
                <span className="inline-flex shrink-0 text-muted-foreground">
                  <ChatsCircle className="size-3.5" aria-hidden="true" />
                </span>
              }
              state={chat.state}
              waiting={chat.waiting}
              elapsed={chat.elapsedMs}
              format={formatElapsed}
              detail={chat.detail}
              // The chip shows a given name only for a model that comes from the parent chat.
              model={{ modelId: null, effort: null }}
              fallback={{
                modelId: chat.model,
                effort: chat.effort,
                name: (allModels ?? models)?.find((model) => model.value === chat.model)?.label,
              }}
              openLabel={`${msg("side_chats.open")}: ${name}`}
              onOpen={() => onOpen(chat.id)}
              onOpenAlternate={() => onOpen(chat.id, true)}
              onStop={readOnly ? undefined : () => actions.stop(chat.id)}
            />
          );
        })}
      </ul>
    </div>
  );
}

function SideChatView({
  chat,
  draft,
  onDraft,
  onBack,
  actions,
  modelMenu,
  formatElapsed,
  transcript,
  loading,
  approvals,
  readOnly = false,
}: Omit<SideChatsProps, "chats" | "openId" | "onOpen"> & {
  chat: SideChat;
  draft: string;
  onDraft: (draft: string) => void;
  onBack: () => void;
}) {
  const { id, messages } = chat;
  const running = chat.state === "running";
  const last = messages.at(-1);
  const submit = () => {
    if (!draft.trim()) return;
    actions.send(id, draft.trim());
    onDraft("");
  };
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <AgentChatHeader
        name={chat.name ?? msg("side_chats.new")}
        state={chat.state}
        waiting={chat.waiting}
        elapsed={chat.elapsedMs}
        format={formatElapsed}
        backLabel={msg("side_chats.back")}
        onBack={onBack}
        actions={
          <>
            {/* Only a finished reply can go to the main chat. */}
            {!readOnly && !running && !chat.agent && last?.role === "assistant" && chat.load === "ready" && (
              <IconAction
                label={msg("side_chats.add_to_chat")}
                onClick={() => actions.addToChat(id)}
              >
                <ArrowUUpLeft className="size-3.5 rtl:-scale-x-100" aria-hidden="true" />
              </IconAction>
            )}
            {/* A chat with no message goes away when it closes here. */}
            {actions.openInMain && messages.length > 0 && (
              <IconAction
                label={msg("side_chats.open_in_main")}
                onClick={() => actions.openInMain?.(id)}
              >
                <ArrowSquareOut className="size-3.5" aria-hidden="true" />
              </IconAction>
            )}
          </>
        }
      />
      {chat.load === "ready" ? (
        <AgentThread
          className="overscroll-contain"
          streaming={running}
          isEmpty={messages.length === 0}
          emptyState={
            <EmptyState
              icon={ChatsCircle}
              variant="compact"
              title={msg("side_chats.start_title")}
              description={msg("side_chats.start_body")}
            />
          }
          scrollDeps={[
            messages.length,
            last?.content,
            last?.toolCalls?.length,
            last?.thinkingSegments?.at(-1)?.reasoning,
            chat.error,
          ]}
        >
          <ChatTranscript
            {...transcript}
            messages={messages}
            streaming={running}
            editAndResend={() => false}
            editable={false}
            animatePairs
            trailing={chat.error && <ChatErrorBanner message={chat.error} />}
          />
        </AgentThread>
      ) : (
        <div className="min-h-0 flex-1 overflow-hidden px-3 py-4">
          {chat.load === "loading" ? (
            loading
          ) : (
            <ChatErrorBanner
              message={msg("side_chats.load_failed")}
              retryLabel={msg("notifications.retry")}
              onRetry={() => actions.reload(id)}
            />
          )}
        </div>
      )}
      {approvals?.(chat)}
      <Composer
        focusKey={1}
        value={draft}
        onChange={onDraft}
        onSubmit={submit}
        onStop={readOnly ? undefined : () => actions.stop(id)}
        placeholder={msg(readOnly ? "phone_access.read_only.chat" : "side_chats.placeholder")}
        disabled={readOnly || chat.load !== "ready"}
        streaming={running}
        attachments={false}
        dictation={false}
        barEnd={
          !readOnly && (
            <ComposerModelMenu
              {...modelMenu(chat)}
              value={chat.model}
              onChange={(model) => actions.setModel(id, model)}
              effort={chat.effort}
              onEffortChange={(effort) => actions.setEffort(id, effort)}
            />
          )
        }
      />
    </div>
  );
}
