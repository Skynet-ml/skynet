"use client";

import * as React from "react";
import { redirect, useRouter, useSearchParams } from "next/navigation";
import { useSession } from "next-auth/react";

import {
  AgentChatPage,
  ChatPaneSkeleton,
  isGeneralistAgentEnabled,
  readPaneTabs,
  useGeneralistPanelStateOptional,
  useWizardStateOptional,
} from "@/features/agent-panel";
import { openPaneTab } from "@/features/artifacts";
import { AgenticIde } from "@/features/submit/agentic-ide/AgenticIde";
import {
  ChatSetupProvider,
  draftReadOnly,
  repoIssue,
  useTaskRepoFiles,
  useWizardV2Shell,
} from "@/features/submit";
import { parseSourceKey } from "@/shared/lib/api-route";
import { sessionIdentity } from "@/shared/lib/session-identity";

// Before the session is known there is no setup: the Files tab stays empty.
const NO_TEXTS: Readonly<Record<string, string>> = {};
const noWrite = () => undefined;
// The browser copy of a setup before SKY-1148 (per-chat server drafts); nothing reads it now.
const OLD_DRAFT_KEY = "skynet.wizard.draft.v1";

/**
 * The chat's IDE over its setup draft: the Files tab shows the repository, the
 * draft's files and deletes. Its edits wait, as the form's do, while the draft cannot save.
 */
function ChatSetupIde({ chat, account }: { chat: React.ReactNode; account: string }) {
  const { state, setWorkspaceFile, patchWorkspace, draft } = useWizardV2Shell();
  const busy = useWizardStateOptional()?.agentBusy ?? false;
  // Before the setup names a repository, the Files tab lists the chat's own workspace.
  const chatWorkspace = useGeneralistPanelStateOptional()?.chatWorkspace ?? null;
  const repo = useTaskRepoFiles(state.task.repo, chatWorkspace);
  // A chat with no setup shows its folder itself; a setup's draft keeps the review.
  const ownFolder =
    chatWorkspace?.provider === "local" &&
    repoIssue(state.task.repo) !== null &&
    Object.keys(state.workspace.files).length === 0 &&
    !state.workspace.deleted?.length;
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
      browseLocal={ownFolder}
      busy={busy}
      loading={draft.syncing}
      readOnly={draftReadOnly(draft)}
      onWrite={setWorkspaceFile}
      deleted={deleted}
      onRestore={restore}
      account={account}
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
    const adopted =
      mount.chatKey === null && chatKey !== null && readPaneTabs().adopted === chatKey;
    const takeClone = !adopted && chatKey === null && mount.pending !== null;
    setMount({
      chatKey,
      n: adopted ? mount.n : mount.n + 1,
      cloneId: adopted ? mount.cloneId : takeClone ? mount.pending : null,
      pending: takeClone ? null : mount.pending,
    });
  }

  React.useEffect(() => {
    try {
      window.localStorage.removeItem(OLD_DRAFT_KEY);
    } catch {}
  }, []);

  const cloning = searchParams.has("clone");
  React.useEffect(() => {
    if (cloning) router.replace("/chat?new=1", { scroll: false });
  }, [cloning, router]);
  React.useEffect(() => {
    if (mount.cloneId) openPaneTab({ kind: "setup", ref: null, preview: false });
  }, [mount.cloneId, mount.n]);

  if (accountId === null)
    return (
      <AgenticIde
        chat={chat}
        texts={NO_TEXTS}
        repo={null}
        busy={false}
        loading
        onWrite={noWrite}
      />
    );
  return (
    // Keyed by account and mount, so no setup moves to another user or another chat.
    <ChatSetupProvider
      key={`${accountId}:${mount.n}`}
      accountId={accountId}
      conversationId={conversationId}
      cloneId={mount.cloneId}
    >
      <ChatSetupIde chat={chat} account={accountId} />
    </ChatSetupProvider>
  );
}

export default function ChatPage() {
  // With the flag off no panel portals into the dock, so /chat would be empty.
  if (!isGeneralistAgentEnabled()) redirect("/");
  return (
    <React.Suspense
      fallback={
        // The box of AgentChatPage, so the chat does not move when it arrives.
        <div className="h-[calc(100dvh-var(--header-height)-var(--tabbar-height,0px))]">
          <ChatPaneSkeleton />
        </div>
      }
    >
      <AgentChatPage layout={(chat) => <ChatSetupHost chat={chat} />} />
    </React.Suspense>
  );
}
