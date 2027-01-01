import type { ComponentProps, ReactNode } from "react";
import type { ConversationList } from "@/features/agent-panel";
import type { ChatSort, ChatSortDirection } from "@/features/sidebar";
import type { SnoozeChoice } from "./snooze-choices";

type ConversationListProps = ComponentProps<typeof ConversationList>;
export type ConversationSummary = ConversationListProps["conversations"][number];

/** One chat of the sidebar, with the facts that organise it. */
export interface OrganisedChat {
  chat: ConversationSummary;
  /** The chat waits for the user's answer or approval. */
  waiting: boolean;
  busy: boolean;
  /** Where the chat runs. */
  place: "local" | "cloud";
  /** Only a chat of the engine can be done, snoozed, grouped or tagged. */
  canOrganise: boolean;
  unread: boolean;
  /** The ISO time when a snoozed chat comes back. Null when it is not snoozed. */
  wakesAt: string | null;
  done: boolean;
  /** False: the engine never marks this chat as done by itself. */
  autoDone: boolean;
  group: string | null;
  tags: readonly string[];
}

/** What the user can do to organise a chat. */
export interface OrganiseActions {
  setDone: (id: string, done: boolean) => void;
  setAutoDone: (id: string, on: boolean) => void;
  /** Hide the chat until an ISO time, or show it again with null. */
  snooze: (id: string, until: string | null) => void;
  setGroup: (id: string, group: string | null) => void;
  toggleTag: (id: string, tag: string) => void;
}

/** The callbacks of the app's own chat list. They go to it unchanged. */
export type ChatListActions = Pick<
  ConversationListProps,
  | "onPick"
  | "onRename"
  | "onToggleRead"
  | "onFork"
  | "onNewOnBranch"
  | "onTogglePin"
  | "onRegenerateTitle"
  | "onArchive"
  | "onDelete"
>;

/** The sections of the list: the user's groups, what each chat needs, or the app's usual ways. */
export type ListGroupBy = "order" | "need" | "date" | "folder" | "environment" | "none";

/** How the list shows its chats. The app keeps it between visits. */
export interface ListView {
  groupBy: ListGroupBy;
  sort: ChatSort;
  direction: ChatSortDirection;
}

export const DEFAULT_LIST_VIEW: ListView = {
  groupBy: "order",
  sort: "manual",
  direction: "desc",
};

export interface OrganisedChatsProps {
  load: "loading" | "failed" | "ready";
  onRetry: () => void;
  view: ListView;
  onView: (view: ListView) => void;
  /** The chat ids in the order that the user made by hand. A chat that is not in it shows first. */
  order: readonly string[];
  onOrder: (ids: string[], movedId: string) => void;
  chats: readonly OrganisedChat[];
  groups: readonly string[];
  tags: readonly string[];
  /** The user's own choices for the Snooze menu. Null while they load or when they cannot load. */
  snoozeChoices: readonly SnoozeChoice[] | null;
  /** The sections that the user opened or closed, by `sectionKey`. */
  toggled: ReadonlySet<string>;
  onToggle: (key: string) => void;
  /** The text of a list with no chat to show. */
  emptyText: string;
  skeletonShape: ConversationListProps["skeletonShape"];
  /** The app's own choices of the list menu, under the sections and the order. */
  moreItems?: ReactNode;
  /** Starts a chat in the folder of a section. */
  onNewIn: (workspace: NonNullable<ConversationSummary["workspace"]>) => void;
  /** What shows under the chats, such as the chats of other users. */
  children?: ReactNode;
  activeId: string | null;
  organise: OrganiseActions;
  list: ChatListActions;
}

/** What each section passes to its rows. */
export interface SectionProps {
  view: ListView;
  activeId: string | null;
  list: ChatListActions;
  menuItems: NonNullable<ConversationListProps["menuItems"]>;
  /** The list's own menu, which a right-click on a heading also opens. */
  viewMenu: ReactNode;
  open: boolean;
  onToggle: () => void;
  onNewIn: OrganisedChatsProps["onNewIn"];
  /** Gets the chats of one section in their new order, and the chat that the user moved. */
  onReorder: (ids: string[], movedId: string) => void;
}
