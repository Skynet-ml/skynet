import { draftStorage } from "@/shared/lib/composer-draft-storage";

/**
 * Opens a new chat in the project of the issue, with the issue as its draft. It sends nothing.
 * False when a draft waits there already: it stays as it is.
 */
export async function startIssueChat(
  issue: { title: string; url: string },
  folder: string,
): Promise<boolean> {
  // The agent panel mounts the issue pane, so a static import here would make a circle.
  const { LOCAL_OWNER, hasNewChatDraft, newChatHref, saveLinkedDraft } = await import(
    "@/features/agent-panel"
  );
  const storage = draftStorage();
  if (!storage || hasNewChatDraft(LOCAL_OWNER, storage)) return false;
  saveLinkedDraft(LOCAL_OWNER, `${issue.title}\n${issue.url}`, storage);
  // A full load, because the open panel does not read a draft that another page saved.
  window.location.assign(newChatHref({ provider: "local", repository: null, path: folder }));
  return true;
}
