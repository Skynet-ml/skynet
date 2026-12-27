// The shared chats that the user opened as a guest. A turn there never loads the
// guest's own skills, so the "@" menu lists none (SKY-1404).

const guestChats = new Set<string>();
const listeners = new Set<() => void>();

/** Note from a chat's load whether the reader owns it; an older server does not say. */
export function noteGuestChat(chatKey: string, owned: unknown): void {
  if (owned !== false || guestChats.has(chatKey)) return;
  guestChats.add(chatKey);
  for (const listener of listeners) listener();
}

export function isGuestChat(chatKey: string | null): boolean {
  return chatKey !== null && guestChats.has(chatKey);
}

/** Call `listener` after a load finds another guest chat; the return value stops it. */
export function watchGuestChats(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
