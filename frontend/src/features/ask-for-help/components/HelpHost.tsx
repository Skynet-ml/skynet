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
import { msg } from "@/shared/lib/messages";
import { engineHelpPrompt, helpPrompt, readHelpAttachments } from "../lib/attachments";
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
    const mine = new AbortController();
    request.current = mine;
    setSend({ status: "sending" });
    if (kind === "agent") {
      void engineHelpPrompt().then(
        (first) => {
          // The user closed the dialog while the engine wrote its files.
          if (mine.signal.aborted) return;
          waiting.current = { prompt: helpPrompt(message, items, first), linked: false };
          close();
          router.push(newChatHref(null));
        },
        () => !mine.signal.aborted && setSend({ status: "failed", reason: msg("ask_for_help.agent_failed") }),
      );
      return;
    }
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
