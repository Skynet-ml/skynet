"use client";

/*
 * The Browser tab in a window without the desktop app (a web page, a phone or another computer), and in the
 * desktop app while the engine runs in a Linux system of WSL.
 * The engine runs the browser on its own computer, and this tab shows a page of it as pictures.
 */

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, engineWatch } from "@/features/local-engine";
import type { BrowserPage, BrowserPageEvent, BrowserPageSize } from "@/features/local-engine/types";
import { useWatch } from "@/features/thread-details";
import { isAddress, pageAddress, searchUrl } from "@/shared/lib/browser-address";
import {
  addRecentPage,
  BROWSER_VIEWPORTS,
  BROWSER_ZOOMS,
  readBrowserPrefs,
  type BrowserViewport,
} from "@/shared/lib/browser-prefs";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  ArrowClockwise,
  ArrowLeft,
  ArrowRight,
  DotsThree,
  Globe,
  HandPointing,
  Sparkle,
  Warning,
  X,
} from "@/shared/ui/icons";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { useBrowserView } from "../hooks/use-browser-view";
import { dropDownload, keepDownloadsOf, useDownloads } from "../lib/page-downloads";
import { KEY_FIELD_TEXT } from "../lib/page-input";
import { BrowserNewTab } from "./browser-new-tab";
import { ChoiceMenu, Omnibox, TOOLBAR } from "./browser-parts";
import { EmptyState } from "./empty-state";
import type { OpenTab, TabContext } from "./registry";
import { CopiedRow, DownloadRow, FileChooser, PageDialog, SelectMenu } from "./server-browser-asks";

const NO_PAGES: readonly BrowserPage[] = [];
const sizeId = (size: BrowserPageSize | null) =>
  (Object.keys(BROWSER_VIEWPORTS) as BrowserViewport[]).find((id) => {
    const each = BROWSER_VIEWPORTS[id];
    return each === size || (each?.width === size?.width && each?.height === size?.height);
  }) ?? "";

/** The address of what the user typed, as the browser of the desktop app reads it. */
function addressOf(text: string): string | null {
  if (isAddress(text)) {
    const url = pageAddress(text);
    if (url) addRecentPage(url);
    return url;
  }
  const { searchEngine, customSearchUrl } = readBrowserPrefs();
  return searchUrl(searchEngine, customSearchUrl, text);
}

const complain = (error: unknown) => void toast.error((error instanceof Error && error.message) || msg("errors.generic"));

function openPage(chatId: string, url: string): Promise<BrowserPage> {
  const { zoom, appearance, viewport } = readBrowserPrefs();
  return engineCall<BrowserPage>("browser", "openPage", {
    chatId,
    url,
    size: BROWSER_VIEWPORTS[viewport],
    colorScheme: appearance,
    zoom,
  });
}

/**
 * Open a link of the chat in the engine's browser. Null, and nothing opens, while the chat has no page there: the
 * first page can download the browser, which only the Browser tab says and starts.
 */
export async function openServerLink(chatId: string, url: string): Promise<{ id: string; live: Set<string> } | null> {
  const pages = await new Promise<readonly BrowserPage[]>((resolve, reject) => {
    const stop = engineWatch<readonly BrowserPage[]>(
      "browser",
      "watchPages",
      [chatId],
      (now) => {
        stop();
        resolve(now);
      },
      (error) => {
        stop();
        reject(error);
      },
    );
  });
  if (pages.length === 0) return null;
  const { id } = await openPage(chatId, url);
  return { id, live: new Set([...pages.map((page) => page.id), id]) };
}

/**
 * Keep this tab bound to one page of the chat. A page that no tab shows, such as one that the agent opened, gets its
 * own tab behind this one. `takeFresh` tells once that the user just opened this tab: such a tab takes no open page.
 */
function usePages(chatId: string, tab: OpenTab, ctx: TabContext, active: boolean, takeFresh: () => boolean) {
  const pages = useWatch<readonly BrowserPage[]>("browser", "watchPages", [chatId]);
  const list = pages.value;
  /** The last page of this tab that was in the list. */
  const held = React.useRef<string | null>(null);
  /** Only the first list can hold a page for a tab without one: null until the tab is known to be fresh or not. */
  const claims = React.useRef<boolean | null>(null);
  /** This tab opens a page, and no list has it yet. */
  const waiting = React.useRef(false);
  const gone = React.useRef(false);
  const stopCheck = React.useRef<(() => void) | null>(null);
  const host = React.useRef(ctx);
  React.useLayoutEffect(() => {
    host.current = ctx;
  });
  React.useEffect(() => {
    gone.current = false;
    return () => {
      gone.current = true;
      stopCheck.current?.();
    };
  }, []);
  React.useEffect(() => {
    claims.current ??= !takeFresh();
  });
  React.useEffect(() => {
    if (list) keepDownloadsOf(chatId, list);
  }, [chatId, list]);
  React.useEffect(() => {
    if (!list) return;
    const { setTabRef, closeTab, openTab, tabRefs } = host.current;
    if (tab.ref !== null) {
      if (list.some((page) => page.id === tab.ref)) {
        held.current = tab.ref;
        waiting.current = false;
        stopCheck.current?.();
      } else if (!waiting.current) {
        if (held.current === tab.ref) closeTab?.(tab.id);
        else setTabRef?.(tab.id, null);
      }
    }
    // Only the tab in front hands out pages, or two tabs would take the same one.
    if (!active || (tab.ref === null && waiting.current)) return;
    const taken = new Set(tabRefs?.("browser"));
    const free = list.filter((page) => page.id !== tab.ref && !taken.has(page.id));
    if (tab.ref === null && claims.current) {
      const own = free.shift();
      if (own) setTabRef?.(tab.id, own.id);
    }
    claims.current = false;
    for (const page of free) openTab?.("browser", page.id, true);
  }, [list, tab.id, tab.ref, active]);

  const open = async (url: string) => {
    if (waiting.current) return;
    waiting.current = true;
    try {
      const page = await openPage(chatId, url);
      // Another chat can have a tab with the same id. The page keeps its chat, which shows it later.
      if (gone.current) return;
      host.current.setTabRef?.(tab.id, page.id);
      // A page that closed before a list had it is in no later list, and the tab would wait for it. A new watch
      // starts with a list that is younger than the page.
      const stop = engineWatch<readonly BrowserPage[]>(
        "browser",
        "watchPages",
        [chatId],
        (now) => {
          if (waiting.current && now.some((each) => each.id === page.id)) return;
          stop();
          if (!waiting.current) return;
          waiting.current = false;
          host.current.setTabRef?.(tab.id, null);
        },
        // The list of this tab reports a failure.
        () => {},
      );
      stopCheck.current = stop;
    } catch (error) {
      waiting.current = false;
      if (!gone.current) complain(error);
    }
  };
  return { list: list ?? NO_PAGES, loading: !list && !pages.failed, failed: pages.failed, retry: pages.retry, open };
}

/** The page is not there. The engine says why, and only the user starts it again. */
function Ended({
  ended,
  onRetry,
}: {
  ended: Extract<BrowserPageEvent, { type: "ended" }>;
  onRetry: () => void;
}) {
  const text =
    ended.reason === "setup"
      ? msg(ended.need === "sandbox" ? "agent.browser.setup_sandbox" : "agent.browser.setup_libraries")
      : msg(
          ended.reason === "unavailable"
            ? "agent.browser.not_ready"
            : ended.reason === "closed"
              ? "agent.browser.page_closed"
              : "agent.browser.page_lost",
        );
  return (
    <div role="status" className="absolute inset-0 z-10 flex flex-col overflow-auto bg-background">
      <EmptyState
        icon={Warning}
        text={text}
        description={ended.reason === "unavailable" ? ended.message : undefined}
        action={msg("artifacts.retry")}
        onAction={onRetry}
      />
      {ended.reason === "setup" && (
        <pre dir="ltr" className="mx-4 mb-4 shrink-0 overflow-auto border border-border p-3 text-start text-xs select-text">
          {ended.command}
        </pre>
      )}
    </div>
  );
}

export function ServerBrowser({
  chatId,
  tab,
  ctx,
  active,
  takeFresh,
}: {
  chatId: string;
  tab: OpenTab;
  ctx: TabContext;
  active: boolean;
  /** True once for a tab that the user just opened: it starts empty. */
  takeFresh: () => boolean;
}) {
  const { list, loading, failed, retry: readAgain, open } = usePages(chatId, tab, ctx, active, takeFresh);
  const page = list.find((each) => each.id === tab.ref) ?? null;
  const shown = active && ctx.shown !== false;
  const { view, mine, box, canvas, keys, send, input, steer, change, retry } = useBrowserView(
    chatId,
    shown && page ? page.id : null,
    page?.size === null,
    (id) => ctx.openTab?.("browser", id),
  );
  const downloads = useDownloads(chatId).filter((each) => each.pageId === page?.id);
  const address = React.useRef<HTMLInputElement>(null);
  const [clearing, setClearing] = React.useState<"ask" | "busy" | null>(null);

  const { control, viewport, menu, chooser, ended } = view;
  const controller = control?.controller;
  const canSteer = Boolean(control?.canOperate) && (mine || controller === "unclaimed");
  const go = (text: string) => {
    const url = addressOf(text);
    if (!url) return void toast.error(msg("errors.generic"));
    if (page) steer({ type: "navigate", url });
    else void open(url);
  };
  const adjust = (method: "adjustPage" | "resizePage", value: unknown) => {
    if (page) void engineCall("browser", method, chatId, page.id, value).catch(complain);
  };
  const clear = async () => {
    if (!page) return;
    setClearing("busy");
    try {
      await engineCall("browser", "adjustPage", chatId, page.id, { clear: "cookies" });
      await engineCall("browser", "adjustPage", chatId, page.id, { clear: "cache" });
      toast.success(msg("agent.browser.clear_done"));
    } catch (error) {
      complain(error);
    }
    setClearing(null);
  };

  const closeMenu = () => {
    change(() => ({ menu: null }));
    keys.current?.focus({ preventScroll: true });
  };
  const onPointer = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (event.type === "pointerdown") {
      event.currentTarget.setPointerCapture?.(event.pointerId);
      // A finger opens the keyboard only for a place that takes text.
      if (event.pointerType !== "touch" && mine) {
        event.preventDefault();
        keys.current?.focus({ preventScroll: true });
      }
    }
    input.pointer(event.nativeEvent);
  };
  const onKey = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing) return;
    // The page takes Tab and Escape, so the keyboard needs one way out.
    if (event.type === "keydown" && event.key === "Escape" && event.shiftKey) {
      input.releaseKeys();
      address.current?.focus();
      return;
    }
    if (!input.key(event.type === "keydown" ? "down" : "up", event.nativeEvent)) return;
    event.preventDefault();
    event.stopPropagation();
  };
  const readField = (field: HTMLTextAreaElement, inputType: string) => {
    input.field(field.value, inputType);
    field.value = KEY_FIELD_TEXT;
    field.setSelectionRange(KEY_FIELD_TEXT.length, KEY_FIELD_TEXT.length);
  };

  let empty: React.ReactNode = null;
  if (failed)
    empty = (
      <EmptyState icon={Globe} text={msg("errors.generic")} action={msg("artifacts.retry")} onAction={readAgain} />
    );
  else if (loading || (tab.ref !== null && !page)) empty = <LoadingState name="engine-browser" />;
  else if (!page)
    empty = (
      <>
        <p className="shrink-0 border-b border-border px-3 py-2 text-xs text-muted-foreground">
          {msg("agent.browser.first_download")}
        </p>
        <BrowserNewTab onOpen={go} />
      </>
    );

  const status =
    controller === "agent"
      ? msg("agent.browser.using_tab")
      : controller === "another-viewer"
        ? msg("agent.browser.other_controls")
        : controller === "unclaimed"
          ? msg("agent.browser.nobody_controls")
          : mine
            ? msg("agent.browser.you_control")
            : null;

  return (
    <div data-browser-pane className="flex min-h-0 flex-1 flex-col">
      <div dir="ltr" className={cn("flex h-11 shrink-0 items-center gap-1 px-2", TOOLBAR)}>
        <TooltipButton tooltip={msg("agent.browser.back")}>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={msg("agent.browser.back")}
            disabled={!canSteer || !page?.canGoBack}
            onClick={() => steer({ type: "history", delta: -1 })}
          >
            <ArrowLeft className="size-4" aria-hidden />
          </Button>
        </TooltipButton>
        <TooltipButton tooltip={msg("agent.browser.forward")}>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={msg("agent.browser.forward")}
            disabled={!canSteer || !page?.canGoForward}
            onClick={() => steer({ type: "history", delta: 1 })}
          >
            <ArrowRight className="size-4" aria-hidden />
          </Button>
        </TooltipButton>
        <TooltipButton tooltip={msg(page?.state === "loading" ? "agent.browser.stop_loading" : "agent.browser.reload")}>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={msg(page?.state === "loading" ? "agent.browser.stop_loading" : "agent.browser.reload")}
            disabled={!canSteer}
            onClick={() => steer({ type: page?.state === "loading" ? "stopLoading" : "reload" })}
          >
            {page?.state === "loading" ? (
              <X className="size-4" aria-hidden />
            ) : (
              <ArrowClockwise className="size-4" aria-hidden />
            )}
          </Button>
        </TooltipButton>
        <fieldset disabled={page ? !canSteer : loading || failed} className="contents">
          <Omnibox url={page?.url ?? ""} onNavigate={go} inputRef={address} />
        </fieldset>
        {page && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon-xs" aria-label={msg("agent.browser.more")} disabled={!canSteer}>
                <DotsThree className="size-4" aria-hidden />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="min-w-56">
              <ChoiceMenu
                label={msg("agent.browser.zoom")}
                choices={BROWSER_ZOOMS.map((level) => ({ id: String(level), label: `${Math.round(level * 100)}%` }))}
                value={String(page.zoom)}
                onChoose={(id) => adjust("adjustPage", { zoom: Number(id) })}
              />
              <ChoiceMenu
                label={msg("agent.browser.page_size")}
                choices={[
                  { id: "full", label: msg("agent.browser.page_size.full") },
                  { id: "tablet", label: msg("agent.browser.page_size.tablet") },
                  { id: "phone", label: msg("agent.browser.page_size.phone") },
                ]}
                value={sizeId(page.size)}
                onChoose={(id) => adjust("resizePage", BROWSER_VIEWPORTS[id as BrowserViewport])}
              />
              <ChoiceMenu
                label={msg("agent.browser.color_scheme")}
                choices={[
                  { id: "system", label: msg("settings.account.theme.system") },
                  { id: "light", label: msg("settings.account.theme.light") },
                  { id: "dark", label: msg("settings.account.theme.dark") },
                ]}
                value={page.colorScheme}
                onChoose={(id) => adjust("adjustPage", { colorScheme: id })}
              />
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => adjust("adjustPage", { hardReload: true })}>
                {msg("agent.browser.hard_reload")}
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => setClearing("ask")}>{msg("agent.browser.menu_clear")}</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {page && status ? (
        <div
          role="status"
          className={cn(
            "flex h-[38px] shrink-0 items-center gap-2.5 border-y border-border px-3 text-[13px] text-muted-foreground",
            TOOLBAR,
          )}
        >
          <span
            aria-hidden
            className={cn(
              "grid size-[18px] shrink-0 place-items-center",
              controller === "agent" && "bg-primary-fill text-white",
            )}
          >
            {controller === "agent" ? <Sparkle className="size-3" /> : <HandPointing className="size-4" />}
          </span>
          <span className="min-w-0 flex-1 truncate">{status}</span>
          {control?.canOperate && controller !== "another-viewer" && (
            <button
              type="button"
              onClick={() => send({ type: mine ? "releaseControl" : "takeControl" })}
              className="shrink-0 border border-border px-3 py-1 text-[12.5px] text-foreground hover:bg-accent"
            >
              {msg(mine ? "agent.browser.release_control" : "agent.browser.take_over")}
            </button>
          )}
        </div>
      ) : (
        <div aria-hidden className="h-px shrink-0 bg-border" />
      )}
      {empty && <div className="flex min-h-0 flex-1 flex-col overflow-auto">{empty}</div>}
      <div
        ref={box}
        data-browser-page
        className={cn(
          "relative min-h-0 flex-1 overflow-hidden [container-type:size] focus-within:ring-2 focus-within:ring-ring focus-within:ring-inset",
          empty && "hidden",
        )}
      >
        <canvas
          ref={canvas}
          aria-label={page?.title || page?.url || msg("agent.browser.tab")}
          role="img"
          className="size-full touch-none object-contain"
          onPointerDown={onPointer}
          onPointerMove={onPointer}
          onPointerUp={onPointer}
          onPointerCancel={onPointer}
          onContextMenu={(event) => event.preventDefault()}
          onMouseUp={(event) => {
            // The side buttons of a mouse go back and forward.
            if (canSteer && event.button === 3) steer({ type: "history", delta: -1 });
            if (canSteer && event.button === 4) steer({ type: "history", delta: 1 });
          }}
        />
        <textarea
          ref={keys}
          dir="ltr"
          className="sr-only"
          aria-label={msg("agent.browser.page_keys")}
          defaultValue={KEY_FIELD_TEXT}
          disabled={!mine}
          autoCapitalize="off"
          autoComplete="off"
          autoCorrect="off"
          spellCheck={false}
          onKeyDown={onKey}
          onKeyUp={onKey}
          onBlur={() => input.releaseKeys()}
          onInput={(event) => {
            const native = event.nativeEvent as InputEvent;
            if (!native.isComposing) readField(event.currentTarget, native.inputType ?? "insertText");
          }}
          onCompositionEnd={(event) => readField(event.currentTarget, "insertText")}
          onCopy={(event) => {
            event.preventDefault();
            input.clipboard("copy");
          }}
          onCut={(event) => {
            event.preventDefault();
            input.clipboard("cut");
          }}
        />
        {viewport && (
          <div
            // The same place as the picture, so that a place of the page is a part of this box.
            style={{
              aspectRatio: viewport.width / viewport.height,
              width: `min(100cqw, 100cqh * ${viewport.width / viewport.height})`,
            }}
            className="pointer-events-none absolute inset-0 m-auto"
          >
            {!mine && view.pointer && (
              <span
                key={view.pointer.phase === "click" ? view.pointer.sequence : "move"}
                aria-hidden
                data-agent-pointer
                style={{
                  left: `${(view.pointer.x / viewport.width) * 100}%`,
                  top: `${(view.pointer.y / viewport.height) * 100}%`,
                }}
                className={cn(
                  "absolute size-4 -translate-1/2 rounded-full border-2 border-primary bg-primary/30",
                  view.pointer.phase === "click" && "scale-150",
                )}
              />
            )}
            {mine && menu && (
              <SelectMenu
                menu={menu}
                page={viewport}
                onClose={closeMenu}
                onChoose={(index) => {
                  send({ type: "selectMenu", id: menu.id, index });
                  closeMenu();
                }}
              />
            )}
          </div>
        )}
        {page && !view.drawn && !view.blank && !ended && !control?.dialog && (
          <div className="absolute inset-0 flex bg-background">
            <LoadingState name="engine-browser" />
          </div>
        )}
        {page?.state === "failed" && !ended && (
          <div role="status" className="absolute inset-0 flex bg-background">
            <EmptyState
              icon={Warning}
              text={msg("agent.browser.page_failed")}
              description={page.problem}
              action={msg("agent.browser.reload")}
              onAction={canSteer ? () => steer({ type: "reload" }) : undefined}
            />
          </div>
        )}
        {view.blank && !control?.dialog && (
          <p role="status" className="absolute inset-x-0 top-0 bg-popover px-3 py-2 text-[13px] text-muted-foreground">
            {msg("agent.browser.page_blank")}
          </p>
        )}
        {page && chooser && (
          <FileChooser
            key={chooser.id}
            chatId={chatId}
            pageId={page.id}
            chooser={chooser}
            mine={mine}
            onDone={() => change((old) => (old.chooser?.id === chooser.id ? { chooser: null } : {}))}
          />
        )}
        {control?.dialog && <PageDialog key={control.dialog.dialogId} dialog={control.dialog} mine={mine} send={send} />}
        {ended && <Ended ended={ended} onRetry={retry} />}
      </div>
      {page &&
        downloads.map((download) => (
          <DownloadRow
            key={download.id}
            chatId={chatId}
            pageId={page.id}
            download={download}
            onDone={() => dropDownload(chatId, download.id)}
          />
        ))}
      {view.copied !== null && (
        <CopiedRow key={view.copied} text={view.copied} onDone={() => change(() => ({ copied: null }))} />
      )}
      <ConfirmDialog
        open={clearing !== null}
        onOpenChange={(next) => !next && setClearing(null)}
        variant="danger"
        title={msg("agent.browser.clear_title")}
        description={msg("agent.browser.clear_body")}
        confirmLabel={msg("agent.browser.clear_confirm")}
        cancelLabel={msg("shared.agent.cancel")}
        onConfirm={() => void clear()}
        pending={clearing === "busy"}
      />
    </div>
  );
}
