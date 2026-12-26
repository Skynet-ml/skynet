"use client";

import * as React from "react";

import { cn } from "@/shared/lib/utils";

/** The one shake of a refused field: transform only, so nothing beside it moves. */
const SHAKE: Keyframe[] = ["0", "-4px", "4px", "-3px", "2px", "0"].map((x) => ({
  transform: `translateX(${x})`,
}));
const SHAKE_MS = 240;

/**
 * Shake a refused field once. A field inside a bar that draws the border
 * (`data-field-bar`) moves with its bar. Does nothing with reduced motion.
 */
export function shakeField(field: Element | null): void {
  const target = field?.closest("[data-field-bar]") ?? field;
  // jsdom has no Web Animations.
  if (!target?.animate) return;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  target.animate(SHAKE, { duration: SHAKE_MS, easing: "ease-out" });
}

/** After a refused submit, shake every field the form marks invalid and focus the first. */
export function refuseInvalidFields(form: Element | null): void {
  // The marks are there after the render that this submit causes.
  requestAnimationFrame(() => {
    const fields = form?.querySelectorAll<HTMLElement>('[aria-invalid="true"]') ?? [];
    fields.forEach(shakeField);
    fields[0]?.focus();
  });
}

/**
 * The error of one field, from a submit or save.
 *
 * `refuse` is for a value that is wrong: the field turns red, takes the focus
 * and shakes, also when the same error comes again. `report` is for a fault
 * that the value did not cause (network, server): only the message shows.
 * Spread `field` on the input and pass `message` and `messageId` to
 * `FieldMessage`; call `clear` when the value changes. A save calls `begin`:
 * it clears the error and returns whether the field is still on view with the
 * value that was sent. An answer that comes too late for that must not mark it.
 */
export function useFieldError<T extends HTMLElement = HTMLInputElement>() {
  const messageId = React.useId();
  const ref = React.useRef<T>(null);
  // A new object for each refusal, so an equal message shakes again.
  const [error, setError] = React.useState<{ message: string; refused: boolean } | null>(null);
  React.useEffect(() => {
    if (!error?.refused) return;
    ref.current?.focus();
    shakeField(ref.current);
  }, [error]);
  const refuse = React.useCallback((message: string) => setError({ message, refused: true }), []);
  const report = React.useCallback((message: string) => setError({ message, refused: false }), []);
  // Counts the changes of the value, so a late answer can tell that it is not for this one.
  const changes = React.useRef(0);
  const clear = React.useCallback(() => {
    changes.current += 1;
    setError(null);
  }, []);
  const begin = React.useCallback(() => {
    clear();
    const sent = changes.current;
    return () =>
      changes.current === sent &&
      ref.current !== null &&
      // A dialog that closes keeps its fields until its exit motion ends.
      !ref.current.closest('[role="dialog"][data-state="closed"]');
  }, [clear]);
  return {
    message: error?.message ?? null,
    messageId,
    refuse,
    report,
    clear,
    begin,
    field: {
      ref,
      "aria-invalid": error?.refused || undefined,
      "aria-describedby": error ? messageId : undefined,
    },
  };
}

/**
 * The message line under a field. It keeps the height of one line while it is
 * empty, so a message does not move the form.
 */
export function FieldMessage({
  id,
  message,
  className,
}: {
  id: string;
  message: string | null;
  className?: string;
}) {
  return (
    <div className={cn("min-h-[1lh] text-xs leading-snug", className)}>
      {message && (
        <p
          id={id}
          role="alert"
          dir="auto"
          className="text-destructive animate-in fade-in-0 duration-150 motion-reduce:animate-none"
        >
          {message}
        </p>
      )}
    </div>
  );
}
