import type { ComponentType } from "react";
import { workspaceKey, workspaceShortName } from "@/features/agent-panel";
import { applyChatOrder } from "@/features/sidebar";
import {
  Bell,
  ChatsCircle,
  ChatText,
  CheckCircle,
  Clock,
  Folder,
  Folders,
  Lightning,
  PushPin,
} from "@/shared/ui/icons";
import { text } from "./text";
import type { ListGroupBy, ListView, OrganisedChat } from "./types";

type Icon = ComponentType<{ className?: string }>;

/** One part of the list. Without a heading it has no label and no icon. */
export type Section = SectionBody & ({ label: string; icon: Icon } | { label?: never; icon?: never });

interface SectionBody {
  key: string;
  chats: readonly OrganisedChat[];
  startOpen?: boolean;
  /** The heading already says that its chats are pinned. */
  hidePin?: boolean;
  /** Whether the heading shows how many chats it has. */
  count?: boolean;
}

const time = (iso: string | null | undefined) => new Date(iso ?? 0).getTime() || 0;

/** Put the chats in the order of the view. By hand, a chat with no place yet comes first. */
export function sortChats(
  chats: readonly OrganisedChat[],
  { sort, direction }: Pick<ListView, "sort" | "direction">,
  order: readonly string[],
): OrganisedChat[] {
  const sign = direction === "asc" ? 1 : -1;
  if (sort === "name")
    return [...chats].sort(
      (a, b) =>
        sign *
        a.chat.title.localeCompare(b.chat.title, undefined, { sensitivity: "base", numeric: true }),
    );
  if (sort === "manual") {
    const newest = [...chats].sort((a, b) => time(b.chat.updatedAt) - time(a.chat.updatedAt));
    return applyChatOrder(
      newest.map((item) => ({ id: item.chat.id, item })),
      order,
    ).map(({ item }) => item);
  }
  return [...chats].sort((a, b) => sign * (time(a.chat[sort]) - time(b.chat[sort])));
}

/** The chats under the user's own groups, with the pinned chats above them. */
function byGroup(chats: OrganisedChat[], groups: readonly string[]): Section[] {
  const free = chats.filter(({ chat }) => !chat.pinned);
  return [
    {
      key: "pinned",
      label: text("pinned"),
      icon: PushPin,
      chats: chats.filter(({ chat }) => chat.pinned),
      hidePin: true,
    },
    ...groups.map((name) => ({
      key: `group:${name}`,
      label: name,
      icon: Folders,
      chats: free.filter(({ group }) => group === name),
    })),
    {
      key: "other",
      label: text("other"),
      icon: ChatsCircle,
      chats: free.filter(({ group }) => group === null),
    },
  ];
}

const NEEDS = [
  { key: "needs_you", icon: Bell },
  { key: "working", icon: Lightning },
  { key: "idle", icon: ChatText },
];

/** The chats under what they need now. A chat moves by itself when its state changes. */
function byNeed(chats: OrganisedChat[]): Section[] {
  // The same order of states as the mark of a row: a question, then work, then new content.
  const need = ({ waiting, busy, unread }: OrganisedChat) =>
    waiting ? "needs_you" : busy ? "working" : unread ? "needs_you" : "idle";
  return NEEDS.map(({ key, icon }) => ({
    key,
    icon,
    label: text(key),
    chats: chats.filter((chat) => need(chat) === key),
    count: true,
  }));
}

function byFolder(chats: OrganisedChat[]): Section[] {
  const folders = new Map<string, OrganisedChat[]>();
  const none: OrganisedChat[] = [];
  for (const item of chats) {
    const { workspace } = item.chat;
    if (!workspace) {
      none.push(item);
      continue;
    }
    const key = workspaceKey(workspace);
    folders.set(key, [...(folders.get(key) ?? []), item]);
  }
  return [
    ...[...folders].map(([key, items]) => ({
      key,
      label: workspaceShortName(items[0]!.chat.workspace!),
      icon: Folder,
      chats: items,
    })),
    { key: "other", label: text("other"), icon: ChatsCircle, chats: none },
  ];
}

/** The parts of the list that have chats. Snoozed and done chats are always at the end. */
export function sectionsOf(
  chats: readonly OrganisedChat[],
  groupBy: ListGroupBy,
  groups: readonly string[],
): Section[] {
  const here = chats.filter(({ done, wakesAt }) => !done && wakesAt === null);
  const main =
    groupBy === "order"
      ? byGroup(here, groups)
      : groupBy === "need"
        ? byNeed(here)
        : groupBy === "folder"
          ? byFolder(here)
          : [{ key: "all", chats: here }];
  const sections: Section[] = [
    ...main,
    {
      key: "snoozed",
      label: text("snoozed"),
      icon: Clock,
      chats: chats.filter(({ done, wakesAt }) => wakesAt !== null && !done),
      startOpen: false,
      count: true,
    },
    {
      key: "done",
      label: text("done"),
      icon: CheckCircle,
      chats: chats.filter(({ done }) => done),
      startOpen: false,
      count: true,
    },
  ];
  return sections.filter((section) => section.chats.length > 0);
}
