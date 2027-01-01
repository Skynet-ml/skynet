"use client";

import { useRouter } from "next/navigation";
import * as React from "react";
import { flushSync } from "react-dom";

import { engineCall } from "@/features/local-engine";
import type { ChatVisual, VisualsApi } from "@/features/local-engine/types";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { byModel } from "@/shared/ui/agent/model-parts";
import { UiActionsContext } from "@/shared/ui/agent/ui-block-view";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ArrowsIn } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { ChartSkeleton } from "@/shared/ui/rows-skeleton";
import { pairedMay } from "@/shared/lib/paired-may";
import {
  AppRefusal,
  createAppHost,
  resourceBytes,
  type AppDownload,
  type AppHost,
  type DisplayMode,
} from "../lib/visual-app-host";
import { chatLink } from "../lib/page-bridge";
import { attachAppLink } from "../lib/visual-app-link";
import { readAppToken, saveFile, useDarkTheme } from "../lib/visual-browser";
import { appVariables, clampHeight } from "../lib/visual-page";

type App = Extract<ChatVisual, { kind: "app" }>;
/** What an app gets only after the user allows it. `local` is its addresses on this computer. */
export type AppRight = NonNullable<App["deviceRights"]>[number] | "local";
type End = "closed" | "left" | "failed";

const FIRST_HEIGHT = 320;
const MIN_HEIGHT = 80;
const MAX_HEIGHT = 2000;
const MAX_FILE_BYTES = 25 * 1024 * 1024;
// Someone who works in Skynet itself must not lose the screen to an app.
const QUIET_MS = 5000;
const PAGE_INPUTS = ["pointerdown", "pointerup", "touchend", "keydown"] as const;

interface Question {
  title: string;
  description: string;
  details: string;
  confirm: string;
  answer: (allowed: boolean) => void;
}

/** The app that an MCP server gave to a chat, until it closes or leaves its page. */
export function VisualApp({
  app,
  chatId,
  itemId,
  allowed,
  onAllow,
  onReload,
}: {
  app: App;
  chatId: string;
  itemId: string;
  allowed: readonly AppRight[];
  /** Turns a right on or off, and starts the app again: a page keeps the rights it started with. */
  onAllow: (right: AppRight, on: boolean) => void;
  /** Gets a new page of the app from the engine. */
  onReload: () => void;
}) {
  const [end, setEnd] = React.useState<End | null>(null);
  const { server } = app;
  if (end === null)
    return (
      <>
        <AppFrame app={app} chatId={chatId} itemId={itemId} allowed={allowed} onEnd={setEnd} />
        <AppRights app={app} allowed={allowed} onAllow={onAllow} />
      </>
    );
  if (end === "closed")
    return (
      <div className="flex items-center justify-between gap-2 border border-border px-3 py-2 text-xs text-muted-foreground">
        <span>{msg("visuals.app_closed", { server })}</span>
        <Button variant="outline" size="xs" onClick={onReload}>
          {msg("visuals.app_show")}
        </Button>
      </div>
    );
  return (
    <InlineErrorRow
      message={msg(end === "left" ? "visuals.app_left" : "visuals.app_failed", { server })}
      action={
        <Button variant="outline" size="xs" onClick={onReload}>
          {msg("artifacts.retry")}
        </Button>
      }
    />
  );
}

const RIGHT_LABELS: Record<AppRight, MessageKey> = {
  camera: "visuals.right_camera",
  microphone: "visuals.right_microphone",
  geolocation: "visuals.right_location",
  local: "visuals.right_local",
};

/** The rights that the app asks for. Each one is off until the user turns it on. */
function AppRights({
  app,
  allowed,
  onAllow,
}: {
  app: App;
  allowed: readonly AppRight[];
  onAllow: (right: AppRight, on: boolean) => void;
}) {
  const id = React.useId();
  const rights: AppRight[] = [
    ...(app.deviceRights ?? []),
    ...(app.localAddresses?.length ? (["local"] as const) : []),
  ];
  if (rights.length === 0) return null;
  return (
    <section
      aria-label={msg("visuals.rights", { server: app.server })}
      className="mt-2 space-y-2 border border-border px-3 py-2 text-xs"
    >
      <p className="text-muted-foreground">{msg("visuals.rights_hint", { server: app.server })}</p>
      {rights.map((right) => (
        <div key={right} className="flex items-center justify-between gap-3">
          <span id={`${id}-${right}`} className="min-w-0">
            {msg(RIGHT_LABELS[right])}
            {right === "local" && (
              <span dir="ltr" className="block break-all font-mono text-muted-foreground">
                {app.localAddresses?.join(", ")}
              </span>
            )}
          </span>
          <Switch
            checked={allowed.includes(right)}
            aria-labelledby={`${id}-${right}`}
            onCheckedChange={(on) => onAllow(right, on)}
          />
        </div>
      ))}
    </section>
  );
}

/** The permissions policy of the frame: only what the app asks for and the user allowed. */
function pageRights(app: App, allowed: readonly AppRight[]): string[] {
  return [
    ...(app.deviceRights ?? []).filter((right) => allowed.includes(right)),
    ...(app.clipboardWrite ? ["clipboardWrite"] : []),
  ];
}

/**
 * The frame of one app. It has no `allow-same-origin`, so the app's code runs in an opaque origin.
 * Each thing that the app asks for goes through the host, and the user confirms what has an effect.
 */
function AppFrame({
  app,
  chatId,
  itemId,
  allowed,
  onEnd,
}: {
  app: App;
  chatId: string;
  itemId: string;
  allowed: readonly AppRight[];
  onEnd: (end: End) => void;
}) {
  const { server } = app;
  // The page keeps the rights that it started with; a change brings a new page.
  const [rights] = React.useState(() => pageRights(app, allowed));
  const box = React.useRef<HTMLDivElement>(null);
  const frame = React.useRef<HTMLIFrameElement>(null);
  const host = React.useRef<AppHost | null>(null);
  const [mode, setMode] = React.useState<DisplayMode>("inline");
  const [height, setHeight] = React.useState(FIRST_HEIGHT);
  const [loaded, setLoaded] = React.useState(false);
  const [question, setQuestion] = React.useState<Question | null>(null);
  const dark = useDarkTheme();
  const actions = React.useContext(UiActionsContext);
  const router = useRouter();
  const live = React.useRef({ mode, question, actions, onEnd, router });
  React.useLayoutEffect(() => {
    live.current = { mode, question, actions, onEnd, router };
  });

  const changeMode = React.useCallback((next: DisplayMode) => {
    if (live.current.mode === next) return;
    flushSync(() => setMode(next));
    // The top layer shows the frame over everything in its place, so the app keeps its page.
    if (next === "fullscreen") box.current?.showPopover();
    else if (box.current?.matches(":popover-open")) box.current.hidePopover();
    host.current?.contextChanged();
  }, []);

  React.useLayoutEffect(() => {
    const element = frame.current!;
    const canFill = typeof HTMLElement.prototype.showPopover === "function";
    let lastInput = -Infinity;
    const noteInput = () => {
      lastInput = performance.now();
    };
    for (const type of PAGE_INPUTS) window.addEventListener(type, noteInput, true);

    const userActs = () =>
      document.activeElement === element && navigator.userActivation?.isActive === true;
    const checkOpen = () => {
      if (host.current !== own) throw new AppRefusal("The app was closed.");
    };
    /** Rejects when the user does not allow it. Only one question shows at a time. */
    const ask = async (text: Omit<Question, "answer">) => {
      changeMode("inline");
      if (live.current.question) throw new AppRefusal("Another question is open.");
      const allowed = await new Promise<boolean>((resolve) => {
        const next = { ...text, answer: resolve };
        live.current.question = next;
        setQuestion(next);
      });
      live.current.question = null;
      setQuestion(null);
      if (!allowed) throw new AppRefusal("Declined by the user.");
      checkOpen();
    };
    const readResource = (uri: string) =>
      engineCall<Awaited<ReturnType<VisualsApi["readResource"]>>>(
        "visuals",
        "readResource",
        chatId,
        itemId,
        uri,
      );
    const fileBytes = async (file: AppDownload) => {
      const bytes =
        "bytes" in file
          ? file.bytes
          : resourceBytes(((await readResource(file.uri)).contents[0] ?? {}) as Record<string, unknown>);
      if (!bytes || bytes.length > MAX_FILE_BYTES) throw new AppRefusal("The file is not usable.");
      return bytes;
    };

    const link = attachAppLink(
      element,
      app.proof,
      (data) => own.receive(data),
      (reason) => {
        changeMode("inline");
        live.current.onEnd(reason === "navigated" ? "left" : "failed");
      },
    );
    const own = createAppHost(
      {
        version: getRuntimeEnv().appVersion,
        csp: app.csp,
        rights,
        post: link.post,
        context: () => ({
          theme: document.documentElement.classList.contains("dark") ? "dark" : "light",
          styles: { variables: appVariables(readAppToken) },
          displayMode: live.current.mode,
          availableDisplayModes: canFill ? ["inline", "fullscreen"] : ["inline"],
          containerDimensions:
            live.current.mode === "fullscreen"
              ? { width: element.clientWidth, height: element.clientHeight }
              : { width: element.clientWidth, maxHeight: MAX_HEIGHT },
          platform: window.skynetDesktop ? "desktop" : "web",
          locale: getActiveIntlLocale(),
          timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
          userAgent: `skynet/${getRuntimeEnv().appVersion}`,
          deviceCapabilities: {
            touch: window.matchMedia("(pointer: coarse)").matches,
            hover: window.matchMedia("(hover: hover)").matches,
          },
          safeAreaInsets: { top: 0, right: 0, bottom: 0, left: 0 },
        }),
        callTool: async (name, args) => {
          if (!pairedMay("POST /local/engine/v1/visuals/callTool")) throw new AppRefusal("This link may only read.");
          const info = await engineCall<Awaited<ReturnType<VisualsApi["toolInfo"]>>>(
            "visuals",
            "toolInfo",
            chatId,
            itemId,
            name,
          );
          checkOpen();
          if (!info.callable) throw new AppRefusal("This app cannot call that tool.");
          if (!info.readOnly)
            await ask({
              title: msg("visuals.ask_tool", { server, tool: info.title || name }),
              description: msg("visuals.ask_tool_hint"),
              details: `${name}\n${JSON.stringify(args, null, 2)}`,
              confirm: msg("visuals.allow"),
            });
          return engineCall("visuals", "callTool", chatId, itemId, name, args);
        },
        readResource,
        openLink: (url) => {
          if (!userActs()) throw new AppRefusal("Only a click of the user opens a link.");
          const chat = chatLink(url);
          if (chat) live.current.router.push(chat);
          else window.open(url, "_blank", "noopener,noreferrer");
        },
        sendMessage: async (text) => {
          const usable = () => {
            const { actions: now } = live.current;
            if (!now || now.busy) throw new AppRefusal("The chat takes no message now.");
            return now;
          };
          usable();
          await ask({
            title: msg("visuals.ask_message", { server }),
            description: msg("visuals.ask_message_hint"),
            details: text,
            confirm: msg("visuals.send"),
          });
          // The app wrote it, so nothing in it counts as the user's own words.
          usable().send(byModel(text));
        },
        setDisplayMode: (next) => {
          const free =
            userActs() &&
            performance.now() - lastInput >= QUIET_MS &&
            !live.current.question &&
            !document.querySelector("[data-app-fullscreen]");
          if (next === "inline" || free) changeMode(next);
          return live.current.mode;
        },
        updateModelContext: async (context) => {
          if (!pairedMay("POST /local/engine/v1/visuals/callTool")) throw new AppRefusal("This link may only read.");
          return engineCall("visuals", "updateModelContext", chatId, itemId, context);
        },
        downloadFiles: async (files) => {
          await ask({
            title: msg("visuals.ask_download", { server }),
            description: msg("visuals.ask_download_hint"),
            details: files.map(({ name }) => name).join("\n"),
            confirm: msg("visuals.save"),
          });
          for (const file of files) {
            const bytes = await fileBytes(file);
            checkOpen();
            saveFile(
              new Blob([bytes], { type: file.mimeType ?? "application/octet-stream" }),
              file.name,
            );
          }
        },
        onSize: (size) => {
          if (size.height !== undefined && live.current.mode === "inline")
            setHeight(clampHeight(size.height, MIN_HEIGHT, MAX_HEIGHT));
        },
        onTeardownRequest: () => {
          if (live.current.mode === "fullscreen") return changeMode("inline");
          void own.teardown().then(() => {
            if (host.current === own) live.current.onEnd("closed");
          });
        },
      },
      { arguments: app.arguments, result: app.result },
    );
    host.current = own;
    const sizes = new ResizeObserver(() => own.contextChanged());
    sizes.observe(element);
    return () => {
      host.current = null;
      sizes.disconnect();
      own.dispose();
      link.dispose();
      live.current.question?.answer(false);
      for (const type of PAGE_INPUTS) window.removeEventListener(type, noteInput, true);
    };
  }, [app, chatId, itemId, server, rights, changeMode]);

  React.useEffect(() => host.current?.contextChanged(), [dark]);

  const full = mode === "fullscreen";
  return (
    // The chat keeps the height of the frame while the app fills the screen.
    <div
      style={{ height }}
      className={app.prefersBorder ? "box-content overflow-hidden border border-border" : undefined}
    >
      <div
        ref={box}
        popover="auto"
        onToggle={(event) => {
          if (event.newState === "closed") changeMode("inline");
        }}
        onBlur={(event) => {
          const next = event.relatedTarget;
          if (next instanceof Node && !event.currentTarget.contains(next)) changeMode("inline");
        }}
        data-app-fullscreen={full ? "" : undefined}
        className={cn(
          "relative size-full overflow-hidden",
          full
            ? "fixed inset-0 m-0 flex h-dvh max-h-none w-dvw max-w-none flex-col border-0 bg-background p-0"
            : "block! static! m-0 border-0 bg-transparent p-0 text-inherit",
        )}
      >
        {full && (
          <div className="flex h-10 shrink-0 items-center justify-between border-b border-border px-3 text-sm">
            <span className="truncate">{server}</span>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={msg("visuals.exit_fullscreen")}
              onClick={() => changeMode("inline")}
            >
              <ArrowsIn className="size-4" aria-hidden="true" />
            </Button>
          </div>
        )}
        {!loaded && (
          <div className="absolute inset-0">
            <LoadingState
              name="visual-app"
              srLabel={msg("shared.agent.visualization_loading")}
              skeleton={<ChartSkeleton height={FIRST_HEIGHT} />}
            />
          </div>
        )}
        <iframe
          ref={frame}
          title={msg("visuals.app_title", { server })}
          srcDoc={app.html}
          // Forms only fire their submit event with this right. The page's policy sends none.
          sandbox="allow-scripts allow-forms"
          allow={rights.join("; ").replace("clipboardWrite", "clipboard-write")}
          referrerPolicy="no-referrer"
          onLoad={() => setLoaded(true)}
          className={cn("block w-full border-0", full ? "min-h-0 flex-1" : "h-full")}
          style={{ colorScheme: dark ? "dark" : "light" }}
        />
      </div>
      <ConfirmDialog
        open={question !== null}
        onOpenChange={(open) => {
          if (!open) question?.answer(false);
        }}
        title={question?.title ?? ""}
        description={question?.description ?? ""}
        confirmLabel={question?.confirm ?? ""}
        cancelLabel={msg("settings.keys.cancel")}
        onConfirm={() => question?.answer(true)}
      >
        <pre
          dir="auto"
          className="max-h-60 overflow-auto border border-border p-2 font-mono text-xs whitespace-pre-wrap break-words"
        >
          {question?.details}
        </pre>
      </ConfirmDialog>
    </div>
  );
}
