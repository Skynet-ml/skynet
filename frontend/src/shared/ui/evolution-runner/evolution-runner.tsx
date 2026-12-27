"use client";

/**
 * The offline game: a runner in the manner of the browser's own, in which a fish swims
 * from the sea to the land and turns into the next animal at each stage. React draws only
 * what changes with the state of the game; the canvas draws the rest.
 */

import { useEffect, useRef, useState, type RefObject } from "react";
import { msg } from "@/shared/lib/messages";
import { startGame, type Game, type GameState } from "./game";
import { spinRestart } from "./pixel-font";
import { PixelText } from "./pixel-text";

/** The game on the `screen` element, which gives the colours and takes the touches. */
export function EvolutionRunner({
  screen,
  gameRef,
  onChange,
}: {
  screen: RefObject<HTMLElement | null>;
  gameRef: RefObject<Game | null>;
  onChange: (state: GameState) => void;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const report = useRef(onChange);
  const [state, setState] = useState<GameState | null>(null);

  useEffect(() => {
    report.current = onChange;
  }, [onChange]);

  useEffect(() => {
    if (!screen.current || !canvas.current) return;
    const started = startGame(screen.current, canvas.current, (next) => {
      setState(next);
      report.current(next);
    });
    gameRef.current = started;
    const theme = new MutationObserver(started.repaint);
    theme.observe(document.documentElement, { attributeFilter: ["class", "style", "data-theme"] });
    return () => {
      theme.disconnect();
      started.destroy();
      gameRef.current = null;
    };
  }, [screen, gameRef]);

  const over = state?.status === "over" ? state : null;
  return (
    // The run goes from left to right in every language.
    <div dir="ltr" className="relative w-full">
      <canvas ref={canvas} role="img" aria-label={msg("offline.game.label")} className="block w-full" />
      {/* The game explains itself to the eye, but not to a screen reader. */}
      <p dir="auto" className="sr-only pointer-coarse:hidden">
        {msg("offline.hint.keys")}
      </p>
      <p dir="auto" className="sr-only hidden pointer-coarse:block">
        {msg("offline.hint.touch")}
      </p>
      {over && (
        <>
          {/* The heights in the field are those of the browser's own game. */}
          <div dir="auto" className="absolute inset-x-0 top-[28%] -translate-y-1.5">
            <PixelText look="wide">{msg("offline.game.over")}</PixelText>
          </div>
          <RestartButton onClick={() => gameRef.current?.restart()} />
        </>
      )}
      <p aria-live="polite" className="sr-only">
        {over &&
          `${msg("offline.game.over")}. ${msg("offline.game.score", { p1: over.score })}. ${over.newBest ? msg("offline.game.new_best") : ""}`}
      </p>
    </div>
  );
}

function RestartButton({ onClick }: { onClick: () => void }) {
  const svg = useRef<SVGSVGElement>(null);
  useEffect(() => (svg.current ? spinRestart(svg.current) : undefined), []);
  return (
    <button
      type="button"
      aria-label={msg("offline.game.again")}
      onClick={onClick}
      className="absolute inset-x-0 top-1/2 mx-auto w-fit cursor-pointer outline-offset-2 focus-visible:outline-2 focus-visible:outline-current"
    >
      <svg ref={svg} aria-hidden shapeRendering="crispEdges" className="block">
        <path fill="currentColor" />
      </svg>
    </button>
  );
}
