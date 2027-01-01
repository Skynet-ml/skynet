/** What the guest page knows: the link, the live chat and the messages of the guest. No DOM here. */
import {
  GUEST_MESSAGE_MAX_ATTACHMENTS, GUEST_MESSAGE_MAX_ATTACHMENT_BYTES, GUEST_SHARE_PARAM, applyThreadHistoryPage, applyThreadStreamItem,
  imageMimeType, initialThreadStreamState, type GuestShareView, type GuestStreamEvent, type OrchestrationV2ThreadHistoryPage,
  type OrchestrationV2TurnItem, type ThreadGuestMessage, type ThreadStreamState,
} from "./t3.ts";

/** The secret part of the link is in the hash, so it never goes to a server log. `shareId` names the link after that part is gone. */
export function readEntry(url: URL): { credential: string | null; shareId: string | null } {
  let credential = "";
  try {
    credential = decodeURIComponent(url.hash.slice(1)).trim();
  } catch {
    return { credential: null, shareId: null };
  }
  if (!credential) return { credential: null, shareId: url.searchParams.get(GUEST_SHARE_PARAM) };
  const [shareId, signature] = credential.split(".");
  return shareId && signature ? { credential, shareId } : { credential: null, shareId: null };
}

export interface GuestState extends ThreadStreamState {
  readonly view: GuestShareView | null;
  readonly ended: boolean;
  /** Messages of the guest that the page saw waiting and that are not in the chat yet. */
  readonly awaiting: ReadonlySet<string>;
}

export const initialGuestState: GuestState = { ...initialThreadStreamState, view: null, ended: false, awaiting: new Set() };

const guestMessageId = (item: OrchestrationV2TurnItem): string | undefined =>
  item.type === "user_message" ? item.context?.guest?.guestMessageId : undefined;

/** After each change: a message waits from the moment the page sees it until its row is in the chat. */
function withAwaiting(state: GuestState): GuestState {
  const awaiting = new Set(state.awaiting);
  for (const message of state.view?.messages ?? []) if (message.status === "pending") awaiting.add(message.id);
  // A page that opens while a sent message is in the queue learns of it only from the run.
  const queued = new Set(state.projection?.runs.filter((run) => run.status === "queued").map((run) => run.id));
  for (const message of state.projection?.messages ?? []) {
    const id = message.context?.guest?.guestMessageId;
    if (id && message.runId !== null && queued.has(message.runId)) awaiting.add(id);
  }
  for (const { item } of state.projection?.visibleTurnItems ?? []) awaiting.delete(guestMessageId(item) ?? "");
  return { ...state, awaiting };
}

export function applyEvent(state: GuestState, event: GuestStreamEvent): GuestState {
  if (event.type === "ended") return { ...state, ended: true };
  if (event.type === "view") {
    // Another link took the place of this one.
    if (state.view && state.view.shareId !== event.view.shareId) return { ...state, ended: true };
    return withAwaiting({ ...state, view: event.view });
  }
  const next = applyThreadStreamItem(state, event.item);
  return next === state ? state : withAwaiting({ ...state, ...next });
}

export function applyHistory(state: GuestState, cursor: string, page: OrchestrationV2ThreadHistoryPage): GuestState {
  const next = applyThreadHistoryPage(state, cursor, page);
  return next === state ? state : withAwaiting({ ...state, ...next });
}

/** The guest's messages that have no row in the chat, the oldest first. An old message outside the loaded rows is not one of them. */
export function messagesOutsideChat(state: GuestState): ReadonlyArray<ThreadGuestMessage> {
  return (state.view?.messages ?? [])
    .filter((message) => state.awaiting.has(message.id))
    .sort((a, b) => a.submittedAt.localeCompare(b.submittedAt));
}

/** The reason that T3 would refuse these files for, or null. */
export function filesProblem(files: ReadonlyArray<Pick<File, "type" | "size">>): "too_many_files" | "too_large" | "unsupported_file" | null {
  if (files.length > GUEST_MESSAGE_MAX_ATTACHMENTS) return "too_many_files";
  if (files.reduce((total, file) => total + file.size, 0) > GUEST_MESSAGE_MAX_ATTACHMENT_BYTES) return "too_large";
  const unsupported = (file: Pick<File, "type" | "size">) =>
    file.size === 0 || (file.type.toLowerCase().startsWith("image/") && imageMimeType({ name: "", mimeType: file.type }) === null);
  return files.some(unsupported) ? "unsupported_file" : null;
}
