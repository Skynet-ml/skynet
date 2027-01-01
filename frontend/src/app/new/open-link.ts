import {
  LOCAL_OWNER,
  newChatHref,
  saveLinkedDraft,
  storedDraft,
  type ChatWorkspace,
} from "@/features/agent-panel";
import { EngineError, engineCall } from "@/features/local-engine";
import { markLinkedDraft, type LinkedPrompt, type LinkTarget, type PromptLinkError } from "@/features/prompt-links";
import { startPullChat } from "@/features/pull-requests";
import { draftStorage } from "@/shared/lib/composer-draft-storage";
import { chatHref } from "@/shared/ui/agent/file-mentions";

const codeOf = (error: unknown) => (error instanceof EngineError ? error.code : null);

/** Finds what a link opens. It only reads: the user still has to say yes. */
export async function findTarget({
  text,
  pull,
  chat,
}: LinkedPrompt): Promise<LinkTarget | PromptLinkError> {
  if (chat !== undefined) {
    try {
      const [found] = await engineCall<ReadonlyArray<{ title: string }>>("threads", "linkTitles", [chat]);
      return found ? { kind: "chat", text, id: chat, title: found.title } : "no_chat";
    } catch (error) {
      return codeOf(error) === "invalid" ? "no_chat" : "failed";
    }
  }
  if (!pull) return { kind: "new", text };
  let at: { folder: string };
  try {
    at = await engineCall<{ folder: string }>("pullReviews", "locate", pull.url);
  } catch (error) {
    if (codeOf(error) === "invalid") return "bad_pull";
    // No project on this computer reads the repository, so the draft names the pull request.
    if (codeOf(error) === "not_found")
      return { kind: "new", text: [text, pull.url].filter(Boolean).join("\n\n") };
    return "failed";
  }
  try {
    const chats = await engineCall<ReadonlyArray<{ id: string; title: string; archived: boolean }>>(
      "pullReviews",
      "chats",
      at,
    );
    const open = chats.find(({ archived }) => !archived);
    return open
      ? { kind: "chat", text, id: open.id, title: open.title }
      : { kind: "checkout", text: text || pull.url, folder: at.folder };
  } catch {
    return "failed";
  }
}

const chatOf = (target: LinkTarget) => (target.kind === "chat" ? target.id : null);

/** Whether the text of the link takes the place of a draft. */
export const losesDraft = (target: LinkTarget): boolean =>
  target.text !== "" && storedDraft(LOCAL_OWNER, draftStorage()!, chatOf(target)) !== null;

function workspaceOf({ repo, pull }: LinkedPrompt): ChatWorkspace | null {
  const repository = repo ?? /^https:\/\/github\.com\/([^/]+\/[^/]+)\//.exec(pull?.url ?? "")?.[1];
  return repository ? { provider: "github", repository, path: null } : null;
}

/** Fills the draft after the user said yes, and opens its chat. It never sends. */
export async function openTarget(prompt: LinkedPrompt, target: LinkTarget): Promise<void> {
  const storage = draftStorage()!;
  if (target.kind === "checkout") {
    const pull = { url: prompt.pull!.url, folder: target.folder };
    if (await startPullChat(pull, target.text, storedDraft(LOCAL_OWNER, storage))) markLinkedDraft();
    return;
  }
  const chat = chatOf(target);
  if (target.text) {
    saveLinkedDraft(LOCAL_OWNER, target.text, storage, chat);
    markLinkedDraft(prompt, chat);
  }
  // A full load, because the open panel does not read a draft that another page saved.
  window.location.replace(chat === null ? newChatHref(workspaceOf(prompt)) : chatHref(chat));
}
