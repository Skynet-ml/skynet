"use client";

import { endSession } from "@/shared/lib/end-session";
import { pairedMay } from "@/shared/lib/paired-may";
import { Kbd } from "@/shared/ui/kbd";
import * as React from "react";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import { toast } from "react-toastify";
import { ArrowClockwise, ChatsCircle, Code, Crosshair, LinkSimple, MagnifyingGlass, AgentRobot, Plug, SignOut, Sparkle } from "@/shared/ui/icons";
import type { Icon } from "@/shared/ui/icons";

import {
  isArchivedChat,
  listConversations,
  queueAgentPrompt,
  useGeneralistPanelStateOptional,
} from "@/features/agent-panel";
import { helpEntries, openHelp } from "@/features/ask-for-help";
import { interfaceBridge, useInterfaceState } from "@/features/custom-frontends";
import { engineCall } from "@/features/local-engine";
import { isKnownEngineChat } from "@/features/local-engine/chats";
import { useEngineReady } from "@/features/local-runtime";
import { useHiddenChats } from "@/features/organise-chats";
import { copyPromptLink, draftLinks } from "@/features/prompt-links";
import { requestSnapShot, useSnapState } from "@/features/snap-shot";
import {
  SETTINGS_TABS,
  settingsSearchEntries,
  THEME_FOCUS,
  useOpenMcpSetup,
  useSettingsModal,
} from "@/features/settings";
import { useCommandKey } from "@/shared/hooks/use-command-key";
import { useIsMac } from "@/shared/hooks/use-is-mac";
import { useWait } from "@/shared/hooks/use-wait";
import { searchablePages, splitKeywords } from "@/shared/lib/app-pages";
import { isGeneralistAgentEnabled } from "@/shared/lib/generalist-flag";
import { fuzzyScoreEntry } from "@/shared/lib/fuzzy-score";
import {
  APP_PAGE_ICONS,
  appPageDescription,
  appPageKeywords,
  appPageLabel,
} from "@/shared/lib/app-pages-ui";
import { useLocale } from "@/shared/providers";
import { pressesCommand } from "@/shared/lib/key-rules";
import { dirForLocale } from "@/shared/lib/locale";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode, isPairedBrowser } from "@/shared/lib/runtime-env";
import { unlinkHostedAccount, useLinkedAccount } from "@/shared/hooks/use-linked-account";
import { useHostedFeaturesAvailable } from "@/shared/hooks/use-hosted-features";
import { cn } from "@/shared/lib/utils";
import { useResourceMode } from "@/shared/ui/resource-mode-switch";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { Bone, IconBone, TextBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { waitText } from "@/shared/ui/wait-progress";
import { SlidingRow } from "@/shared/ui/sliding-row";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { SEARCH_BAR_CLASS } from "@/shared/ui/search-input";

type SearchGroup = "chats" | "pages" | "actions" | "settings" | "ask";
type SearchScope = "all" | "chats" | "pages" | "actions" | "settings";

type SearchItem = {
  id: string;
  group: SearchGroup;
  label: string;
  description?: string;
  keywords: string[];
  icon: Icon;
  run: () => void;
};

const SCOPES: SearchScope[] = ["all", "chats", "pages", "actions", "settings"];
// The All tab shows a few results of each kind; a scoped tab shows more.
const ALL_LIMIT = 5;
const SCOPED_LIMIT = 20;

// 400ms matches the chat list search, so the server sees one request per typing pause.
const CHAT_SEARCH_DEBOUNCE_MS = 400;

type ChatRow = {
  id: string;
  title: string;
  pinned: boolean;
  updatedAt: string;
  preview: string | null;
};

/**
 * Add the server's search hits to the loaded chats, so each chat shows once.
 *
 * Args:
 *   local: The chats the palette loaded when it opened.
 *   server: The chats the server matched for the query.
 *
 * Returns:
 *   The local chats, then the server hits that are not among them.
 */
export function mergeChatRows(local: ChatRow[], server: ChatRow[]): ChatRow[] {
  const seen = new Set(local.map((row) => row.id));
  return [...local, ...server.filter((row) => !seen.has(row.id))];
}

/** Render the global navigation/search trigger and its command palette. */
export function GlobalSearch() {
  const modKey = useIsMac() ? msg("app.shell.search.command_key") : "Ctrl";
  const router = useRouter();
  const { locale } = useLocale();
  const dir = dirForLocale(locale);
  const { data: session } = useSession();
  const isAdmin = session?.user?.role === "admin";
  const { open: settingsOpen, setOpen: setSettingsOpen, openTo, guided } = useSettingsModal();
  const openMcpSetup = useOpenMcpSetup();
  const hostedAvailable = useHostedFeaturesAvailable();
  const agentPanel = useGeneralistPanelStateOptional();
  const [open, setOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");
  const [scope, setScope] = React.useState<SearchScope>("all");
  const [activeIndex, setActiveIndex] = React.useState(0);
  const [chats, setChats] = React.useState<ChatRow[]>([]);
  // The server also matches message text, which the loaded titles and previews do not hold.
  const [serverChats, setServerChats] = React.useState<ChatRow[]>([]);
  // The list and the text search run side by side, so the end of one does not end the other.
  const [listLoading, setListLoading] = React.useState(false);
  const [searchLoading, setSearchLoading] = React.useState(false);
  const chatsLoading = listLoading || searchLoading;
  // The last answer was an error, so "no matches" is not known.
  const [listFailed, setListFailed] = React.useState(false);
  const [searchFailed, setSearchFailed] = React.useState(false);
  const inputRef = React.useRef<HTMLInputElement | null>(null);
  // Read the Mac app's link again each time the palette opens.
  const account = useLinkedAccount(open);
  const linkState = account === undefined ? undefined : account.linked;
  const { web } = useResourceMode();
  const engineReady = useEngineReady();
  const hiddenChats = useHiddenChats(open);
  const canSnap = useSnapState() !== null;
  const [ownInterface] = useInterfaceState();
  const links = React.useMemo(() => (open && engineReady ? draftLinks() : null), [open, engineReady]);

  // Built from the same registries the sidebar and Settings rail render from,
  // so new pages and settings tabs become searchable without touching this file.
  const items = React.useMemo<SearchItem[]>(() => {
    const agent = isGeneralistAgentEnabled();
    const listed = searchablePages(isLocalMode(), web, agent, isPairedBrowser()).filter(
      (page) => engineReady || !page.localOnly,
    );
    const pages: SearchItem[] = listed.map((page) => ({
      id: `page-${page.id}`,
      group: "pages",
      label: appPageLabel(page),
      description: appPageDescription(page),
      keywords: appPageKeywords(page),
      icon: APP_PAGE_ICONS[page.id],
      run: () => router.push(page.href),
    }));
    const active = agentPanel?.activeChatId;
    const engineChat = active && isKnownEngineChat(active) ? active : null;
    const actions: SearchItem[] = [
      ...(agentPanel
        ? [
            {
              id: "action-agent",
              group: "actions" as const,
              label: msg("auto.features.agent.panel.components.minimizedpill.literal.1"),
              keywords: splitKeywords(msg("app.shell.search.kw.open_agent")),
              icon: AgentRobot,
              run: () => router.push("/chat"),
            },
          ]
        : []),
      ...(engineChat && pairedMay("POST /local/engine/v1/turns/restartSession")
        ? [
            {
              id: "action-restart-agent",
              group: "actions" as const,
              label: msg("app.shell.search.restart_agent"),
              keywords: splitKeywords(msg("app.shell.search.kw.restart_agent")),
              icon: ArrowClockwise,
              run: () => {
                engineCall("turns", "restartSession", engineChat).then(
                  () => toast.success(msg("app.shell.search.restart_agent_done")),
                  () => toast.error(msg("app.shell.search.restart_agent_failed")),
                );
              },
            },
          ]
        : []),
      {
        id: "action-mcp",
        group: "actions",
        label: msg("settings.mcp.palette"),
        keywords: splitKeywords(msg("settings.mcp.palette_keywords")),
        icon: Plug,
        run: openMcpSetup,
      },
      // Help goes to Skynet through the owner's account.
      ...(isLocalMode() && !isPairedBrowser()
        ? helpEntries()
            .filter((entry) => entry.kind === "feedback" || agentPanel)
            .map(({ kind, ...entry }) => ({
              id: `action-help-${kind}`,
              group: "actions" as const,
              ...entry,
              run: () => openHelp(kind),
            }))
        : []),
      ...(links
        ? [
            {
              id: "action-copy-prompt-link",
              group: "actions" as const,
              label: msg("prompt_links.copy"),
              keywords: [],
              icon: LinkSimple,
              run: () => copyPromptLink(links.plain),
            },
            ...(links.full === links.plain
              ? []
              : [
                  {
                    id: "action-copy-prompt-link-context",
                    group: "actions" as const,
                    label: msg("prompt_links.copy_context"),
                    keywords: [],
                    icon: LinkSimple,
                    run: () => copyPromptLink(links.full),
                  },
                ]),
          ]
        : []),
      ...(canSnap && agentPanel
        ? [
            {
              id: "action-snap-shot",
              group: "actions" as const,
              label: msg("snap_shot.take"),
              keywords: [],
              icon: Crosshair,
              run: () => {
                if (!requestSnapShot()) router.push("/chat");
              },
            },
          ]
        : []),
      ...(ownInterface
        ? [
            {
              id: "action-own-interface",
              group: "actions" as const,
              label: msg("custom_frontends.label"),
              keywords: [msg("custom_frontends.title")],
              icon: Code,
              run: () => openTo("mods"),
            },
          ]
        : []),
      ...(ownInterface?.source
        ? [
            {
              id: "action-restore-interface",
              group: "actions" as const,
              label: msg("custom_frontends.restore"),
              keywords: [msg("custom_frontends.title")],
              icon: Code,
              run: () => {
                interfaceBridge()
                  ?.restore()
                  .catch(() => toast.error(msg("settings.upkeep.save_failed")));
              },
            },
          ]
        : []),
      // The Mac app keeps its local session: Log out unlinks the hosted account.
      ...(!isLocalMode() || linkState === true
        ? [
            {
              id: "action-sign-out",
              group: "actions" as const,
              label: msg("app.shell.logout"),
              keywords: splitKeywords(msg("app.shell.search.kw.sign_out")),
              icon: SignOut,
              run: () => {
                (isLocalMode() ? unlinkHostedAccount() : endSession("/login")).catch(() =>
                  toast.error(msg("local_identity.sign_out_failed")),
                );
              },
            },
          ]
        : []),
    ];
    const settings: SearchItem[] = settingsSearchEntries(isAdmin, hostedAvailable).map((entry) => ({
      id: `settings-${entry.id}`,
      group: "settings",
      label: entry.label,
      description: entry.description,
      keywords: entry.keywords,
      icon: SETTINGS_TABS[entry.tab].icon,
      run: () => openTo(entry.tab),
    }));
    // Pinned chats first, then the last updated, as the chat list shows them.
    const time = (iso: string) => new Date(iso).getTime() || 0;
    const chatItems: SearchItem[] = mergeChatRows(chats, serverChats)
      .filter(({ id }) => !hiddenChats.has(id))
      .sort((a, b) => Number(b.pinned) - Number(a.pinned) || time(b.updatedAt) - time(a.updatedAt))
      .map((chat) => ({
        id: `chat-${chat.id}`,
        group: "chats",
        label:
          chat.title || msg("auto.features.agent.panel.components.conversationdrawer.untitled"),
        description: chat.preview || undefined,
        keywords: [],
        icon: ChatsCircle,
        run: () => router.push(`/chat?chat=${encodeURIComponent(chat.id)}`),
      }));
    return [...chatItems, ...pages, ...actions, ...settings];
  }, [
    engineReady,
    hiddenChats,
    links,
    canSnap,
    ownInterface,
    agentPanel,
    isAdmin,
    hostedAvailable,
    openTo,
    openMcpSetup,
    router,
    locale,
    linkState,
    web,
    chats,
    serverChats,
  ]);

  const filteredItems = React.useMemo(() => {
    const trimmed = query.trim();
    const limit = scope === "all" ? ALL_LIMIT : SCOPED_LIMIT;
    const inScope = items.filter((item) => scope === "all" || item.group === scope);
    const serverHits = new Set(serverChats.map((chat) => `chat-${chat.id}`));
    if (!trimmed) {
      // With no query, All shows the recent chats and every page and action.
      let chatCount = 0;
      return inScope.filter((item) => {
        if (item.group === "chats") return ++chatCount <= limit;
        return scope !== "all" || item.group !== "settings";
      });
    }
    const scored = inScope
      .map((item) => ({
        item,
        // A server hit can match only the message text; it stays, below every local match.
        score:
          fuzzyScoreEntry(trimmed, item.label, [item.description, ...item.keywords]) ||
          (serverHits.has(item.id) ? Number.MIN_VALUE : 0),
      }))
      .filter((entry) => entry.score > 0)
      // The sort is stable, so equal scores keep the list order.
      .sort((a, b) => b.score - a.score);
    // The group with the best match comes first; `scored` is in score order.
    const groups = [...new Set(scored.map((entry) => entry.item.group))];
    const matches = groups.flatMap((group) =>
      scored
        .filter((entry) => entry.item.group === group)
        .slice(0, limit)
        .map((entry) => entry.item),
    );
    if (!agentPanel || scope !== "all") return matches;
    // Last row, so it is the default only when nothing else matches.
    const ask: SearchItem = {
      id: "ask-agent",
      group: "ask",
      // Isolate the query so a Hebrew question keeps its order inside English copy.
      label: formatMsg("app.shell.search.ask_agent", { query: `\u2068${trimmed}\u2069` }),
      description: msg("app.shell.search.ask_agent_hint"),
      keywords: [],
      icon: Sparkle,
      run: () => {
        queueAgentPrompt(trimmed);
        router.push("/chat");
      },
    };
    return [...matches, ask];
  }, [agentPanel, items, query, router, scope, serverChats]);

  React.useEffect(() => {
    setActiveIndex(0);
  }, [filteredItems.length, query, scope]);

  const activeId = filteredItems[activeIndex]
    ? `global-search-${filteredItems[activeIndex].id}`
    : undefined;
  React.useEffect(() => {
    if (activeId) document.getElementById(activeId)?.scrollIntoView({ block: "nearest" });
  }, [activeId]);

  // Only a new text or tab goes back to the top; a late chat answer keeps the reader's place.
  // This runs after the effect above, which can still scroll to the old row.
  React.useEffect(() => {
    document.getElementById("global-search-results")?.scrollTo(0, 0);
  }, [query, scope]);

  React.useEffect(() => {
    if (!open) {
      setQuery("");
      setScope("all");
      return;
    }
    const frame = requestAnimationFrame(() => inputRef.current?.focus());
    // The chats load again each time the palette opens, so new chats show.
    const controller = new AbortController();
    setListLoading(true);
    void listConversations(undefined, controller.signal)
      .then((rows) => {
        if (controller.signal.aborted) return;
        if (rows) setChats(rows.filter((row) => !isArchivedChat(row)));
        setListFailed(!rows);
      })
      .finally(() => {
        if (!controller.signal.aborted) setListLoading(false);
      });
    return () => {
      cancelAnimationFrame(frame);
      controller.abort();
      setListLoading(false);
    };
  }, [open]);

  const searchesChats = scope === "all" || scope === "chats";
  const chatQuery = open && searchesChats ? query.trim() : "";
  React.useEffect(() => {
    setServerChats([]);
    setSearchFailed(false);
    if (!chatQuery) return;
    const controller = new AbortController();
    // The pause before the request is part of the wait: no answer is known yet.
    setSearchLoading(true);
    const timer = window.setTimeout(() => {
      void listConversations({ q: chatQuery }, controller.signal)
        .then((rows) => {
          if (controller.signal.aborted) return;
          if (rows) setServerChats(rows);
          setSearchFailed(!rows);
        })
        .finally(() => {
          if (!controller.signal.aborted) setSearchLoading(false);
        });
    }, CHAT_SEARCH_DEBOUNCE_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
      // An aborted search skips its own finally, so the spinner stops here.
      setSearchLoading(false);
    };
  }, [chatQuery]);
  // Apart, because typing while the list loads must not restart the wait of the list.
  const listWait = useWait({
    key: "chat-list",
    active: listLoading,
    failed: !open || listFailed,
    typicalMs: 2000,
    skeletonFirst: true,
  });
  const searchWait = useWait({
    key: "chat-search",
    active: searchLoading,
    subject: chatQuery,
    failed: !open || searchFailed,
    typicalMs: 2000,
    skeletonFirst: true,
  });
  // The text search also covers the titles in the list, so with a text only its answer counts.
  const chatsFailed = chatQuery ? searchFailed : listFailed;
  const chatsWait = searchWait ?? listWait;
  const chatsProgress = chatsWait && waitText(chatsWait);
  // While other rows show, the ring's place tells of the chats, so no row moves under the pointer.
  const chatBones =
    chatsLoading &&
    searchesChats &&
    (filteredItems.length === 0 || (!query.trim() && chats.length === 0));

  useCommandKey("usage.open", () => openTo("usage"));
  useCommandKey("theme.select", () => openTo("account", THEME_FOCUS));
  useCommandKey("themeEditor.toggle", () => openTo("mods"));
  React.useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      const fixed = (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k";
      if (pressesCommand(event, "commandPalette.toggle", fixed)) {
        // The first-login setup frames a setting, and the search would cover it.
        if (settingsOpen && guided) return;
        event.preventDefault();
        setOpen(true);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [settingsOpen, guided]);

  const selectItem = (item: SearchItem) => {
    setOpen(false);
    // Settings can be open under the search, and it would cover the page.
    if (item.group !== "settings") setSettingsOpen(false);
    item.run();
  };

  const handleInputKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    const count = filteredItems.length;
    const key = event.key;
    // Ctrl+J/N and Ctrl+K/P move the selection, as in a terminal picker.
    const ctrl = event.ctrlKey && !event.metaKey && !event.altKey ? key.toLowerCase() : "";
    if (key === "Tab") {
      event.preventDefault();
      const step = event.shiftKey ? SCOPES.length - 1 : 1;
      setScope((current) => SCOPES[(SCOPES.indexOf(current) + step) % SCOPES.length]!);
    } else if (key === "ArrowDown" || ctrl === "j" || ctrl === "n") {
      event.preventDefault();
      event.stopPropagation();
      setActiveIndex((index) => (index + 1) % Math.max(count, 1));
    } else if (key === "ArrowUp" || ctrl === "k" || ctrl === "p") {
      event.preventDefault();
      event.stopPropagation();
      setActiveIndex((index) => (index - 1 + Math.max(count, 1)) % Math.max(count, 1));
    } else if (key === "Home" && count > 0) {
      event.preventDefault();
      setActiveIndex(0);
    } else if (key === "End" && count > 0) {
      event.preventDefault();
      setActiveIndex(count - 1);
    } else if (key === "Enter" && filteredItems[activeIndex]) {
      event.preventDefault();
      selectItem(filteredItems[activeIndex]);
    }
  };

  const groupLabels: Record<SearchGroup, string> = {
    chats: msg("app.shell.search.scope.chats"),
    pages: msg("app.shell.search.scope.pages"),
    actions: msg("app.shell.search.actions"),
    settings: msg("app.shell.search.settings"),
    ask: "",
  };
  const scopeLabels: Record<SearchScope, string> = {
    all: msg("app.shell.search.scope.all"),
    chats: groupLabels.chats,
    pages: groupLabels.pages,
    actions: groupLabels.actions,
    settings: groupLabels.settings,
  };
  const placeholders: Record<SearchScope, string> = {
    all: msg("app.shell.search.placeholder_all"),
    chats: msg("app.shell.search.placeholder_chats"),
    pages: msg("app.shell.search.placeholder_pages"),
    actions: msg("app.shell.search.placeholder_actions"),
    settings: msg("app.shell.search.placeholder_settings"),
  };

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        dir={dir}
        className={cn(
          SEARCH_BAR_CLASS,
          "group inline-flex size-[44px] shrink-0 items-center justify-center gap-3 px-2.5 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:h-8 lg:w-96 lg:justify-between",
        )}
        aria-label={msg("app.shell.search.button_aria")}
        aria-keyshortcuts="Control+K Meta+K"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls="global-search-dialog"
      >
        <span className="flex min-w-0 items-center gap-1.5">
          <MagnifyingGlass
            className="size-4 shrink-0 text-muted-foreground transition-colors duration-150 group-hover:text-primary"
            aria-hidden="true"
          />
          <span
            dir="auto"
            className="hidden truncate text-start text-[0.8rem] font-normal tracking-tight text-muted-foreground lg:block"
          >
            {msg("app.shell.search.label")}
          </span>
        </span>
        <span dir="ltr" className="hidden shrink-0 items-center gap-1 lg:flex" aria-hidden="true">
          <Kbd>{modKey}</Kbd>
          <Kbd>{msg("app.shell.search.k_key")}</Kbd>
        </span>
      </button>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent
          id="global-search-dialog"
          showCloseButton={false}
          dir={dir}
          className="max-w-[calc(100%-1.5rem)] gap-0 overflow-hidden rounded-2xl border border-border/75 bg-background p-0 shadow-[var(--shadow-float)] sm:max-w-xl"
        >
          <DialogHeader className="sr-only">
            <DialogTitle>{msg("app.shell.search.title")}</DialogTitle>
            <DialogDescription>{msg("app.shell.search.description")}</DialogDescription>
          </DialogHeader>
          <div className="flex h-12 items-center gap-2.5 px-4">
            <MagnifyingGlass className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            <input
              ref={inputRef}
              id="global-search-input"
              name="global-search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={handleInputKeyDown}
              placeholder={placeholders[scope]}
              aria-label={placeholders[scope]}
              aria-controls="global-search-results"
              aria-activedescendant={activeId}
              role="combobox"
              aria-expanded="true"
              autoComplete="off"
              spellCheck={false}
              dir={dir}
              className="h-full min-w-0 flex-1 bg-transparent text-start text-[0.9rem] text-foreground outline-none placeholder:text-start placeholder:text-muted-foreground"
            />
            {chatsProgress && (
              <span
                role="progressbar"
                aria-label={msg("sidebar.chats.loading")}
                aria-valuetext={[chatsProgress.percent, chatsProgress.time]
                  .filter(Boolean)
                  .join(", ")}
                className="shrink-0 text-xs tabular-nums text-muted-foreground"
              >
                {chatsProgress.percent} {chatsProgress.time}
              </span>
            )}
            {chatsLoading && (
              <Spinner
                size="xs"
                className="shrink-0 text-muted-foreground"
                name="global-search-chats"
                idle={<Bone className="size-3" />}
              />
            )}
          </div>

          <div
            id="global-search-results"
            role="listbox"
            aria-label={msg("app.shell.search.results")}
            aria-busy={chatsLoading || undefined}
            className="relative isolate h-[min(22rem,55vh)] overflow-y-auto edge-fade-y [--edge-fade-start:0px] border-t border-border/60 px-1.5 pb-1.5 [&>.bui-menu-highlight]:rounded-lg"
          >
            {filteredItems.length > 0 && <SlidingHighlight />}
            {filteredItems.length > 0 ? (
              [...new Set(filteredItems.map((item) => item.group))].map((group) => {
                const groupItems = filteredItems.filter((item) => item.group === group);
                if (groupItems.length === 0) return null;
                return (
                  <section
                    key={group}
                    // The muted color is 4.3:1 on the dark lit row.
                    className="[&_button>.text-xs]:text-muted-foreground [&_[aria-selected=true]>.text-xs]:text-foreground/70"
                  >
                    {group !== "ask" && (
                      <p className="px-2 pb-1 pt-2.5 text-xs text-muted-foreground">
                        {groupLabels[group]}
                      </p>
                    )}
                    {groupItems.map((item) => {
                      const index = filteredItems.indexOf(item);
                      const selected = activeIndex === index;
                      const Icon = item.icon;
                      return (
                        <button
                          key={item.id}
                          id={`global-search-${item.id}`}
                          type="button"
                          role="option"
                          aria-selected={selected}
                          onMouseMove={() => setActiveIndex(index)}
                          onClick={() => selectItem(item)}
                          className={cn(
                            "flex h-8 w-full cursor-pointer items-center gap-2.5 rounded-lg px-2 text-start text-[0.8125rem] outline-none",
                            group === "ask" && "mt-1.5",
                            selected ? "text-foreground" : "text-foreground/85",
                          )}
                        >
                          <Icon
                            className="size-4 shrink-0 text-muted-foreground"
                            aria-hidden="true"
                          />
                          <span dir="auto" className="min-w-0 shrink truncate text-start">
                            {item.label}
                          </span>
                          {item.description && (
                            <span
                              dir="auto"
                              // The physical side of the interface: `text-start` follows dir="auto",
                              // so a name in the other direction would sit at the far edge.
                              className={cn(
                                "min-w-0 flex-1 basis-0 truncate text-xs text-muted-foreground/70",
                                dir === "rtl" ? "text-right" : "text-left",
                              )}
                            >
                              {item.description}
                            </span>
                          )}
                        </button>
                      );
                    })}
                  </section>
                );
              })
            ) : !chatBones ? (
              <p className="flex h-full items-center justify-center text-[0.8125rem] text-muted-foreground">
                {searchesChats && chatsFailed
                  ? msg("sidebar.chats.load_failed")
                  : msg("app.shell.search.no_matches")}
              </p>
            ) : null}
            {chatBones && (
              <div aria-hidden="true">
                <p className="px-2 pb-1 pt-2.5 text-xs">
                  <TextBone>{groupLabels.chats}</TextBone>
                </p>
                {["w-1/2", "w-2/3", "w-2/5", "w-3/5"].map((width) => (
                  <div key={width} className="flex h-8 items-center gap-2.5 px-2">
                    <IconBone />
                    <Bone className={cn("h-3", width)} />
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="flex min-w-0 shrink-0 select-none items-center gap-2 overflow-x-auto border-t border-border/60 px-2 py-1">
            <SlidingRow
              activeKey={scope}
              pillClassName="rounded-soft bg-accent"
              role="radiogroup"
              aria-label={msg("app.shell.search.scope_aria")}
              className="flex min-w-0 flex-1 items-center gap-0.5"
            >
              {SCOPES.map((value) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={scope === value}
                  data-active={scope === value}
                  // The input keeps the focus, so typing and the arrow keys go on.
                  tabIndex={-1}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => setScope(value)}
                  className={cn(
                    "h-6 min-w-0 flex-1 cursor-pointer truncate rounded-soft px-2 text-xs transition-colors duration-100",
                    scope === value
                      ? "font-medium text-foreground"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {scopeLabels[value]}
                </button>
              ))}
            </SlidingRow>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
