"use client";

import { useEffect, useState } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import { useSession } from "next-auth/react";
import { isDesktopLinkCallback } from "@/shared/lib/oauth-return";
import {
  SPLASH_HOLD_MAX_MS,
  commitSplashExit,
  endSplash,
  playsEntrance,
  readIntakeDraft,
  readSplashState,
  setupCoversPath,
  splashExit,
  useExperienceOptional,
} from "@/features/experience";
import { EvolutionMorph } from "@/shared/ui/evolution-morph";
import { STORY_MS } from "@/shared/ui/evolution-stories";
import { PageCover } from "@/shared/ui/page-cover";
import { SplashFrame } from "@/shared/ui/splash-frame";
import { SplashWordmark } from "@/shared/ui/splash-wordmark";

// 4.06 s in all: a story of two animals, then the splash fades out over 0.28 s: the figure and
// letters first, then the backdrop. The second animal moves on through the fade. The backdrop
// eases out only a little: a steep curve shows an empty screen, then the page all at once.
const CONTENT_FADE_MS = 110;
const BACKDROP_FADE_MS = 170;
// The letters morph through the whole story. They need 300 ms to settle, so the solid name
// stands just as the exit starts.
const LETTERS_MORPH_MS = STORY_MS - 300;
// With reduced motion the still human stands this long before the fades. With no
// hold the splash is on screen for a few frames only, and that reads as a flash.
const REDUCED_HOLD_MS = 800;

/**
 * App-load splash: the wordmark letters morphing at the centre of the screen, with
 * a short evolution story playing just above them: two animals that swim or walk, the first
 * becoming the second. The story is another one at each app start. The splash holds until
 * the story is over, and the second animal is still on its way. The content fades before the
 * backdrop so the page's own title never shows through next to the splash
 * letters. Reduced motion shows the still human on the land and the letters
 * for a short hold, and keeps the two short fades.
 *
 * On a first login the splash is also the setup's entrance: once the figure
 * lands and a setup waits, it hands the screen over with no fade, and the
 * setup goes on from the same frame.
 */
export function SplashScreen() {
  const pathname = usePathname();
  // Hand-off pages to an agent or the Mac app end in seconds; the brand splash only delays them.
  // A sign-in for the Mac app can pass through /login on its way to the hand-off page.
  const callback = useSearchParams()?.get("callbackUrl") ?? "";
  const skip =
    pathname === "/mcp/authorize" ||
    pathname === "/desktop/link" ||
    (pathname === "/login" && isDesktopLinkCallback(callback));
  const [phase, setPhase] = useState<"active" | "landed" | "fading" | "revealing" | "done">(
    skip ? "done" : "active",
  );
  const [holdExpired, setHoldExpired] = useState(false);
  const { status } = useSession();
  const experience = useExperienceOptional();
  const exit = splashExit({
    session: status,
    loaded: !!experience?.loaded,
    // Hand off only to a setup that plays the entrance; a resumed one opens elsewhere, so fade.
    setupShows:
      !!experience?.intakeOpen &&
      setupCoversPath(pathname) &&
      playsEntrance({
        languageAnswered: !!readIntakeDraft()?.answered.includes("language"),
        rerunning: experience.rerunning,
        splash: readSplashState(),
      }),
    holdExpired,
  });

  useEffect(() => {
    if (skip) {
      // The Mac app's local sign-in can move /login to the consent page before
      // the morph lands, and this cleanup then drops the landing timer.
      endSplash("gone");
      setPhase("done");
      return;
    }
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const timer = setTimeout(() => setPhase("landed"), reduceMotion ? REDUCED_HOLD_MS : STORY_MS);
    return () => clearTimeout(timer);
  }, [skip]);

  useEffect(() => {
    if (phase !== "landed") return;
    if (exit === "hold") {
      const timer = setTimeout(() => setHoldExpired(true), SPLASH_HOLD_MAX_MS);
      return () => clearTimeout(timer);
    }
    commitSplashExit(exit);
    setPhase(exit === "handoff" ? "done" : "fading");
  }, [phase, exit]);

  useEffect(() => {
    if (phase !== "fading" && phase !== "revealing") return;
    const next = phase === "fading" ? "revealing" : "done";
    // The two fades also play with reduced motion: a splash that cuts out reads as a flash.
    const timer = setTimeout(
      () => {
        if (next === "done") endSplash("gone");
        setPhase(next);
      },
      phase === "fading" ? CONTENT_FADE_MS : BACKDROP_FADE_MS,
    );
    return () => clearTimeout(timer);
  }, [phase]);

  if (phase === "done") return null;

  return (
    <div
      className="fixed inset-0 z-[99999] flex items-center justify-center bg-background"
      aria-hidden="true"
      style={{
        // Hidden figure lines are masked with this colour, so it must match the backdrop.
        ["--evolution-ground" as string]: "var(--background)",
        ...(phase === "revealing"
          ? {
              opacity: 0,
              transition: `opacity ${BACKDROP_FADE_MS}ms ease-out`,
              pointerEvents: "none" as const,
            }
          : {}),
      }}
    >
      {phase !== "revealing" && <PageCover />}
      <SplashFrame
        style={
          phase === "active" || phase === "landed"
            ? undefined
            : { opacity: 0, transition: `opacity ${CONTENT_FADE_MS}ms ease-out` }
        }
        figure={
          <>
            <EvolutionMorph scene width={300} className="motion-reduce:hidden" />
            {/* The server can't know the motion preference, so the still human is
                swapped in by CSS; otherwise an empty place shows until hydration. */}
            <EvolutionMorph scene still width={300} className="hidden motion-reduce:block" />
          </>
        }
        wordmark={<SplashWordmark morphMs={LETTERS_MORPH_MS} />}
      />
    </div>
  );
}
