"use client";

import * as React from "react";
import { redirect, useRouter, useSearchParams } from "next/navigation";
import { useSession } from "next-auth/react";

import {
  AgentChatPage,
  isGeneralistAgentEnabled,
  readPaneTabs,
  useGeneralistPanelStateOptional,
  useWizardStateOptional,
} from "@/features/agent-panel";
import { openPaneTab } from "@/features/artifacts";
import { AgenticIde } from "@/features/submit/agentic-ide/AgenticIde";
import { useTaskRepoFiles } from "@/features/submit/components/v2/MetricStep";
import { ChatSetupProvider } from "@/features/submit/components/v2/UnifiedWizard";
import { useWizardV2 } from "@/features/submit/hooks/use-unified-wizard";
import { parseSourceKey } from "@/shared/lib/api-route";
import { sessionIdentity } from "@/shared/lib/session-identity";

// Before the session is known there is no setup: the Changes tab stays empty.
const NO_TEXTS: Readonly<Record<string, string>> = {};
const noWrite = () => undefined;

/** The chat's IDE over its setup draft: the Changes tab shows the draft's files and deletes. */
function ChatSetupIde({ chat }: { chat: React.ReactNode }) {
  const { state, setWorkspaceFile, patchWorkspace } = useWizardV2();
  const busy = useWizardStateOptional()?.agentBusy ?? false;
  const repo = useTaskRepoFiles(state.task.repo);
  const deleted = state.workspace.deleted;
  const restore = React.useCallback(
    (path: string) => {
      const left = (deleted ?? []).filter((other) => other !== path);
      patchWorkspace({ deleted: left.length ? left : undefined });
    },
    [deleted, patchWorkspace],
  );
  return (
    <AgenticIde
      chat={chat}
      texts={state.workspace.files}
      repo={repo}
      busy={busy}
      onWrite={setWorkspaceFile}
      deleted={deleted}
      onRestore={restore}
      defaultPaneOpen
    />
  );
}

/**
 * Hold one setup draft per chat above the pane. A chat switch mounts a new
 * setup; a blank chat that its first turn names keeps its setup. A
 * `?clone=<jobId>` link opens a new chat with that run's setup.
 */
function ChatSetupHost({ chat }: { chat: React.ReactNode }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { data: session, status } = useSession();
  const accountId = status === "loading" ? null : sessionIdentity(session) || null;
  const chatKey = useGeneralistPanelStateOptional()?.activeChatId ?? null;
  const source = chatKey ? parseSourceKey(chatKey) : null;
  const conversationId = source?.source === "local" ? source.id : null;

  // The clone goes to the first blank chat: the ?new=1 link below makes one.
  const [mount, setMount] = React.useState(() => {
    const clone = searchParams.get("clone");
    return {
      chatKey,
      n: 0,
      cloneId: chatKey === null ? clone : null,
      pending: chatKey === null ? null : clone,
    };
  });
  if (mount.chatKey !== chatKey) {
    // Read in render: the pane clears the adoption in its own effect, after this render.
    const adopted = mount.chatKey === null && chatKey !== null && readPaneTabs().adopted === chatKey;
    const takeClone = !adopted && chatKey === null && mount.pending !== null;
    setMount({
      chatKey,
      n: adopted ? mount.n : mount.n + 1,
      cloneId: adopted ? mount.cloneId : takeClone ? mount.pending : null,
      pending: takeClone ? null : mount.pending,
    });
  }

  const cloning = searchParams.has("clone");
  React.useEffect(() => {
    if (cloning) router.replace("/chat?new=1", { scroll: false });
  }, [cloning, router]);
  React.useEffect(() => {
    if (mount.cloneId) openPaneTab({ kind: "setup", ref: null, preview: false });
  }, [mount.cloneId, mount.n]);

  if (accountId === null)
    return <AgenticIde chat={chat} texts={NO_TEXTS} repo={null} busy={false} onWrite={noWrite} defaultPaneOpen />;
  return (
    // Keyed by account and mount, so no setup moves to another user or another chat.
    <ChatSetupProvider
      key={`${accountId}:${mount.n}`}
      accountId={accountId}
      conversationId={conversationId}
      cloneId={mount.cloneId}
    >
      <ChatSetupIde chat={chat} />
    </ChatSetupProvider>
  );
}

export default function ChatPage() {
  // With the flag off no panel portals into the dock, so /chat would be empty.
  if (!isGeneralistAgentEnabled()) redirect("/");
  return (
    <React.Suspense fallback={null}>
      <AgentChatPage layout={(chat) => <ChatSetupHost chat={chat} />} />
    </React.Suspense>
  );
}
