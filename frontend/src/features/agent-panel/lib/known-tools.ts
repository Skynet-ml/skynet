// Each name that a chat's text can use, with the full name of its tool. Every chat has its own
// record: a tool that only another chat had is plain text here. The names come from the tool
// lists that the agents send, so a new connector or CLI needs no change here.
const NONE: ReadonlyMap<string, string> = new Map();
const chats = new Map<string, ReadonlyMap<string, string>>();
const listeners = new Set<() => void>();

/** The tools that the agents of a chat said they have. The map changes only when a new tool comes. */
export function knownTools(chatId: string | null): ReadonlyMap<string, string> {
  return (chatId !== null && chats.get(chatId)) || NONE;
}

/** Call `listener` after each change of a chat's `knownTools`. */
export function subscribeKnownTools(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Add tools that an agent of a chat has. */
export function noteTools(chatId: string, names: Iterable<string>): void {
  const known = knownTools(chatId);
  const next = withTools(known, names);
  if (next === known) return;
  chats.set(chatId, next);
  for (const listener of listeners) listener();
}

/** `known` with more tools; `known` itself when it has them all. */
export function withTools(
  known: ReadonlyMap<string, string>,
  names: Iterable<string>,
): ReadonlyMap<string, string> {
  const next = new Map(known);
  let added = false;
  for (const name of names) {
    if (!name) continue;
    if (next.get(name) !== name) {
      next.set(name, name);
      added = true;
    }
    // Text often names a connector's tool without its connector. One plain word ("search") is
    // too common for that, so it needs the full name.
    const cut = name.lastIndexOf("__");
    const bare = name.slice(cut + 2);
    if (cut > 0 && /[_-]|[a-z][A-Z]/.test(bare) && !next.has(bare)) {
      next.set(bare, name);
      added = true;
    }
  }
  return added ? next : known;
}
