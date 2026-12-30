"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import { toast } from "react-toastify";

import {
  ChatThreadSkeleton,
  forkSharedChat,
  getSharedChat,
  sharedChatMediaResolver,
  useToolNames,
  type SharedChat,
} from "@/features/agent-panel";
import { setApiAuthToken } from "@/shared/lib/api";
import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { ChatTranscript } from "@/shared/ui/agent/chat-transcript";
import { preloadMessageMarkdown } from "@/shared/ui/agent/lazy-message-markdown";
import { MediaUrlContext } from "@/shared/ui/agent/media-attachments";
import { GitFork } from "@/shared/ui/icons";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";

const noEdit = () => false;

/**
 * A chat that another user shared: read-only, with a Fork button that copies it
 * into the reader's own chats and opens the copy. An editor goes to the real chat. The route is login-gated, so
 * the reader is signed in when this mounts.
 */
export default function ChatSharePage() {
  const { token } = useParams<{ token: string }>();
  const router = useRouter();
  const { data: session, status } = useSession();
  const [chat, setChat] = useState<SharedChat | null>(null);
  const [failed, setFailed] = useState(false);
  const [answered, setAnswered] = useState(false);
  const wait = useWait({ key: "shared-chat", active: !answered, failed, skeletonFirst: true });
  const [forking, setForking] = useState(false);
  const toolNames = useToolNames(chat?.conversation.messages, chat?.conversation.id);
  const resolveMedia = useMemo(() => sharedChatMediaResolver(token), [token]);

  useEffect(() => {
    // Attach the bearer first: the root bridge may not have synced it yet.
    if (status === "loading") return;
    let cancelled = false;
    preloadMessageMarkdown();
    if (session?.backendAccessToken) setApiAuthToken(session.backendAccessToken);
    void getSharedChat(token).then((res) => {
      if (cancelled) return;
      setAnswered(true);
      if (!res) setFailed(true);
      // An editor (or the owner) continues the real chat, not a read-only copy of it.
      else if (res.role !== "viewer")
        router.replace(`/chat?chat=${encodeURIComponent(res.conversation.id)}`);
      else setChat(res);
    });
    return () => {
      cancelled = true;
    };
  }, [token, status, session?.backendAccessToken, router]);

  const fork = async () => {
    setForking(true);
    const forked = await forkSharedChat(token);
    if (!forked) {
      setForking(false);
      toast.error(msg("agent.fork.failed"));
      return;
    }
    router.push(`/chat?chat=${encodeURIComponent(forked.id)}`);
  };

  if (failed) {
    return (
      <div className="flex min-h-dvh flex-col items-center justify-center gap-3 px-6 text-center">
        <h1 className="text-2xl font-bold text-foreground">{msg("chat.share.not_found_title")}</h1>
        <p className="text-sm text-muted-foreground">{msg("chat.share.not_found_body")}</p>
        <Button asChild variant="outline" className="mt-2 min-h-[44px]">
          <Link href="/">{msg("not_found.back_dashboard")}</Link>
        </Button>
      </div>
    );
  }

  if (!chat) {
    return (
      <div className="flex h-dvh flex-col">
        <div
          aria-hidden="true"
          className="flex h-12 shrink-0 items-center gap-3 border-b border-border/40 px-4"
        >
          <div className="min-w-0 flex-1 space-y-1.5">
            <Bone className="h-3 w-48 max-w-full" />
            <Bone className="h-2.5 w-28" />
          </div>
          <Bone className="h-8 w-20" />
        </div>
        <div className="min-h-0 flex-1 overflow-hidden">
          <div className="mx-auto h-full w-full max-w-3xl px-4 py-6">
            <ChatThreadSkeleton wait={wait} />
          </div>
        </div>
      </div>
    );
  }

  const title =
    chat.conversation.title.trim() ||
    msg("auto.features.agent.panel.components.conversationdrawer.untitled");
  return (
    <div className="flex h-dvh flex-col">
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-border/40 px-4">
        <div className="min-w-0 flex-1">
          {/* As wide as its text, so a title in the other direction stays at the page's start edge. */}
          <h1
            className="w-fit max-w-full truncate text-[13px]! font-medium! text-foreground"
            dir="auto"
          >
            {title}
          </h1>
          <p className="truncate text-xs text-muted-foreground">
            {msg("chat.share.shared_by", { owner: chat.owner })}
          </p>
        </div>
        <Button type="button" size="sm" onClick={fork} disabled={forking}>
          {forking ? (
            <Spinner
              name="chat-fork-shared"
              className="size-3.5"
              idle={<GitFork className="size-3.5" aria-hidden="true" />}
            />
          ) : (
            <GitFork className="size-3.5" aria-hidden="true" />
          )}
          {msg("chat.share.fork")}
        </Button>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-3xl px-4 py-6">
          <MediaUrlContext.Provider value={resolveMedia}>
            <ChatTranscript
              toolNames={toolNames}
              messages={chat.conversation.messages}
              streaming={false}
              editAndResend={noEdit}
            />
          </MediaUrlContext.Provider>
        </div>
      </div>
    </div>
  );
}
