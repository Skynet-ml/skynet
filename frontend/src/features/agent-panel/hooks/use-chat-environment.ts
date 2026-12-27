import * as React from "react";

import type { ConversationStoreState } from "./use-conversation-store";

interface ChatEnvironmentArgs {
  conversations: ConversationStoreState["conversations"];
  save: ConversationStoreState["setEnvironment"];
}

/**
 * Keep the environment of the chat on view (SKY-1406).
 *
 * A new chat holds its choice here until its first turn creates the chat with it.
 *
 * Args:
 *   conversations: The loaded chat rows; a row that knows its environment wins.
 *   save: Save another environment for a chat; answers whether that worked.
 *
 * Returns:
 *   The new chat's choice, and the functions the panel calls as the chat changes.
 */
export function useChatEnvironment({ conversations, save }: ChatEnvironmentArgs) {
  const [draft, setDraft] = React.useState<string | null>(null);
  const draftRef = React.useRef(draft);
  React.useEffect(() => {
    draftRef.current = draft;
  }, [draft]);
  // The environment of a chat whose row does not have it yet: a new chat, or one opened by link.
  const [known, setKnown] = React.useState<{ id: string; environment: string | null } | null>(null);

  const adopt = React.useCallback((id: string) => {
    if (!draftRef.current) return;
    setKnown({ id, environment: draftRef.current });
    setDraft(null);
  }, []);
  const remember = React.useCallback(
    (id: string, environment: string | null) => setKnown({ id, environment }),
    [],
  );
  const reset = React.useCallback(() => setDraft(null), []);

  const of = (id: string | null): string | null => {
    if (id === null) return draft;
    const row = conversations.find((chat) => chat.id === id)?.environmentId;
    if (row !== undefined) return row;
    return known?.id === id ? known.environment : null;
  };
  const change = (id: string | null, environment: string | null) => {
    if (id === null) {
      setDraft(environment);
      return;
    }
    const before = of(id);
    setKnown({ id, environment });
    void save(id, environment).then((ok) => {
      if (!ok) setKnown({ id, environment: before });
    });
  };
  return { draft, of, change, adopt, remember, reset };
}
