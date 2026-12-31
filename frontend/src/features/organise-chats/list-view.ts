import type { ComponentType } from "react";
import { workspaceKey, workspaceShortName } from "@/features/agent-panel";
import { applyChatOrder } from "@/features/sidebar";
import { msg } from "@/shared/lib/messages";
import {
  Bell,
  ChatsCircle,
  ChatText,
  CheckCircle,
  Clock,
  Cloud,
  Desktop,
  Folder,
  Folders,
  Lightning,
  PushPin,
} from "@/shared/ui/icons";
import type { ListGroupBy, ListView, OrganisedChat } from "./types";

type Icon = ComponentType<{ className?: string }>;

/** One part of the list. Without a heading it has no label and no icon. */
export type Section = SectionBody & ({ label: string; icon: Icon } | { label?: never; icon?: never });

interface SectionBody {
  key: string;
  chats: readonly OrganisedChat[];
  startOpen?: boolean;
  /** The folder that all chats of the section share. */
  folder?: NonNullable<OrganisedChat["chat"]["workspace"]>;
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
      label: msg("organise_chats.pinned"),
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
      label: msg("organise_chats.other"),
      icon: ChatsCircle,
      chats: free.filter(({ group }) => group === null),
    },
  ];
}

const NEEDS = [
  { key: "needs_you", icon: Bell },
  { key: "working", icon: Lightning },
  { key: "idle", icon: ChatText },
] as const;

/** The chats under what they need now. A chat moves by itself when its state changes. */
function byNeed(chats: OrganisedChat[]): Section[] {
  // The same order of states as the mark of a row: a question, then work, then new content.
  const need = ({ waiting, busy, unread }: OrganisedChat) =>
    waiting ? "needs_you" : busy ? "working" : unread ? "needs_you" : "idle";
  return NEEDS.map(({ key, icon }) => ({
    key,
    icon,
    label: msg(`organise_chats.${key}`),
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
      folder: items[0]!.chat.workspace!,
    })),
    { key: "other", label: msg("organise_chats.other"), icon: ChatsCircle, chats: none },
  ];
}

function byEnvironment(chats: OrganisedChat[]): Section[] {
  return [
    {
      key: "local",
      label: msg("sidebar.chats.env_local"),
      icon: Desktop,
      chats: chats.filter(({ place }) => place === "local"),
    },
    {
      key: "cloud",
      label: msg("sidebar.chats.env_cloud"),
      icon: Cloud,
      chats: chats.filter(({ place }) => place === "cloud"),
    },
  ];
}

/** The sections of these ways show a working chat already, or keep it with its folder. */
const NO_SHELF: readonly ListGroupBy[] = ["need", "folder"];

/** T3's rule of the working shelf: what the user pinned, grouped or must answer stays in its place. */
const onShelf = ({ busy, waiting, group, chat }: OrganisedChat) =>
  busy && !waiting && !chat.pinned && group === null;

/**
 * The parts of the list that have chats. Snoozed and done chats are always at the end.
 * With the shelf, the chats that work now wait in one closed section before them.
 */
export function sectionsOf(
  chats: readonly OrganisedChat[],
  groupBy: ListGroupBy,
  groups: readonly string[],
  shelf: boolean,
): Section[] {
  const open = chats.filter(({ done, wakesAt }) => !done && wakesAt === null);
  const folds = shelf && !NO_SHELF.includes(groupBy);
  const here = folds ? open.filter((chat) => !onShelf(chat)) : open;
  const main =
    groupBy === "order"
      ? byGroup(here, groups)
      : groupBy === "need"
        ? byNeed(here)
        : groupBy === "folder"
          ? byFolder(here)
          : groupBy === "environment"
            ? byEnvironment(here)
            : [{ key: "all", chats: here }];
  const sections: Section[] = [
    ...main,
    {
      key: "shelf",
      label: msg("organise_chats.working"),
      icon: Lightning,
      chats: folds ? open.filter(onShelf) : [],
      startOpen: false,
      count: true,
    },
    {
      key: "snoozed",
      label: msg("organise_chats.snoozed"),
      icon: Clock,
      chats: chats.filter(({ done, wakesAt }) => wakesAt !== null && !done),
      startOpen: false,
      count: true,
    },
    {
      key: "done",
      label: msg("organise_chats.done"),
      icon: CheckCircle,
      chats: chats.filter(({ done }) => done),
      startOpen: false,
      count: true,
    },
  ];
  return sections.filter((section) => section.chats.length > 0);
}

/** The key that remembers a section which the user opened or closed. */
export const sectionKey = (groupBy: ListGroupBy, key: string) => `${groupBy}:${key}`;

/** Whether a section shows its chats. The user's own choice turns its first state around. */
export const isOpen = (
  { key, startOpen = true }: Pick<Section, "key" | "startOpen">,
  groupBy: ListGroupBy,
  toggled: ReadonlySet<string>,
) => startOpen !== toggled.has(sectionKey(groupBy, key));
