"use client";

/* The parts of the Browser tab's toolbar that the browser of the desktop app and the browser of the engine share. */

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CopyButton } from "@/shared/ui/copy-button";
import { CaretRight, Check, Info, Lock } from "@/shared/ui/icons";
import {
  DropdownMenuItem,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
} from "@/shared/ui/primitives/dropdown-menu";

import { addressText, splitAddress } from "./browser-state";

/** The color of the address field. */
const STRIP = "bg-[var(--surface-3)] dark:bg-[var(--surface-2)]";
/** The color of the row of buttons. */
export const TOOLBAR = "bg-[var(--surface-1)]";

/** One submenu of the More menu: the present choice on its row, and a check on it inside. */
export function ChoiceMenu({
  label,
  choices,
  value,
  onChoose,
}: {
  label: string;
  choices: Array<{ id: string; label: string; disabled?: boolean }>;
  value: string;
  onChoose: (id: string) => void;
}) {
  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger>
        <span className="flex-1 truncate text-start">{label}</span>
        <span className="text-muted-foreground">{choices.find((c) => c.id === value)?.label}</span>
        <CaretRight aria-hidden className="size-3 text-muted-foreground rtl:-scale-x-100" />
      </DropdownMenuSubTrigger>
      <DropdownMenuSubContent>
        {choices.map((choice) => (
          <DropdownMenuItem
            key={choice.id}
            disabled={choice.disabled}
            onSelect={() => onChoose(choice.id)}
          >
            <span className="flex-1 text-start">{choice.label}</span>
            <Check
              aria-hidden
              className={cn("size-4 shrink-0 text-primary", choice.id !== value && "invisible")}
            />
          </DropdownMenuItem>
        ))}
      </DropdownMenuSubContent>
    </DropdownMenuSub>
  );
}

/**
 * The Chrome-style address bar: the host strong and the rest muted until the cursor is in it.
 * It always shows the page's address, except while it holds text that the user typed.
 */
export function Omnibox({
  url,
  onNavigate,
  inputRef,
}: {
  url: string;
  onNavigate: (url: string) => void;
  inputRef: React.RefObject<HTMLInputElement | null>;
}) {
  const [focused, setFocused] = React.useState(false);
  // The user's own text; null while there is none.
  const [typed, setTyped] = React.useState<string | null>(null);
  const address = typed ?? addressText(url);
  // A page can arrive while the cursor waits here, as a home page does. The next key must
  // replace its address, as after a click in the bar. An emptied bar holds no text to keep.
  React.useLayoutEffect(() => setTyped((text) => text || null), [url]);
  React.useLayoutEffect(() => {
    const input = inputRef.current;
    if (typed === null && input && document.activeElement === input) input.select();
  }, [url, typed, inputRef]);
  // Another tab comes in front: a hidden bar has no cursor, and the browser may send no blur for it.
  React.useLayoutEffect(
    () => () => {
      setFocused(false);
      setTyped(null);
    },
    [],
  );
  const parts = focused || typed !== null ? null : splitAddress(url);
  const go = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const next = address.trim();
    if (!next) return;
    setTyped(null);
    (document.activeElement as HTMLElement | null)?.blur();
    onNavigate(next);
  };
  return (
    <form
      dir="ltr"
      onSubmit={go}
      className={cn(
        "flex h-[34px] min-w-0 flex-1 items-center gap-2 ps-1 pe-1.5 text-foreground",
        STRIP,
      )}
    >
      <span className="grid size-7 shrink-0 place-items-center text-muted-foreground">
        {typed === null && url.startsWith("https:") ? (
          <Lock aria-hidden className="size-3.5" />
        ) : (
          <Info aria-hidden className="size-3.5" />
        )}
      </span>
      <div className="relative min-w-0 flex-1">
        <input
          ref={inputRef}
          value={address}
          onChange={(event) => setTyped(event.target.value)}
          onFocus={(event) => {
            setFocused(true);
            event.currentTarget.select();
          }}
          onBlur={() => {
            setFocused(false);
            setTyped(null);
          }}
          placeholder={msg("agent.browser.address")}
          aria-label={msg("agent.browser.address")}
          spellCheck={false}
          autoCapitalize="off"
          autoCorrect="off"
          className={cn(
            "h-7 w-full bg-transparent text-[13px] outline-none placeholder:text-muted-foreground",
            parts && "text-transparent",
          )}
        />
        {parts && (
          <span
            aria-hidden
            className="pointer-events-none absolute inset-0 flex items-center truncate text-[13px]"
          >
            <span className="text-foreground">{parts.host}</span>
            <span className="text-muted-foreground">{parts.rest}</span>
          </span>
        )}
      </div>
      {url && url !== "about:blank" && (
        <CopyButton
          type="button"
          text={url}
          ariaLabel={msg("agent.browser.copy_url")}
          copiedAriaLabel={msg("agent.browser.copied")}
          className="rounded-none"
        />
      )}
    </form>
  );
}
