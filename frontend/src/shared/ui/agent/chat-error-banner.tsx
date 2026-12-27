"use client";

import * as React from "react";
import { XCircle } from "@/shared/ui/icons";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { RetryCountdownButton } from "@/shared/ui/agent/retry-countdown-button";
import { cn } from "@/shared/lib/utils";
import { shakeField } from "@/shared/ui/field-error";

interface ChatErrorBannerProps {
  message: React.ReactNode;
  retryLabel?: string;
  /** `automatic` is true when the countdown retries, and false for the user's click. */
  onRetry?: (automatic: boolean) => void;
  /**
   * For a model capacity error: seconds until the chat retries by itself.
   * Absent or null shows the plain retry button. Give the banner a new key for
   * each failure, so the countdown starts again.
   */
  retryInSeconds?: number | null;
  /** A compact icon action with a tooltip (e.g. "Add funds"), at the end of the row. */
  action?: React.ReactNode;
  /** False when the error is not new: a chat opened again, or an automatic retry that failed. */
  shake?: boolean;
  className?: string;
}

/** The style of an icon button in the banner, so a caller's action matches the retry button. */
export const CHAT_ERROR_ICON_BUTTON_CLASS =
  "size-[44px] shrink-0 border-[var(--danger-border)] bg-transparent text-[var(--danger)] shadow-none hover:bg-[var(--danger-dim)] hover:text-[var(--danger)] md:size-7 [@media(hover:none)_and_(pointer:coarse)]:size-[44px]";

/**
 * Whether `error` came while `view` was on screen. An error that was there
 * before the view opened is old, so its banner does not shake again.
 */
export function useErrorIsNew(view: React.Key | boolean, error: string | null): boolean {
  const [shown, setShown] = React.useState({ view, error, isNew: false });
  if (shown.view !== view || shown.error !== error) {
    setShown({ view, error, isNew: shown.view === view && error !== null });
  }
  return shown.isNew;
}

// Shared warm-toned error row for agent chat streams (auth/model/rate-limit
// failures): one rectangular row with an icon, the message and an icon action
// at the end (SKY-783).
export function ChatErrorBanner({
  message,
  retryLabel,
  onRetry,
  retryInSeconds,
  action,
  shake = true,
  className,
}: ChatErrorBannerProps) {
  const ref = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (shake) shakeField(ref.current);
  }, [message, shake]);
  return (
    <div
      ref={ref}
      role="alert"
      className={cn(
        "flex items-center gap-2.5 rounded-md border border-[var(--danger-border)] bg-[var(--danger-dim)] py-2 ps-3 pe-2",
        className,
      )}
    >
      <XCircle className="size-3.5 shrink-0 text-[var(--danger)]" aria-hidden="true" />
      <p
        className="max-h-32 min-w-0 flex-1 overflow-y-auto break-words text-pretty text-xs leading-[1.45] text-foreground/85"
        dir="auto"
      >
        {message}
      </p>
      {onRetry && retryInSeconds != null && (
        <RetryCountdownButton seconds={retryInSeconds} onRetry={onRetry} />
      )}
      {onRetry && retryLabel && retryInSeconds == null && (
        <RetryIconButton
          label={retryLabel}
          onClick={() => onRetry(false)}
          className={CHAT_ERROR_ICON_BUTTON_CLASS}
        />
      )}
      {action}
    </div>
  );
}
