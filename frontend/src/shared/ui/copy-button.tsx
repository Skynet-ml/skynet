"use client";

import * as React from "react";
import { motion, useReducedMotion } from "motion/react";

import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";

/**
 * Shared copy-to-clipboard state: `copy(text)` writes to the clipboard and
 * flips `copied` on for `resetMs` so the caller's glyph/label can show
 * success. Resolves to whether the write succeeded (clipboard access can be
 * denied); re-copying restarts the timer.
 */
export function useCopyToClipboard(resetMs = 1500) {
  const [copied, setCopied] = React.useState(false);
  const timer = React.useRef<number | null>(null);
  React.useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );
  const copy = React.useCallback(
    async (text: string) => {
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        return false;
      }
      setCopied(true);
      if (timer.current !== null) window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setCopied(false), resetMs);
      return true;
    },
    [resetMs],
  );
  return { copied, copy };
}

// The Copy icon as strokes. The left and bottom sides of the front sheet bend into the check. The
// other sides follow the tip of the check and pull back into it.
const BACK_SHEET = "M88 88L88 40L216 40L216 168L168 168";
const FRONT_CORNER = "M40 144L40 216L168 216";
const FRONT_REST = "M168 216L168 88L40 88L40 144";
const CHECK = "M40 144L96 200L224 72";
const CHECK_TIP = "M224 72L224 72L224 72L224 72";
const MORPH = { duration: 0.3, ease: [0.3, 0, 0.1, 1], opacity: { duration: 0.15 } } as const;

/**
 * The app-standard copy glyph: a Copy icon whose front sheet unfolds into a
 * check mark while `copied` is on. Use inside custom-styled buttons; plain
 * icon-only controls should use {@link CopyButton} instead.
 */
export function CopyGlyph({
  copied,
  className,
  checkClassName,
}: {
  copied: boolean;
  className?: string;
  checkClassName?: string;
}) {
  const transition = useReducedMotion() ? { duration: 0 } : MORPH;
  return (
    <span className="inline-flex shrink-0">
      <svg
        viewBox="0 0 256 256"
        width="1em"
        height="1em"
        fill="none"
        stroke="currentColor"
        strokeWidth={24}
        strokeLinecap="round"
        strokeLinejoin="round"
        className={cn(className, copied && checkClassName)}
        aria-hidden="true"
      >
        <motion.path
          d={BACK_SHEET}
          initial={false}
          animate={{ pathLength: copied ? 0 : 1, opacity: copied ? 0 : 1 }}
          transition={transition}
        />
        <motion.path
          initial={false}
          animate={{
            d: copied ? CHECK_TIP : FRONT_REST,
            pathLength: copied ? 0 : 1,
            opacity: copied ? 0 : 1,
          }}
          transition={transition}
        />
        <motion.path
          initial={false}
          animate={{ d: copied ? CHECK : FRONT_CORNER }}
          transition={transition}
        />
      </svg>
    </span>
  );
}

interface CopyButtonProps
  extends Omit<React.ComponentProps<typeof Button>, "onClick" | "children" | "aria-label"> {
  /** The clipboard payload. */
  text: string;
  ariaLabel: string;
  /** Optional label announced while the check mark is showing. */
  copiedAriaLabel?: string;
  /** How long the check mark stays after a copy. */
  copiedMs?: number;
  /** Fired after a successful copy — e.g. to raise a toast. */
  onCopied?: () => void;
  /** Fired when clipboard access is denied. */
  onCopyError?: () => void;
  iconClassName?: string;
  /** Stop the click from reaching row/card handlers behind the button. */
  stopPropagation?: boolean;
}

/**
 * The app-standard copy button: an icon Button whose Copy glyph morphs into a
 * check mark after a successful copy. Extra props (including Radix tooltip
 * trigger injections) pass through to the underlying Button.
 */
export function CopyButton({
  text,
  ariaLabel,
  copiedAriaLabel,
  copiedMs,
  onCopied,
  onCopyError,
  variant = "ghost",
  size = "icon-xs",
  iconClassName = "size-3.5",
  stopPropagation,
  ...rest
}: CopyButtonProps) {
  const { copied, copy } = useCopyToClipboard(copiedMs);
  return (
    <Button
      variant={variant}
      size={size}
      {...rest}
      aria-label={copied && copiedAriaLabel ? copiedAriaLabel : ariaLabel}
      onClick={async (e) => {
        if (stopPropagation) e.stopPropagation();
        if (await copy(text)) onCopied?.();
        else onCopyError?.();
      }}
    >
      <CopyGlyph copied={copied} className={iconClassName} />
    </Button>
  );
}
