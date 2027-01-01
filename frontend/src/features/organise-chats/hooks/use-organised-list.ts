import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { groupConversationsByRecency, type ChatListShape } from "@/features/agent-panel";
import { engineHasChats, knownEngineChats, onEngineChats } from "@/features/local-engine/chats";
import type { ChatSummary } from "@/features/local-engine/types";
import { readCollapsedGroups, toggleCollapsedGroup } from "@/features/sidebar";
import { webPicked } from "@/shared/lib/api";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { hiddenChatIds } from "../hidden-chats";
import { isOpen, sectionsOf, sortChats } from "../list-view";
import { organiseInEngine } from "../organise-engine";
import { readListView, writeListView } from "../stored-view";
import { DEFAULT_LIST_VIEW, type ConversationSummary, type ListView, type OrganisedChat } from "../types";
import { useWorkingShelf } from "../working-shelf";
import { useChatListSettings } from "./use-chat-list-settings";

const TOGGLED_KEY = "app.sidebar.chats.organised_toggled";
const NO_CHATS: readonly ChatSummary[] = [];
const NO_KEYS: ReadonlySet<string> = new Set();
/** The longest wait that a browser timer takes. */
const LONGEST_TIMER_MS = 2 ** 31 - 1;

const names = (values: Iterable<string>) => [...new Set(values)].sort((a, b) => a.localeCompare(b));

/**
 * The app's chats with the engine's facts that organise them, and the view of the list.
 * `on` is false in the web app, with the web side picked, and while the engine is off:
 * the app's own list shows then.
 */
export function useOrganisedList({
  active,
  rows,
  order,
  busy,
  waiting,
  unread,
  placeOf,
}: {
  active: boolean;
  /** The chats that the filters leave. */
  rows: readonly ConversationSummary[];
  order: readonly string[];
  busy: ReadonlySet<string>;
  waiting: ReadonlySet<string>;
  unread: ReadonlySet<string>;
  placeOf: (row: ConversationSummary) => OrganisedChat["place"];
}) {
  const engineOn = useSyncExternalStore(onEngineChats, engineHasChats, () => false);
  const known = useSyncExternalStore(onEngineChats, knownEngineChats, () => NO_CHATS);
  const on = isLocalMode() && !webPicked() && engineOn;
  const { settings } = useChatListSettings(on && active);
  const shelf = useWorkingShelf();
  const hiddenIds = useMemo(() => hiddenChatIds(on ? known : NO_CHATS, settings), [on, known, settings]);

  // The stored view loads after the first paint, so server and client markup match.
  const [view, setView] = useState<ListView>(DEFAULT_LIST_VIEW);
  const [toggled, setToggled] = useState<ReadonlySet<string>>(NO_KEYS);
  useEffect(() => {
    setView(readListView());
    setToggled(readCollapsedGroups(TOGGLED_KEY));
  }, []);
  const changeView = useCallback((next: ListView) => {
    setView(next);
    writeListView(next);
  }, []);
  const toggle = useCallback(
    (key: string) => setToggled((keys) => toggleCollapsedGroup(TOGGLED_KEY, keys, key)),
    [],
  );

  // The engine sends no new list when a snooze ends, so the list looks again at that time.
  const [now, setNow] = useState(0);
  useEffect(() => setNow(Date.now()), [known]);
  useEffect(() => {
    const time = Date.now();
    const wakes = known.map((chat) => Date.parse(chat.wakesAt ?? "")).filter((at) => at > time);
    if (wakes.length === 0) return;
    const timer = setTimeout(
      () => setNow(Date.now()),
      Math.min(Math.min(...wakes) - time, LONGEST_TIMER_MS),
    );
    return () => clearTimeout(timer);
    // `now` starts the timer of the next snooze after the one that ended.
  }, [known, now]);

  const chats = useMemo((): OrganisedChat[] => {
    const facts = new Map(known.map((chat) => [chat.id, chat]));
    return rows.filter(({ id }) => !hiddenIds.has(id)).map((chat) => {
      // A copy from before this feature has no such facts.
      const fact: Partial<ChatSummary> | undefined = facts.get(chat.id);
      const wakesAt = fact?.wakesAt ?? null;
      return {
        chat,
        waiting: waiting.has(chat.id),
        busy: busy.has(chat.id),
        unread: unread.has(chat.id),
        place: placeOf(chat),
        canOrganise: fact !== undefined,
        done: fact?.done ?? false,
        autoDone: fact?.autoDone ?? true,
        wakesAt: wakesAt !== null && Date.parse(wakesAt) > now ? wakesAt : null,
        group: fact?.group ?? null,
        tags: fact?.tags ?? [],
      };
    });
  }, [rows, known, hiddenIds, busy, waiting, unread, placeOf, now]);
  const groups = useMemo(
    () => names(known.flatMap((chat) => (chat.group && !chat.archived ? [chat.group] : []))),
    [known],
  );
  const tags = useMemo(
    () => names(known.flatMap((chat) => (chat.archived ? [] : (chat.tags ?? [])))),
    [known],
  );
  const { shownIds, shape } = useMemo(() => {
    const sections = sectionsOf(sortChats(chats, view, order), view.groupBy, groups, shelf);
    // As the list shows them: pinned chats first in each section, and no chat of a closed section.
    const shown = sections.map((section) =>
      isOpen(section, view.groupBy, toggled)
        ? groupConversationsByRecency(
            section.chats.map(({ chat }) => chat),
            view.sort === "createdAt" ? "createdAt" : "updatedAt",
            Boolean(section.label) || view.groupBy !== "date",
          ).flatMap((part) => part.rows.map((row) => row.id))
        : [],
    );
    const layout: ChatListShape = {
      heading: sections[0]?.label ? "group" : "none",
      groups: shown.map((ids) => ids.length),
    };
    return { shownIds: shown.flat(), shape: layout };
  }, [chats, view, order, groups, shelf, toggled]);
  return {
    on,
    /** The chats that the hidden tags take out of the other lists too. */
    hiddenIds,
    /** The ids on view, for the keys that go from chat to chat. */
    shownIds,
    /** How many rows each section shows, for the bones of the next load. */
    shape,
    isDefault: view.groupBy === DEFAULT_LIST_VIEW.groupBy && view.sort === DEFAULT_LIST_VIEW.sort,
    reset: () => changeView(DEFAULT_LIST_VIEW),
    list: {
      chats,
      groups,
      tags,
      view,
      onView: changeView,
      toggled,
      onToggle: toggle,
      snoozeChoices: settings?.snoozeChoices ?? null,
      organise: organiseInEngine,
    },
  };
}
