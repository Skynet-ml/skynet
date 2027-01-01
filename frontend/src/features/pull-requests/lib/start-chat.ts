import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { draftStorage } from "@/shared/lib/composer-draft-storage";
import { text } from "../text";

let busy = false;

/**
 * Opens a new chat in a worktree of the pull request's branch, with `prompt` as its draft. It sends nothing.
 * False when no chat opened; the user sees why.
 *
 * Args:
 *   replaces: the stored draft that the user agreed to lose. Any other draft stays, and no chat opens.
 */
export async function startPullChat(
  pull: { url: string; folder: string },
  prompt: string,
  replaces: string | null = null,
): Promise<boolean> {
  if (busy) return false;
  busy = true;
  const waits = toast.info(text("preparing"), { autoClose: false });
  try {
    // The agent panel mounts the pull request pane, so a static import here would make a circle.
    const { LOCAL_OWNER, newChatHref, saveLinkedDraft, storedDraft } = await import(
      "@/features/agent-panel"
    );
    const storage = draftStorage();
    const kept = () => {
      const stored = storage && storedDraft(LOCAL_OWNER, storage);
      return stored !== null && stored !== replaces;
    };
    if (!storage || kept()) {
      toast.info(text("draft_waits"));
      return false;
    }
    const { branch, worktreePath } = await engineCall<{
      branch: string;
      worktreePath: string | null;
    }>("pullRequests", "prepare", {
      folder: pull.folder,
      reference: pull.url,
      workspace: "new-worktree",
    });
    // The user can write in the new chat of another window while the worktree is made.
    if (kept()) {
      toast.info(text("draft_waits"));
      return false;
    }
    saveLinkedDraft(LOCAL_OWNER, prompt, storage);
    // A full load, because the open panel does not read a draft that another page saved.
    window.location.assign(
      newChatHref({
        provider: "local",
        repository: null,
        path: pull.folder,
        ...(worktreePath && { envMode: "worktree", worktreePath, worktreeBranch: branch }),
      }),
    );
    return true;
  } catch {
    toast.error(text("chat_failed"));
    return false;
  } finally {
    busy = false;
    toast.dismiss(waits);
  }
}
