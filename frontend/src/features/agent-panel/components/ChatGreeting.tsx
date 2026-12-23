"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { readSplashState, subscribeSplash } from "@/features/experience";

import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import { MorphPhrase } from "@/shared/ui/morph-phrase";
import { canMorphPhrase } from "@/shared/ui/wordmark-alphabet";

const WELCOME_CHAR_MS = 37;
const WELCOME_START_MS = 150;
// An unused empty chat loops its greeting: it types, morphs this long, fades out, then types
// again, so the idle screen always moves. A sent message replaces the greeting.
const MORPH_HOLD_MS = 10_000;
const FADE_MS = 700;

/** Type `text` one character at a time with a caret, then drop the caret. Shows all of it with reduced motion. */
function TypedLine({ text }: { text: string }) {
  const chars = [...text];
  const [count, setCount] = useState(0);
  const [done, setDone] = useState(false);
  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setCount(chars.length);
      setDone(true);
      return;
    }
    let n = 0;
    let tick: ReturnType<typeof setInterval> | undefined;
    const begin = setTimeout(() => {
      tick = setInterval(() => {
        n += 1;
        setCount(n);
        if (n >= chars.length) {
          clearInterval(tick);
          setTimeout(() => setDone(true), 250);
        }
      }, WELCOME_CHAR_MS);
    }, WELCOME_START_MS);
    return () => {
      clearTimeout(begin);
      clearInterval(tick);
    };
    // Restart only when the line changes; `chars` is rebuilt on every render.
  }, [text]);
  return (
    <>
      <span className="sr-only">{text}</span>
      <span aria-hidden="true">
        {chars.slice(0, count).join("")}
        {!done && (
          <span className="mx-px inline-block h-[0.9em] w-[3px] translate-y-[0.1em] rounded-full bg-current motion-safe:animate-pulse" />
        )}
        <span className="invisible">{chars.slice(count).join("")}</span>
      </span>
    </>
  );
}

/** Return the first word of a display name, or "" when there is no usable name. */
function firstName(name: string | null | undefined): string {
  const first = (name ?? "").trim().split(/\s+/)[0] ?? "";
  // Some accounts carry their email as the name; an address is not a greeting.
  return first.includes("@") ? "" : first;
}

/**
 * The empty chat's greeting: a welcome line, and the question below it, centered in the empty thread.
 * The question uses the morphing wordmark letters when they can draw it (English), else plain text.
 *
 * Args:
 *   name: The session's display name.
 */
export function ChatGreeting({ name }: { name: string | null | undefined }) {
  const who = firstName(name);
  const text = who
    ? formatMsg("agent.greeting.welcome_name", { name: who })
    : msg("agent.greeting.welcome");
  const question = msg("agent.greeting.next");
  // The question starts once the welcome words are in.
  const welcomeEnd = WELCOME_START_MS + [...text].length * WELCOME_CHAR_MS + 250;
  const rootRef = useRef<HTMLDivElement>(null);
  // The panel stays mounted while it is hidden (app start, other pages). A CSS animation
  // would finish unseen, so the greeting replays each time it becomes visible.
  const [seen, setSeen] = useState(0);
  // The app-load splash covers the page, and an overlay does not hide the greeting from the
  // observer. Wait for the splash to leave so the typing starts in view.
  const splash = useSyncExternalStore(subscribeSplash, readSplashState, () => "playing" as const);
  const run = splash === "playing" ? 0 : seen;
  useEffect(() => {
    const el = rootRef.current;
    if (!el) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry?.isIntersecting) setSeen((n) => n + 1);
      else setSeen(0);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const [fading, setFading] = useState(false);
  // The question types about one letter per WELCOME_CHAR_MS after the welcome line.
  const cycleMs = welcomeEnd + [...question].length * WELCOME_CHAR_MS + MORPH_HOLD_MS;
  useEffect(() => {
    setFading(false);
    if (run === 0) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
    if (reduce.matches) return;
    const fade = setTimeout(() => setFading(true), cycleMs);
    const again = setTimeout(() => setSeen((n) => n + 1), cycleMs + FADE_MS);
    // Reduced motion that turns on mid-cycle stops the loop, and a running fade comes back.
    const onChange = () => {
      if (!reduce.matches) return;
      clearTimeout(fade);
      clearTimeout(again);
      setFading(false);
    };
    reduce.addEventListener("change", onChange);
    return () => {
      clearTimeout(fade);
      clearTimeout(again);
      reduce.removeEventListener("change", onChange);
    };
  }, [run, cycleMs]);
  return (
    // The thread's space-y gap would push this full-height block 20px past the scroller
    // (a hidden live region follows it), so an empty chat could scroll; mb-0 cancels it.
    <div
      ref={rootRef}
      className={`mb-0 flex h-full flex-col items-center justify-center px-6 pb-[6vh] transition-opacity ease-out motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-1 motion-safe:animation-duration-500 ${fading ? "opacity-0" : ""}`}
      // The fade-out lasts as long as the loop waits for it; a duration class would set the entry animation too.
      style={{ transitionDuration: `${FADE_MS}ms` }}
    >
      <p
        className="text-balance text-center [font-family:var(--font-display)] [font-optical-sizing:auto] text-[clamp(1.5rem,3.2vw,2.25rem)] font-medium leading-tight tracking-tight text-foreground dark:font-[550] dark:tracking-[-0.03em]"
        dir="auto"
      >
        <TypedLine key={run} text={text} />
      </p>
      {run === 0 ? null : canMorphPhrase(question, getActiveLocale()) ? (
        <MorphPhrase
          key={run}
          text={question}
          height={30}
          startMs={welcomeEnd}
          endless
          className="mt-4 text-foreground"
          flipClassName="text-primary"
        />
      ) : (
        <p
          key={run}
          className="mt-3 text-balance text-center [font-family:var(--font-display)] [font-optical-sizing:auto] text-[clamp(1.5rem,3.2vw,2.25rem)] font-medium leading-tight tracking-tight text-muted-foreground dark:font-[550] dark:tracking-[-0.03em] dark:text-primary"
          dir="auto"
        >
          {question.split(" ").map((word, i) => (
            <span key={i}>
              {i > 0 && " "}
              <span
                className="inline-block motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-1 motion-safe:fill-mode-backwards motion-safe:duration-500 motion-safe:ease-out"
                style={{ animationDelay: `${welcomeEnd + i * 530}ms` }}
              >
                {word}
              </span>
            </span>
          ))}
        </p>
      )}
    </div>
  );
}
