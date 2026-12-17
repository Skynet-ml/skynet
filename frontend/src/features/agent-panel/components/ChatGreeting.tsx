"use client";

import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveLocale } from "@/shared/lib/runtime-locale";
import { MorphPhrase } from "@/shared/ui/morph-phrase";
import { canMorphPhrase } from "@/shared/ui/wordmark-alphabet";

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
  return (
    // The thread's space-y gap would push this full-height block 20px past the scroller
    // (a hidden live region follows it), so an empty chat could scroll; mb-0 cancels it.
    <div className="mb-0 flex h-full flex-col items-center justify-center px-6 pb-[6vh] motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-1 motion-safe:duration-500">
      <p
        className="text-balance text-center [font-family:var(--font-display)] [font-optical-sizing:auto] text-[clamp(1.5rem,3.2vw,2.25rem)] font-medium leading-tight tracking-tight text-foreground"
        dir="auto"
      >
        {text}
      </p>
      {canMorphPhrase(question, getActiveLocale()) ? (
        <MorphPhrase text={question} height={30} className="mt-4 text-foreground" />
      ) : (
        <p
          className="mt-3 text-balance text-center [font-family:var(--font-display)] [font-optical-sizing:auto] text-[clamp(1.5rem,3.2vw,2.25rem)] font-medium leading-tight tracking-tight text-muted-foreground"
          dir="auto"
        >
          {question.split(" ").map((word, i) => (
            <span key={i}>
              {i > 0 && " "}
              <span
                className="inline-block motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-1 motion-safe:fill-mode-backwards motion-safe:duration-500 motion-safe:ease-out"
                style={{ animationDelay: `${350 + i * 800}ms` }}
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
