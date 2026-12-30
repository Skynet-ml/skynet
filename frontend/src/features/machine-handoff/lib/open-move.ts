const OPEN_MOVE_EVENT = "skynet:move-chat";

/** Open the move dialog of a chat from its menu. MoveChatHost answers. */
export function openMove(chatId: string): void {
  window.dispatchEvent(new CustomEvent<string>(OPEN_MOVE_EVENT, { detail: chatId }));
}

/** Run `open` at each {@link openMove} call. Returns the function that stops it. */
export function onOpenMove(open: (chatId: string) => void): () => void {
  const listen = (event: Event) => open((event as CustomEvent<string>).detail);
  window.addEventListener(OPEN_MOVE_EVENT, listen);
  return () => window.removeEventListener(OPEN_MOVE_EVENT, listen);
}
