"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { CaretDown, ChatCenteredDots, Check } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";

import type { ArtifactVersion } from "../lib/types";

/** The chat card's attribute value for one version of one artifact. */
export function cardKey(artifactId: string, version: number): string {
  return `${artifactId}:${version}`;
}

// The chat hides with the `hidden` class; a wizard step it left hides with the attribute.
const HIDDEN = ".hidden, [hidden]";

// The chat cards on the page, by `cardKey`, with a count for a key that two cards share.
const cards = new Map<string, number>();
const cardListeners = new Set<() => void>();

function changeCards(key: string, by: number) {
  const count = (cards.get(key) ?? 0) + by;
  if (count > 0) cards.set(key, count);
  else cards.delete(key);
  cardListeners.forEach((listener) => listener());
}

function subscribeCards(listener: () => void) {
  cardListeners.add(listener);
  return () => void cardListeners.delete(listener);
}

/**
 * Mark a chat card for one version as on the page while the caller is mounted.
 *
 * Args:
 *   key: The card's `cardKey`, or null when the card shows no version.
 */
export function useChatCard(key: string | null) {
  React.useEffect(() => {
    if (key === null) return;
    changeCards(key, 1);
    return () => changeCards(key, -1);
  }, [key]);
}

/**
 * Scroll the chat to the card of the call that made a version.
 *
 * Args:
 *   artifactId: The artifact.
 *   version: The version's number.
 *   frames: How many more frames to wait for a hidden card to show.
 *
 * Returns:
 *   False when no card for that version is on the page.
 */
export function showInChat(artifactId: string, version: number, frames = 10): boolean {
  const found = [
    ...document.querySelectorAll<HTMLElement>(
      `[data-artifact-card="${CSS.escape(cardKey(artifactId, version))}"]`,
    ),
  ];
  const card = found.find((c) => !c.closest(HIDDEN)) ?? found[0];
  if (!card) return false;
  // The host shows the chat in a React render that can come after this frame, so a hidden card waits for it.
  if (frames > 0 && card.closest(HIDDEN)) {
    requestAnimationFrame(() => void showInChat(artifactId, version, frames - 1));
    return true;
  }
  card.scrollIntoView({ block: "center", behavior: "smooth" });
  card.focus({ preventScroll: true });
  return true;
}

/** The version menu: every version, newest first, and a link to the chat card of the shown one. */
export function VersionSwitcher({
  artifactId,
  versions,
  shown,
  latest,
  onPick,
  onShowInChat,
}: {
  artifactId: string;
  versions: readonly ArtifactVersion[];
  /** The version on screen. */
  shown: number;
  latest: number;
  /** Pick a version; null is the latest. */
  onPick: (version: number | null) => void;
  /** Scroll the chat to the shown version's card; the host may first bring the chat on screen. */
  onShowInChat: () => void;
}) {
  const sorted = React.useMemo(
    () => [...versions].sort((a, b) => b.number - a.number),
    [versions],
  );
  // The agent's tools save no message id, so the button shows when the version's card is in the chat.
  const key = cardKey(artifactId, shown);
  const inChat = React.useSyncExternalStore(
    subscribeCards,
    () => cards.has(key),
    () => false,
  );
  return (
    <div className="flex items-center gap-1">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            size="xs"
            aria-label={formatMsg("artifacts.versions_label", { n: shown })}
          >
            {formatMsg("artifacts.version", { n: shown })}
            <CaretDown aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          {sorted.map((v) => (
            <DropdownMenuItem
              key={v.number}
              onSelect={() => onPick(v.number === latest ? null : v.number)}
            >
              <Check
                className={v.number === shown ? "size-3.5" : "invisible size-3.5"}
                aria-hidden
              />
              <span className="flex-1">{formatMsg("artifacts.version", { n: v.number })}</span>
              {v.number === latest && (
                <span className="text-xs text-muted-foreground">{msg("artifacts.latest")}</span>
              )}
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
      {inChat && (
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={msg("artifacts.show_in_chat")}
          onClick={onShowInChat}
        >
          <ChatCenteredDots aria-hidden />
        </Button>
      )}
    </div>
  );
}
