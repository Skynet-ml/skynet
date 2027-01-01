"use client";

import { useEffect, useRef, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  newChatHref,
  queueAgentPrompt,
  useGeneralistPanelStateOptional,
} from "@/features/agent-panel";
import { knownEngineChat } from "@/features/local-engine/chats";
import { providerOfEngineAccount } from "@/features/local-runtime";
import { helpPrompt, readHelpAttachments } from "../lib/attachments";
import { onOpenHelp } from "../lib/open-help";
import { sendFeedback, sendToMaker } from "../lib/send-feedback";
import type { HelpAttachment, HelpKind, SendState } from "../types";
import { HelpDialog } from "./HelpDialog";

const IDLE: SendState = { status: "idle" };

/** The one help dialog of the app. The menu and the search open it through `openHelp`. */
export function HelpHost() {
  const router = useRouter();
  const pathname = usePathname();
  const wantsNewChat = useSearchParams().get("new") === "1";
  const activeChatId = useGeneralistPanelStateOptional()?.activeChatId ?? null;
  const openChat = pathname === "/chat" ? activeChatId : null;
  const [opened, setOpened] = useState<{ kind: HelpKind; items: HelpAttachment[]; codexChat: string | null } | null>(null);
  const [send, setSend] = useState<SendState>(IDLE);
  const request = useRef<AbortController | null>(null);

  useEffect(() => {
    let current = 0;
    const off = onOpenHelp((kind) => {
      const mine = ++current;
      void readHelpAttachments(openChat, kind).then((items) => {
        if (mine !== current) return;
        setSend(IDLE);
        const account = openChat && knownEngineChat(openChat)?.model.account;
        setOpened({ kind, items, codexChat: account && providerOfEngineAccount(account) === "codex-cli" ? openChat : null });
      });
    });
    return () => {
      current = -1;
      off();
    };
  }, [openChat]);

  // The panel sends a queued prompt to the chat that is open, so the prompt
  // waits until the panel took the new-chat link.
  const waiting = useRef<{ prompt: string; linked: boolean } | null>(null);
  useEffect(() => {
    const next = waiting.current;
    if (!next || pathname !== "/chat") return;
    if (wantsNewChat) {
      next.linked = true;
    } else if (next.linked) {
      waiting.current = null;
      queueAgentPrompt(next.prompt);
    }
  }, [pathname, wantsNewChat]);

  const close = () => {
    request.current?.abort();
    setOpened(null);
  };

  const submit = (kind: HelpKind, message: string, ids: string[], toMaker: boolean) => {
    const items = (opened?.items ?? []).filter((item) => ids.includes(item.id));
    if (kind === "agent") {
      waiting.current = { prompt: helpPrompt(message, items), linked: false };
      close();
      router.push(newChatHref(null));
      return;
    }
    const mine = new AbortController();
    request.current = mine;
    setSend({ status: "sending" });
    const sent =
      toMaker && opened?.codexChat
        ? sendToMaker(opened.codexChat, message)
        : sendFeedback(message, items, mine.signal);
    void sent.then((result) => result && !mine.signal.aborted && setSend(result));
  };

  return (
    <HelpDialog
      kind={opened?.kind ?? null}
      attachments={opened?.items ?? []}
      send={send}
      canSendToMaker={Boolean(opened?.codexChat)}
      onOpenChange={(open) => !open && close()}
      onSubmit={submit}
    />
  );
}
