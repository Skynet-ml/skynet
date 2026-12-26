"use client";

/** What the offline screen shows: the text, the face and the game. Loaded before it is needed. */

import type { ReactNode, RefObject } from "react";
import { useReducedMotion } from "motion/react";
import { msg } from "@/shared/lib/messages";
import { EvolutionMorph } from "@/shared/ui/evolution-morph";
import { EvolutionRunner } from "@/shared/ui/evolution-runner/evolution-runner";
import type { Game, GameState } from "@/shared/ui/evolution-runner/game";
import { loadLetters } from "@/shared/ui/evolution-runner/pixel-font";
import { PixelFace, PixelText } from "@/shared/ui/evolution-runner/pixel-text";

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

/** Load the faces that the letters are cut from. Without a network it is too late. */
export function loadTexts(): void {
  const { fontFamily } = getComputedStyle(document.body);
  for (const key of TEXTS) void loadLetters(msg(key), fontFamily);
}

/** The page on the `screen` element, which is the open dialog. */
export function OfflinePage({
  offline,
  screen,
  gameRef,
  status,
  onChange,
  onLeave,
}: {
  offline: boolean;
  screen: RefObject<HTMLElement | null>;
  gameRef: RefObject<Game | null>;
  status: GameState["status"];
  onChange: (state: GameState) => void;
  onLeave: () => void;
}) {
  const reduceMotion = useReducedMotion();
  // As the browser's own offline page: one plain column, a little above the middle.
  return (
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
          <EvolutionRunner screen={screen} gameRef={gameRef} onChange={onChange} />
        )}
      </div>
    </div>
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
