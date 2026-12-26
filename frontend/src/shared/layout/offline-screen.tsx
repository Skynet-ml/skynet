"use client";

/** Without a network the app is covered by a full screen with a game, and comes back as it was. */

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { useReducedMotion } from "motion/react";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { EvolutionMorph } from "@/shared/ui/evolution-morph";
import { EvolutionRunner } from "@/shared/ui/evolution-runner/evolution-runner";
import type { Game, GameState } from "@/shared/ui/evolution-runner/game";
import { loadLetters } from "@/shared/ui/evolution-runner/pixel-font";
import { PixelFace, PixelText } from "@/shared/ui/evolution-runner/pixel-text";

// A drop or a return counts once it lasts this long, so a short one shows nothing.
const SETTLE_MS = 1000;
// Time to read the score of a run that ended after the connection came back.
const LEAVE_MS = 2500;
const TEXTS = [
  "offline.title",
  "offline.try.title",
  "offline.try.cables",
  "offline.try.wifi",
  "offline.game.over",
  "offline.back_online",
  "offline.back_online_body",
  "offline.back_action",
] as const;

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
 * Cover the app while the browser is offline.
 *
 * The app stays mounted under the screen, so its state and typed text survive. A run that
 * goes on when the connection returns is not cut short: the player leaves with a button, or
 * the screen closes after the run.
 */
export function OfflineScreen() {
  const offline = useOffline();
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<GameState["status"]>("idle");
  const game = useRef<Game | null>(null);
  const openNow = useRef(false);

  if (offline && !open) {
    setOpen(true);
    setStatus("idle");
  }
  const leave = () => {
    setOpen(false);
    toast.success(msg("offline.back_online"), { toastId: "back-online", autoClose: LEAVE_MS });
  };

  useEffect(() => {
    openNow.current = open;
  }, [open]);

  // Without a network it is too late to load the faces that the letters are cut from.
  useEffect(() => {
    const { fontFamily } = getComputedStyle(document.body);
    for (const key of TEXTS) void loadLetters(msg(key), fontFamily);
  }, []);

  useEffect(() => {
    if (!open || offline || status === "running") return;
    const timer = setTimeout(leave, status === "over" ? LEAVE_MS : 0);
    return () => clearTimeout(timer);
  }, [open, offline, status]);

  // Always listening, so that it hears a key before the listeners that the app adds later.
  useEffect(() => {
    const down = (event: KeyboardEvent) => {
      if (!openNow.current) return;
      event.stopImmediatePropagation();
      // Escape would close the dialog.
      if (event.key === "Escape") event.preventDefault();
      game.current?.keyDown(event);
    };
    const up = (event: KeyboardEvent) => {
      if (!openNow.current) return;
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
    <OfflineDialog offline={offline} gameRef={game} status={status} onStatus={setStatus} onLeave={leave} />
  ) : null;
}

function OfflineDialog({
  offline,
  gameRef,
  status,
  onStatus,
  onLeave,
}: {
  offline: boolean;
  gameRef: RefObject<Game | null>;
  status: GameState["status"];
  onStatus: (status: GameState["status"]) => void;
  onLeave: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const reduceMotion = useReducedMotion();
  const [night, setNight] = useState(false);

  // Before the game starts, which needs the size of the open dialog.
  useLayoutEffect(() => {
    const element = dialog.current;
    if (!element) return;
    // The browser makes the page under it inert and gives the focus back at the end.
    element.showModal();
    element.focus();
    // An open menu or dialog of the app closes on a press or a focus outside it.
    const keep = (event: Event) => event.stopPropagation();
    const stay = (event: Event) => event.preventDefault();
    element.addEventListener("pointerdown", keep);
    element.addEventListener("focusin", keep);
    element.addEventListener("cancel", stay);
    return () => {
      element.removeEventListener("pointerdown", keep);
      element.removeEventListener("focusin", keep);
      element.removeEventListener("cancel", stay);
      element.close();
    };
  }, []);

  return (
    <dialog
      ref={dialog}
      tabIndex={-1}
      aria-labelledby="offline-title"
      aria-describedby="offline-body"
      className={`pointer-events-auto fixed inset-0 m-0 h-dvh max-h-none w-screen max-w-none touch-none select-none overflow-hidden border-0 bg-(--splash-ground) p-0 text-(--splash-ink) outline-none transition-[filter] duration-[1500ms] ease-[cubic-bezier(0.65,0.05,0.36,1)] backdrop:bg-(--splash-ground) ${night ? "hue-rotate-180 invert" : "hue-rotate-0 invert-0"}`}
    >
      {/* The browser's own offline page: one plain column, a little above the middle. */}
      <div className="mx-auto flex h-full max-w-[648px] flex-col px-6 before:flex-[2] after:flex-[3]">
        {/* On a low screen the face stands beside the text, and on a phone on its side the game needs the room of the advice. */}
        <div className="flex flex-col gap-6 [@media(max-height:32rem)]:flex-row">
          <div className="opacity-70">
            <PixelFace glad={!offline} />
          </div>
          <div className="min-w-0 grow">
            {/* The shorter of the two titles stands on the last line, next to its text. */}
            <h2 id="offline-title" aria-live="polite" className="*:items-end">
              <Swap as="span" away={offline}>
                <PixelText look="title">{msg("offline.title")}</PixelText>
                <PixelText look="title">{msg("offline.back_online")}</PixelText>
              </Swap>
            </h2>
            <div id="offline-body" className="mt-3 [@media(max-height:32rem)]:mt-0">
              <Swap away={offline}>
                <div className="opacity-80 [@media(max-height:26rem)]:sr-only">
                  <PixelText look="text">{msg("offline.try.title")}</PixelText>
                  <ul role="list" className="ps-8">
                    <li>
                      <PixelText look="item">{msg("offline.try.cables")}</PixelText>
                    </li>
                    <li>
                      <PixelText look="item">{msg("offline.try.wifi")}</PixelText>
                    </li>
                  </ul>
                </div>
                <div>
                  {status === "running" && (
                    <div className="[@media(max-height:26rem)]:sr-only">
                      <PixelText look="text">{msg("offline.back_online_body")}</PixelText>
                    </div>
                  )}
                  <button
                    type="button"
                    onClick={onLeave}
                    className="mt-3 block cursor-pointer outline-offset-2 focus-visible:outline-2 focus-visible:outline-current"
                  >
                    {/* Corners of one pixel cut away. */}
                    <span className="block bg-(--splash-ink) px-4 py-1.5 text-(--splash-ground) [clip-path:polygon(2px_0,calc(100%-2px)_0,calc(100%-2px)_2px,100%_2px,100%_calc(100%-2px),calc(100%-2px)_calc(100%-2px),calc(100%-2px)_100%,2px_100%,2px_calc(100%-2px),0_calc(100%-2px),0_2px,2px_2px)]">
                      <PixelText look="button">{msg("offline.back_action")}</PixelText>
                    </span>
                  </button>
                </div>
              </Swap>
            </div>
          </div>
        </div>
        <div className="mt-10 [@media(max-height:32rem)]:mt-3">
          {reduceMotion ? (
            <EvolutionMorph still width={260} />
          ) : (
            <EvolutionRunner
              screen={dialog}
              gameRef={gameRef}
              onChange={(state) => {
                onStatus(state.status);
                setNight(state.night);
              }}
            />
          )}
        </div>
      </div>
    </dialog>
  );
}

/** Two contents in one place that has room for both, so that the game under it never moves. */
function Swap({
  as: Box = "div",
  away,
  children: [first, second],
}: {
  as?: "div" | "span";
  away: boolean;
  children: [ReactNode, ReactNode];
}) {
  return (
    <Box className="grid *:[grid-area:1/1]">
      <Box className={away ? "block min-w-0" : "invisible block min-w-0"}>{first}</Box>
      <Box className={away ? "invisible block min-w-0" : "block min-w-0"}>{second}</Box>
    </Box>
  );
}
