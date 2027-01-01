"use client";

/** Without a network the app is covered by a full screen with a game, and comes back as it was. */

import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { PageCover } from "@/shared/ui/page-cover";
import type { Game, GameState } from "@/shared/ui/evolution-runner/game";
import type { OfflinePage } from "./offline-page";

// A drop or a return counts once it lasts this long, so a short one shows nothing.
const SETTLE_MS = 1000;
// Time to read the score of a run that ended after the connection came back.
const LEAVE_MS = 2500;
// The longest wait for an idle browser, and the wait in a browser that cannot tell (Safari).
const IDLE_MS = 5000;
const RETRY_MS = 60_000;

const importPage = () => import("./offline-page");

/** Whether the browser is offline, once that is so for SETTLE_MS. */
function useOffline(): boolean {
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    const settle = () => {
      clearTimeout(timer);
      timer = setTimeout(() => setOffline(!navigator.onLine), SETTLE_MS);
    };
    settle();
    window.addEventListener("offline", settle);
    window.addEventListener("online", settle);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("offline", settle);
      window.removeEventListener("online", settle);
    };
  }, []);
  return offline;
}

/**
 * The page with the game, once it is loaded.
 *
 * It loads when the browser is idle, so that no first load waits for it. After a failure it
 * loads again when the connection returns, or after RETRY_MS.
 */
function useOfflinePage(offline: boolean, load: typeof importPage): typeof OfflinePage | null {
  const [Page, setPage] = useState<typeof OfflinePage | null>(null);
  const [idle, setIdle] = useState(false);
  const [tries, setTries] = useState(0);

  useEffect(() => {
    let request: number | undefined;
    let timer: number | undefined;
    const schedule = () => {
      if (typeof window.requestIdleCallback === "function") {
        request = window.requestIdleCallback(() => setIdle(true), { timeout: IDLE_MS });
      } else {
        timer = window.setTimeout(() => setIdle(true), IDLE_MS);
      }
    };
    if (document.readyState === "complete") schedule();
    else window.addEventListener("load", schedule, { once: true });
    return () => {
      window.removeEventListener("load", schedule);
      if (request !== undefined) window.cancelIdleCallback(request);
      window.clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    if (!idle || offline || Page) return;
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    load()
      .then((page) => {
        setPage(() => page.OfflinePage);
        page.loadTexts();
      })
      .catch(() => {
        if (current) timer = setTimeout(() => setTries((count) => count + 1), RETRY_MS);
      });
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [idle, offline, Page, tries, load]);

  return Page;
}

/**
 * Cover the app while the browser is offline.
 *
 * The app stays mounted under the screen, so its state and typed text survive. A run that
 * goes on when the connection returns is not cut short: the player leaves with a button, or
 * the screen closes after the run.
 */
export function OfflineScreen({ load = importPage }: { load?: typeof importPage }) {
  const offline = useOffline();
  const Page = useOfflinePage(offline, load);
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<GameState["status"]>("idle");
  const game = useRef<Game | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);

  if (offline && !open) {
    setOpen(true);
    setStatus("idle");
  }
  const leave = () => {
    setOpen(false);
    toast.success(msg("offline.back_online"), { toastId: "back-online", autoClose: LEAVE_MS });
  };

  useEffect(() => {
    if (!open || offline || status === "running") return;
    const timer = setTimeout(leave, status === "over" ? LEAVE_MS : 0);
    return () => clearTimeout(timer);
  }, [open, offline, status]);

  // Always listening, so that it hears a key before the listeners that the app adds later.
  useEffect(() => {
    const down = (event: KeyboardEvent) => {
      if (!dialog.current?.open) return;
      event.stopImmediatePropagation();
      // Escape would close the dialog.
      if (event.key === "Escape") event.preventDefault();
      game.current?.keyDown(event);
    };
    const up = (event: KeyboardEvent) => {
      if (!dialog.current?.open) return;
      event.stopImmediatePropagation();
      game.current?.keyUp(event);
    };
    window.addEventListener("keydown", down, true);
    window.addEventListener("keyup", up, true);
    return () => {
      window.removeEventListener("keydown", down, true);
      window.removeEventListener("keyup", up, true);
    };
  }, []);

  return open ? (
    <OfflineDialog
      ref={dialog}
      Page={Page}
      offline={offline}
      gameRef={game}
      status={status}
      onStatus={setStatus}
      onLeave={leave}
    />
  ) : null;
}

function OfflineDialog({
  ref: dialog,
  Page,
  offline,
  gameRef,
  status,
  onStatus,
  onLeave,
}: {
  ref: RefObject<HTMLDialogElement | null>;
  Page: typeof OfflinePage | null;
  offline: boolean;
  gameRef: RefObject<Game | null>;
  status: GameState["status"];
  onStatus: (status: GameState["status"]) => void;
  onLeave: () => void;
}) {
  const [night, setNight] = useState(false);

  // Before the game starts, which needs the size of the open dialog.
  useLayoutEffect(() => {
    const element = dialog.current;
    if (!element) return;
    const keep = (event: Event) => event.stopPropagation();
    const stay = (event: Event) => event.preventDefault();
    // The browser makes the page under it inert and gives the focus back at the end.
    const show = () => {
      if (!element.open) element.showModal();
      element.focus();
    };
    // An open menu or dialog of the app closes on a press or a focus outside it, so the app
    // does not hear that the focus goes to this page and comes back.
    window.addEventListener("focusin", keep, true);
    window.addEventListener("focusout", keep, true);
    element.addEventListener("pointerdown", keep);
    element.addEventListener("mousedown", keep);
    element.addEventListener("cancel", stay);
    // The browser can close a dialog without a cancel event.
    element.addEventListener("close", show);
    show();
    return () => {
      element.removeEventListener("close", show);
      element.close();
      element.removeEventListener("cancel", stay);
      element.removeEventListener("mousedown", keep);
      element.removeEventListener("pointerdown", keep);
      window.removeEventListener("focusin", keep, true);
      window.removeEventListener("focusout", keep, true);
    };
  }, [dialog]);

  return (
    <dialog
      ref={dialog}
      tabIndex={-1}
      closedby="none"
      aria-labelledby="offline-title"
      aria-describedby="offline-body"
      className={`pointer-events-auto fixed inset-0 m-0 h-dvh max-h-none w-screen max-w-none touch-none select-none overflow-hidden border-0 bg-(--splash-ground) p-0 text-(--splash-ink) outline-none transition-[filter] duration-[1500ms] ease-[cubic-bezier(0.65,0.05,0.36,1)] backdrop:bg-(--splash-ground) ${night ? "hue-rotate-180 invert" : "hue-rotate-0 invert-0"}`}
    >
      <PageCover />
      {Page ? (
        <Page
          offline={offline}
          screen={dialog}
          gameRef={gameRef}
          status={status}
          onChange={(state) => {
            onStatus(state.status);
            setNight(state.night);
          }}
          onLeave={onLeave}
        />
      ) : (
        <PlainPage />
      )}
    </dialog>
  );
}

/** The text alone, for a connection that went away before the page was loaded. */
function PlainPage() {
  return (
    <div className="mx-auto flex h-full max-w-[648px] flex-col px-6 before:flex-[2] after:flex-[3]">
      <h2 id="offline-title" className="text-2xl font-medium">
        {msg("offline.title")}
      </h2>
      <div id="offline-body" className="mt-3 opacity-80">
        <p>{msg("offline.try.title")}</p>
        <ul className="list-disc ps-8">
          <li>{msg("offline.try.cables")}</li>
          <li>{msg("offline.try.wifi")}</li>
        </ul>
      </div>
    </div>
  );
}
