"use client";

/*
 * The Browser tab, as the built-in browser of the Claude desktop app: the chat's
 * agent opens and uses web pages, and the user watches and can take over. The
 * desktop main process draws the active page over the box this tab keeps free,
 * in its own session with no access to the app's sign-in. Only the Mac app has it.
 * Each Browser tab of the pane holds one page; the pane's own tabs are the tab strip.
 */

import * as React from "react";

import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CopyButton } from "@/shared/ui/copy-button";
import {
  ArrowClockwise,
  ArrowLeft,
  ArrowRight,
  CaretRight,
  Check,
  DotsThree,
  Eraser,
  Globe,
  Info,
  Lock,
  Sparkle,
  UploadSimple,
  X,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";

import {
  ClearDataDialog,
  ImportCard,
  ImportDialog,
  useImportInfo,
  type ImportScreen,
} from "./browser-import";
import {
  addressText,
  boundsOf,
  browserBridge,
  EMPTY_BROWSER,
  pageLabel,
  parseBrowserState,
  sameBounds,
  splitAddress,
  tabShortcut,
  type BrowserBounds,
  type BrowserBridge,
  type BrowserCommand,
  type BrowserState,
} from "./browser-state";
import { EmptyState } from "./empty-state";
import type { OpenTab, TabContext, TabProps, TabView } from "./registry";

// A move of the pane without a resize (a sidebar that opens) fires no observer, so the box is checked often too.
const BOUNDS_POLL_MS = 250;

/** The mounted readers of the desktop state; a failed close makes them read it again. */
const readers = new Set<() => void>();

/** Follow the built-in browser's state; `loaded` turns true once the first state arrives. */
function useBrowserState(bridge: BrowserBridge): { state: BrowserState; loaded: boolean } {
  const [value, setValue] = React.useState({ state: EMPTY_BROWSER, loaded: false });
  React.useEffect(() => {
    let live = true;
    const stop = bridge.onChanged((raw) =>
      setValue({ state: parseBrowserState(raw), loaded: true }),
    );
    const read = () =>
      void bridge
        .state()
        .then((raw) => live && setValue({ state: parseBrowserState(raw), loaded: true }))
        .catch(() => undefined);
    read();
    readers.add(read);
    return () => {
      live = false;
      readers.delete(read);
      stop();
      // A hidden tab hears no changes, so it reads the state again before it acts on it.
      setValue((v) => ({ ...v, loaded: false }));
    };
  }, [bridge]);
  return value;
}

/** Send the page box's place to the desktop app while the tab shows, and null when it hides. */
function usePageBounds(
  bridge: BrowserBridge,
  box: React.RefObject<HTMLDivElement | null>,
  shown: boolean,
) {
  React.useLayoutEffect(() => {
    let last: BrowserBounds | null = null;
    const send = (next: BrowserBounds | null) => {
      if (sameBounds(last, next)) return;
      last = next;
      void bridge.setBounds(next).catch(() => undefined);
    };
    const el = box.current;
    if (!shown || !el) {
      send(null);
      return;
    }
    const measure = () => send(boundsOf(el.getBoundingClientRect()));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    window.addEventListener("resize", measure);
    const timer = window.setInterval(measure, BOUNDS_POLL_MS);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
      window.clearInterval(timer);
      void bridge.setBounds(null).catch(() => undefined);
    };
  }, [bridge, box, shown]);
}

/** The zoom steps, inside the range that the desktop app allows. */
const ZOOM_LEVELS = [0.5, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 2];

const PAGE_SIZES = {
  full: null,
  tablet: { width: 768, height: 1024 },
  phone: { width: 390, height: 844 },
} as const;

type PageSize = keyof typeof PAGE_SIZES;

/** One submenu of the More menu: the present choice on its row, and a check on it inside. */
function ChoiceMenu({
  label,
  choices,
  value,
  onChoose,
}: {
  label: string;
  choices: Array<{ id: string; label: string; disabled?: boolean }>;
  value: string;
  onChoose: (id: string) => void;
}) {
  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger>
        <span className="flex-1 truncate text-start">{label}</span>
        <span className="text-muted-foreground">{choices.find((c) => c.id === value)?.label}</span>
        <CaretRight aria-hidden className="size-3 text-muted-foreground rtl:-scale-x-100" />
      </DropdownMenuSubTrigger>
      <DropdownMenuSubContent>
        {choices.map((choice) => (
          <DropdownMenuItem
            key={choice.id}
            disabled={choice.disabled}
            onSelect={() => onChoose(choice.id)}
          >
            <span className="flex-1 text-start">{choice.label}</span>
            <Check
              aria-hidden
              className={cn("size-4 shrink-0 text-primary", choice.id !== value && "invisible")}
            />
          </DropdownMenuItem>
        ))}
      </DropdownMenuSubContent>
    </DropdownMenuSub>
  );
}

// Only portal content on the body counts, so a list inside the page layout never hides the page.
const FLOATING = [
  'body > [data-radix-popper-content-wrapper] :is([role="menu"], [role="listbox"], [role="dialog"])',
  'body > :is([role="dialog"], [role="alertdialog"])',
].join(", ");

/**
 * Whether any app menu or dialog is open. Radix mounts them in portals on the body, and the
 * native page draws over every web element, so the page must hide while one shows.
 */
function useFloatingOpen(): boolean {
  const [open, setOpen] = React.useState(false);
  React.useEffect(() => {
    const check = () => setOpen(document.querySelector(FLOATING) !== null);
    check();
    const observer = new MutationObserver(check);
    observer.observe(document.body, { childList: true });
    return () => observer.disconnect();
  }, []);
  return open;
}

const STRIP = "bg-[var(--surface-3)] dark:bg-[var(--surface-2)]";
const TOOLBAR = "bg-[var(--surface-1)]";

type Run = (command: BrowserCommand) => void;

/** Pages whose tab opened behind. Such a tab knows its page before its first show, so it closes when the page is gone. */
const openedBehind = new Set<string>();

/** The chances to put the cursor in the address bar that are used: one for each new tab, by page id, and one for each tab key in a page. */
const greeted = new Set<string>();

/** Whether the user types somewhere, such as in the chat box. */
const typing = () =>
  document.activeElement?.matches("input, textarea, [contenteditable='true']") === true;

/** Pages that the user closed here and the desktop app still lists. The pane treats them as gone. */
export const closing = new Set<string>();

/** Browser tabs that the user just opened, by tab id. Such a tab asks for a new page and takes no open one. */
const fresh = new Set<string>();

/** Note that the user opened this Browser tab from an Overview tab. */
export const markFreshBrowserTab = (id: string) => void fresh.add(id);

/**
 * Keep this Browser tab bound to one page of the built-in browser, and give every
 * other page its own tab: popups, new-tab keys and the agent's pages open as tabs of the pane.
 *
 * The desktop app owns the active page. A tab selects its page only once, when it shows. After
 * that, a change of the active page moves the pane to that page's tab, and never back.
 */
function usePageBinding(
  bridge: BrowserBridge,
  state: BrowserState,
  loaded: boolean,
  shown: boolean,
  tab: OpenTab,
  ctx: TabContext,
) {
  const latest = React.useRef(ctx);
  React.useLayoutEffect(() => {
    latest.current = ctx;
  });
  // Pages this tab showed, pages handed to new tabs, and whether a new page is on its way.
  const seen = React.useRef(new Set<string>());
  const handed = React.useRef(new Set<string>());
  const asked = React.useRef(false);
  // The pages that were open when a fresh tab asked for its own; null before it asks.
  const before = React.useRef<ReadonlySet<string> | null>(null);
  // The last active page that this tab knew since it showed; undefined until it has its own page.
  const active = React.useRef<string | null | undefined>(undefined);
  React.useEffect(
    () => () => {
      active.current = undefined;
      asked.current = false;
    },
    [shown],
  );

  React.useEffect(() => {
    if (!shown || !loaded) return;
    const c = latest.current;
    for (const id of closing) if (!state.tabs.some((p) => p.tabId === id)) closing.delete(id);
    const pages = state.tabs.filter((p) => !closing.has(p.tabId));
    const ids = new Set(pages.map((p) => p.tabId));
    const ref = tab.ref;
    if (ref && (seen.current.has(ref) || openedBehind.has(ref)) && !ids.has(ref)) {
      c.closeTab?.(tab.id);
      return;
    }
    const claimed = new Set(
      (c.tabRefs?.("browser") ?? []).filter((r): r is string => r !== null && ids.has(r)),
    );
    for (const id of handed.current) if (claimed.has(id) || !ids.has(id)) handed.current.delete(id);
    let mine = ref && ids.has(ref) ? ref : null;
    if (!mine && fresh.has(tab.id)) {
      if (before.current === null) {
        before.current = ids;
        // With no new page (the browser is full), the tab takes an open one as before.
        const failed = () => {
          fresh.delete(tab.id);
          for (const read of readers) read();
        };
        void bridge.command({ type: "new" }).then((r) => r.error && failed(), failed);
      }
      const old = before.current;
      // The other pages wait too, or one of them would take this tab.
      if (!pages.some((p) => !old.has(p.tabId) && !claimed.has(p.tabId))) return;
      for (const id of old) handed.current.add(id);
    }
    if (!mine) {
      const free = pages.filter((p) => !claimed.has(p.tabId) && !handed.current.has(p.tabId));
      const pick = free.find((p) => p.active) ?? free[0];
      if (pick) {
        mine = pick.tabId;
        asked.current = false;
        c.setTabRef?.(tab.id, mine);
        claimed.add(mine);
      } else if (!asked.current) {
        asked.current = true;
        void bridge.command({ type: "new" }).catch(() => undefined);
      }
    }
    const now = state.tabs.find((p) => p.active)?.tabId ?? null;
    // The page that the desktop app made active since the last state. A state from before
    // this tab's own select still names the old page, so it is no change.
    let front: string | null = null;
    if (mine) {
      seen.current.add(mine);
      if (fresh.delete(tab.id)) for (const id of before.current ?? []) handed.current.delete(id);
    }
    // While the active page waits for its close, the desktop app has not chosen the next one yet.
    if (mine && !(now && closing.has(now))) {
      if (active.current !== undefined) front = now === active.current || now === mine ? null : now;
      else if (now !== mine)
        void bridge.command({ type: "select", tabId: mine }).catch(() => undefined);
      active.current = now;
    }
    for (const { tabId } of pages) {
      if (tabId === mine || tabId === front) continue;
      if (claimed.has(tabId) || handed.current.has(tabId)) continue;
      handed.current.add(tabId);
      openedBehind.add(tabId);
      c.openTab?.("browser", tabId, true);
    }
    if (front) c.openTab?.("browser", front);
  }, [bridge, state, loaded, shown, tab.id, tab.ref]);
}

/**
 * The Chrome-style address bar: the host strong and the rest muted until the cursor is in it.
 * It always shows the page's address, except while it holds text that the user typed.
 */
function Omnibox({
  url,
  onNavigate,
  inputRef,
}: {
  url: string;
  onNavigate: (url: string) => void;
  inputRef: React.RefObject<HTMLInputElement | null>;
}) {
  const [focused, setFocused] = React.useState(false);
  // The user's own text; null while there is none.
  const [typed, setTyped] = React.useState<string | null>(null);
  const address = typed ?? addressText(url);
  // A page can arrive while the cursor waits here, as a home page does. The next key must
  // replace its address, as after a click in the bar. An emptied bar holds no text to keep.
  React.useLayoutEffect(() => setTyped((text) => text || null), [url]);
  React.useLayoutEffect(() => {
    const input = inputRef.current;
    if (typed === null && input && document.activeElement === input) input.select();
  }, [url, typed, inputRef]);
  // Another tab comes in front: a hidden bar has no cursor, and the browser may send no blur for it.
  React.useLayoutEffect(
    () => () => {
      setFocused(false);
      setTyped(null);
    },
    [],
  );
  const parts = focused || typed !== null ? null : splitAddress(url);
  const go = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const next = address.trim();
    if (!next) return;
    setTyped(null);
    (document.activeElement as HTMLElement | null)?.blur();
    onNavigate(next);
  };
  return (
    <form
      dir="ltr"
      onSubmit={go}
      className={cn(
        "flex h-[34px] min-w-0 flex-1 items-center gap-2 ps-1 pe-1.5 text-foreground",
        STRIP,
      )}
    >
      <span className="grid size-7 shrink-0 place-items-center text-muted-foreground">
        {typed === null && url.startsWith("https:") ? (
          <Lock aria-hidden className="size-3.5" />
        ) : (
          <Info aria-hidden className="size-3.5" />
        )}
      </span>
      <div className="relative min-w-0 flex-1">
        <input
          ref={inputRef}
          value={address}
          onChange={(event) => setTyped(event.target.value)}
          onFocus={(event) => {
            setFocused(true);
            event.currentTarget.select();
          }}
          onBlur={() => {
            setFocused(false);
            setTyped(null);
          }}
          placeholder={msg("agent.browser.address")}
          aria-label={msg("agent.browser.address")}
          spellCheck={false}
          autoCapitalize="off"
          autoCorrect="off"
          className={cn(
            "h-7 w-full bg-transparent text-[13px] outline-none placeholder:text-muted-foreground",
            parts && "text-transparent",
          )}
        />
        {parts && (
          <span
            aria-hidden
            className="pointer-events-none absolute inset-0 flex items-center truncate text-[13px]"
          >
            <span className="text-foreground">{parts.host}</span>
            <span className="text-muted-foreground">{parts.rest}</span>
          </span>
        )}
      </div>
      {url && url !== "about:blank" && (
        <CopyButton
          type="button"
          text={url}
          ariaLabel={msg("agent.browser.copy_url")}
          copiedAriaLabel={msg("agent.browser.copied")}
          className="rounded-none"
        />
      )}
    </form>
  );
}

function BrowserPane({
  bridge,
  shown,
  tab,
  ctx,
}: {
  bridge: BrowserBridge;
  shown: boolean;
  tab: OpenTab;
  ctx: TabContext;
}) {
  const { state, loaded } = useBrowserState(bridge);
  const { browserHome } = useDevicePrefs();
  // Before the binding asks for a new page. The desktop app keeps it, because Cmd+T inside a
  // page never reaches this window. It can also hold an old one, so each mount sends an empty page too.
  const homeSent = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (homeSent.current === browserHome) return;
    homeSent.current = browserHome;
    void bridge.command({ type: "home", url: browserHome }).catch(() => undefined);
  }, [bridge, browserHome]);
  usePageBinding(bridge, state, loaded, shown, tab, ctx);
  const box = React.useRef<HTMLDivElement>(null);
  const frame = React.useRef<HTMLDivElement>(null);
  const [size, setSize] = React.useState<PageSize>("full");
  // The free width when the menu opened: a preset that does not fit would show another size than its name.
  const [room, setRoom] = React.useState(0);
  const [menuOpen, setMenuOpen] = React.useState(false);
  const [importOpen, setImportOpen] = React.useState(false);
  const [importStart, setImportStart] = React.useState<ImportScreen>("choose");
  const [clearOpen, setClearOpen] = React.useState(false);
  const [cardHidden, setCardHidden] = React.useState(false);
  const [info, refreshInfo] = useImportInfo(bridge);
  const canImport =
    Boolean(bridge.importInfo && bridge.importSites && bridge.importRun) &&
    info?.supported === true;
  const canClear = Boolean(bridge.clearData);
  const cardShown =
    canImport &&
    info?.prompt === true &&
    (info.sources?.length ?? 0) > 0 &&
    !importOpen &&
    !cardHidden;
  // The page is a native view over the window, so it hides while a menu, card or dialog must show.
  const floating = useFloatingOpen();
  const covered = menuOpen || importOpen || clearOpen || floating;
  const overlay = covered || cardShown;
  const page = tab.ref ? (state.tabs.find((t) => t.tabId === tab.ref) ?? null) : null;
  // A tab with no page yet shows the New tab page here, not the browser's empty white page.
  const blank = !page || !pageLabel(page);
  // Until the desktop app selects this tab's page, it would draw another tab's page in the box.
  usePageBounds(bridge, box, shown && !overlay && !blank && page?.active === true);
  const addressBar = React.useRef<HTMLInputElement>(null);
  // The user's new tab takes the cursor when it shows. A menu that opened the tab gives the cursor
  // back as it closes, so the tab waits for that. The import card has no use for the cursor, so
  // nothing waits for the card: the cursor would jump when the card closes.
  const greet = shown && !covered && blank && page?.active === true ? page.tabId : null;
  const uninvited = page?.agent === true || page?.addressed === true;
  React.useEffect(() => {
    if (!greet || greeted.has(greet)) return;
    greeted.add(greet);
    if (!uninvited && !typing()) addressBar.current?.focus();
  }, [greet, uninvited]);
  // The user pressed the key in a page, so the cursor in the chat box is an old one. The desktop
  // app sends the next keys to this window, and they must not go to the chat. So this waits for
  // nothing; an open dialog keeps the cursor by itself.
  const ask = shown && page?.active === true ? state.typeIn : null;
  const askTab = ask && ask.tabId === page?.tabId ? ask.tabId : null;
  const askKey = askTab && `${askTab} ${ask?.turn}`;
  React.useEffect(() => {
    if (!askTab || !askKey || greeted.has(askKey)) return;
    // The key is also the one chance of its new tab.
    greeted.add(askKey).add(askTab);
    addressBar.current?.focus();
  }, [askTab, askKey]);

  const run = React.useCallback<Run>(
    (command) => void bridge.command(command).catch(() => undefined),
    [bridge],
  );
  // The menu must hide the native page before it opens: an effect would run a frame too late.
  const hidePage = React.useCallback(
    () => void bridge.setBounds(null).catch(() => undefined),
    [bridge],
  );
  const onMenuOpenChange = (open: boolean) => {
    if (open) {
      hidePage();
      setRoom(frame.current?.getBoundingClientRect().width ?? 0);
    }
    setMenuOpen(open);
  };
  const promptAction = React.useCallback(
    (action: "snooze" | "dismiss") => {
      setCardHidden(true);
      void bridge.importPrompt?.(action).then(refreshInfo, () => undefined);
    },
    [bridge, refreshInfo],
  );
  const snooze = React.useCallback(() => promptAction("snooze"), [promptAction]);
  const hideCard = React.useCallback(() => setCardHidden(true), []);
  const openImport = (start: ImportScreen) => {
    hidePage();
    setCardHidden(true);
    setImportStart(start);
    setImportOpen(true);
  };
  // Chrome's tab keys work while the pane has focus; the page itself sends them from the desktop app.
  const onKeyDown = (event: React.KeyboardEvent) => {
    // React also sends the keys of the pane's dialogs and menus here, which are not in its DOM.
    if (!event.currentTarget.contains(event.target as Node)) return;
    const mac = /Mac/.test(navigator.platform);
    const command = tabShortcut({
      key: event.key,
      primary: mac ? event.metaKey : event.ctrlKey,
      ctrlKey: event.ctrlKey,
      shiftKey: event.shiftKey,
      altKey: event.altKey,
    });
    if (!command) return;
    event.preventDefault();
    event.stopPropagation();
    run(command);
  };

  const preset = blank ? null : PAGE_SIZES[size];
  // The desktop app shows the agent's page at 100 %, because the agent clicks by the page's own pixels.
  const zoom = !blank && page.active && state.driving !== page.tabId ? page.zoom : null;

  return (
    <div className="relative flex min-h-0 flex-1 flex-col" onKeyDown={onKeyDown}>
      <div dir="ltr" className={cn("flex h-11 shrink-0 items-center gap-1 px-2", TOOLBAR)}>
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          aria-label={msg("agent.browser.back")}
          disabled={!state.canGoBack}
          onClick={() => run({ type: "back" })}
        >
          <ArrowLeft aria-hidden />
        </Button>
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          aria-label={msg("agent.browser.forward")}
          disabled={!state.canGoForward}
          onClick={() => run({ type: "forward" })}
        >
          <ArrowRight aria-hidden />
        </Button>
        {page?.loading ? (
          <Button
            type="button"
            size="icon-xs"
            variant="ghost"
            aria-label={msg("agent.browser.stop_loading")}
            onClick={() => run({ type: "stop" })}
          >
            <X aria-hidden />
          </Button>
        ) : (
          <Button
            type="button"
            size="icon-xs"
            variant="ghost"
            aria-label={msg("agent.browser.reload")}
            disabled={!page}
            onClick={() => run({ type: "reload" })}
          >
            <ArrowClockwise aria-hidden />
          </Button>
        )}
        <Omnibox
          url={page?.url ?? ""}
          onNavigate={(url) => run({ type: "navigate", url })}
          inputRef={addressBar}
        />
        {(canImport || canClear || !blank) && (
          <DropdownMenu open={menuOpen} onOpenChange={onMenuOpenChange}>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                size="icon-xs"
                variant="ghost"
                aria-label={msg("agent.browser.more")}
              >
                <DotsThree aria-hidden />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {zoom !== null && (
                <ChoiceMenu
                  label={msg("agent.browser.zoom")}
                  value={String(zoom)}
                  choices={ZOOM_LEVELS.map((level) => ({
                    id: String(level),
                    label: `${Math.round(level * 100)}%`,
                  }))}
                  onChoose={(level) => run({ type: "zoom", factor: Number(level) })}
                />
              )}
              {!blank && (
                <ChoiceMenu
                  label={msg("agent.browser.page_size")}
                  value={size}
                  choices={[
                    { id: "full", label: msg("agent.browser.page_size.full") },
                    {
                      id: "tablet",
                      label: msg("agent.browser.page_size.tablet"),
                      disabled: room < PAGE_SIZES.tablet.width,
                    },
                    {
                      id: "phone",
                      label: msg("agent.browser.page_size.phone"),
                      disabled: room < PAGE_SIZES.phone.width,
                    },
                  ]}
                  onChoose={(id) => setSize(id as PageSize)}
                />
              )}
              {!blank && (canImport || canClear) && <DropdownMenuSeparator />}
              {canImport && (
                <DropdownMenuItem onSelect={() => openImport("choose")}>
                  <UploadSimple aria-hidden className="size-4 shrink-0 text-muted-foreground" />
                  {msg("agent.browser.menu_import")}
                </DropdownMenuItem>
              )}
              {canClear && (
                <DropdownMenuItem
                  onSelect={() => {
                    hidePage();
                    setClearOpen(true);
                  }}
                >
                  <Eraser aria-hidden className="size-4 shrink-0 text-muted-foreground" />
                  {msg("agent.browser.menu_clear")}
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {page && state.driving === page.tabId ? (
        <div
          role="status"
          className={cn(
            "flex h-[38px] shrink-0 items-center gap-2.5 border-y border-border px-3 text-[13px] text-muted-foreground",
            TOOLBAR,
          )}
        >
          <span className="grid size-[18px] shrink-0 place-items-center bg-primary-fill text-white">
            <Sparkle aria-hidden className="size-3" />
          </span>
          <span className="min-w-0 flex-1 truncate">{msg("agent.browser.using_tab")}</span>
          <button
            type="button"
            className="border border-border px-3 py-1 text-[12.5px] text-foreground hover:bg-accent"
            onClick={() => run({ type: "takeover", tabId: page.tabId })}
          >
            {msg("agent.browser.take_over")}
          </button>
          <button
            type="button"
            className="border border-primary-fill bg-primary-fill px-3 py-1 text-[12.5px] text-white hover:opacity-90"
            onClick={() => run({ type: "stop-agent" })}
          >
            {msg("agent.browser.stop_agent")}
          </button>
        </div>
      ) : (
        <div aria-hidden className="h-px shrink-0 bg-border" />
      )}
      <div ref={frame} className="flex min-h-0 flex-1 items-center justify-center">
        <div
          ref={box}
          data-browser-page
          className="relative flex size-full max-h-full max-w-full flex-col"
          style={preset ?? undefined}
        >
          {blank && (
            <EmptyState
              icon={Globe}
              text={msg("artifacts.new_tab")}
              description={msg("agent.browser.empty")}
            />
          )}
        </div>
      </div>
      {cardShown && info && (
        <ImportCard onImport={() => openImport("list")} onSnooze={snooze} onTimeout={hideCard} />
      )}
      {canImport && info && (
        <ImportDialog
          bridge={bridge}
          info={info}
          open={importOpen}
          start={importStart}
          onOpenChange={setImportOpen}
          onChanged={refreshInfo}
        />
      )}
      {canClear && (
        <ClearDataDialog
          bridge={bridge}
          open={clearOpen}
          onOpenChange={setClearOpen}
          onCleared={refreshInfo}
        />
      )}
    </div>
  );
}

function BrowserBody({ active, ctx, tab }: TabProps) {
  const bridge = React.useMemo(browserBridge, []);
  if (!bridge) return <EmptyState icon={Globe} text={msg("agent.browser.unavailable")} />;
  // The first Browser tab has the same id in every chat, so the chat keys its page binding.
  return <BrowserPane key={ctx.paneChat} bridge={bridge} shown={active} tab={tab} ctx={ctx} />;
}

/** The icon of the page's site, or the globe when there is none or it does not draw. */
function SiteIcon({ icon }: { icon: string | null }) {
  const [broken, setBroken] = React.useState<string | null>(null);
  if (!icon || icon === broken) return <Globe className="size-3.5 shrink-0" aria-hidden />;
  return (
    <img
      src={icon}
      alt=""
      draggable={false}
      onError={() => setBroken(icon)}
      // Many site icons are dark on a clear background, so the dark theme puts a light tile behind them.
      className="size-3.5 shrink-0 object-contain dark:bg-foreground/85"
    />
  );
}

/** The icon and the title come from one state of the page, so they always name the same site. */
function PageName({ bridge, pageId }: { bridge: BrowserBridge; pageId: string | null }) {
  const { state } = useBrowserState(bridge);
  const page = pageId ? state.tabs.find((t) => t.tabId === pageId) : undefined;
  const name = page ? pageLabel(page) : "";
  return (
    <>
      <SiteIcon icon={(name && page?.icon) || null} />
      <span className="max-w-40 truncate">
        {name || msg(page || !pageId ? "artifacts.new_tab" : "agent.browser.tab")}
      </span>
    </>
  );
}

function BrowserLabel({ tab }: TabProps) {
  const bridge = React.useMemo(browserBridge, []);
  if (bridge) return <PageName bridge={bridge} pageId={tab.ref} />;
  return (
    <>
      <Globe className="size-3.5 shrink-0" aria-hidden />
      {msg("agent.browser.tab")}
    </>
  );
}

/** Closing a Browser tab closes its page. */
function closePage(tab: OpenTab) {
  fresh.delete(tab.id);
  const bridge = browserBridge();
  const id = tab.ref;
  if (!id || !bridge) return;
  openedBehind.delete(id);
  closing.add(id);
  // A page that did not close gets a tab again.
  const failed = () => {
    closing.delete(id);
    for (const read of readers) read();
  };
  void bridge.command({ type: "close", tabId: id }).then((r) => r.error && failed(), failed);
}

export const browserTab: TabView = {
  name: () => msg("agent.browser.tab"),
  Label: BrowserLabel,
  Body: BrowserBody,
  onClose: closePage,
};
