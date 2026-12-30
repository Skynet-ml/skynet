"use client";

import { useState, useSyncExternalStore } from "react";
import {
  DEFAULT_LIST_VIEW,
  OrganisedChats,
  provideTexts,
  type ChatListActions,
  type ConversationSummary,
  type OrganiseActions,
  type OrganisedChat,
  type Texts,
} from "@/features/organise-chats";
import { SidebarModeToggle } from "@/features/sidebar";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import { Segmented } from "@/shared/ui/segmented";
import { organiseChatsSample } from "./organise-chats-sample";
import { switchTo } from "./preview-switch";
import bar from "./preview-bar.json";

type State = keyof typeof bar.en.states;

interface PreviewProps {
  texts: Texts;
  now: number;
}

/** The page draws in the browser only: the server does not know the language of client texts. */
export function OrganiseChatsPreview(props: PreviewProps) {
  const inBrowser = useSyncExternalStore(
    () => () => {},
    () => true,
    () => false,
  );
  return inBrowser && <Preview {...props} />;
}

/** The app's sidebar with sample chats, and beside it the switches of this preview page. */
function Preview({ texts, now }: PreviewProps) {
  provideTexts(texts);
  const he = getActiveLocale() === "he";
  const words = bar[he ? "he" : "en"];
  const [sample] = useState(() => organiseChatsSample(he, now));
  const [view, setView] = useState(DEFAULT_LIST_VIEW);
  const [order, setOrder] = useState<string[]>([]);
  const [chats, setChats] = useState(sample.chats);
  const [groups, setGroups] = useState(sample.groups);
  const [tags, setTags] = useState(sample.tags);
  const [activeId, setActiveId] = useState<string | null>("4");

  const [state, setState] = useState<State>("ready");
  const long = state === "long";
  const shown = long
    ? chats.map((item) => ({
        ...item,
        chat: { ...item.chat, title: `${words.long.title} ${item.chat.id}` },
        group: item.group && `${words.long.group} ${groups.indexOf(item.group) + 1}`,
      }))
    : chats;

  const change = (id: string, next: (item: OrganisedChat) => Partial<OrganisedChat>) =>
    setChats((all) => all.map((item) => (item.chat.id === id ? { ...item, ...next(item) } : item)));
  const changeChat = (id: string, next: Partial<ConversationSummary>) =>
    change(id, ({ chat }) => ({ chat: { ...chat, ...next } }));
  const drop = (id: string) => setChats((all) => all.filter(({ chat }) => chat.id !== id));
  const added = (all: string[], name: string) => (all.includes(name) ? all : [...all, name]);

  const organise: OrganiseActions = {
    setDone: (id, done) => change(id, () => ({ done, wakesAt: null })),
    snooze: (id, wakesAt) => change(id, () => ({ wakesAt })),
    setGroup: (id, group) => {
      if (group !== null) setGroups((all) => added(all, group));
      change(id, () => ({ group }));
    },
    toggleTag: (id, tag) => {
      setTags((all) => added(all, tag));
      change(id, (item) => ({
        tags: item.tags.includes(tag)
          ? item.tags.filter((other) => other !== tag)
          : [...item.tags, tag],
      }));
    },
  };
  const list: ChatListActions = {
    onPick: (id) => {
      setActiveId(id);
      change(id, () => ({ unread: false }));
    },
    onRename: (id, title) => changeChat(id, { title }),
    onToggleRead: (id, read) => change(id, () => ({ unread: !read })),
    onFork: (id) =>
      setChats((all) => {
        const item = all.find(({ chat }) => chat.id === id);
        return item ? [...all, { ...item, chat: { ...item.chat, id: crypto.randomUUID() } }] : all;
      }),
    onTogglePin: (id, pinned) => changeChat(id, { pinned }),
    onRegenerateTitle: () => {},
    onArchive: drop,
    onDelete: drop,
  };

  return (
    <div className="flex h-dvh bg-background">
      {/* The frame of the app's Sidebar, with the same classes and width. */}
      <aside
        className="app-sidebar-rail relative flex h-full shrink-0 flex-col overflow-hidden border-e border-sidebar-border/60 bg-sidebar pt-3"
        style={{ width: 291 }}
      >
        <SidebarModeToggle mode="chats" onChange={() => {}} className="mx-3" />
        <div className="min-h-0 flex-1 overflow-y-auto edge-fade-y px-3 pb-2 no-scrollbar">
          <OrganisedChats
            view={view}
            onView={setView}
            order={order}
            onOrder={setOrder}
            load={state === "loading" || state === "failed" ? state : "ready"}
            onRetry={() => {
              setState("loading");
              setTimeout(() => setState("ready"), 1500);
            }}
            chats={state === "ready" || long ? shown : []}
            groups={long ? groups.map((_, i) => `${words.long.group} ${i + 1}`) : groups}
            tags={tags}
            snoozeTimes={sample.snoozeTimes}
            activeId={activeId}
            organise={organise}
            list={list}
          />
        </div>
      </aside>
      <main className="flex flex-1 flex-col items-start gap-3 p-6">
        <p className="text-sm">{words.hint}</p>
        <p className="text-sm text-muted-foreground">{words.note}</p>
        <div className="flex flex-wrap gap-3 text-sm">
          {(Object.keys(words.states) as State[]).map((name) => (
            <button
              key={name}
              type="button"
              aria-pressed={state === name}
              className="cursor-pointer underline-offset-4 aria-pressed:underline"
              onClick={() => setState(name)}
            >
              {words.states[name]}
            </button>
          ))}
        </div>
        <Segmented
          label="Language"
          value={he ? "he" : "en"}
          onChange={(next) => switchTo("app_locale", next)}
          options={[
            { value: "he", label: words.hebrew },
            { value: "en", label: "English" },
          ]}
        />
        <div className="flex gap-2 text-sm">
          {(["light", "dark"] as const).map((theme) => (
            <button
              key={theme}
              type="button"
              className="cursor-pointer underline underline-offset-4"
              onClick={() => switchTo("app_color_theme", theme)}
            >
              {words[theme]}
            </button>
          ))}
        </div>
      </main>
    </div>
  );
}
