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

/**
 * Scroll the chat to the card of the call that made a version.
 *
 * Args:
 *   artifactId: The artifact.
 *   version: The version's number.
 *
 * Returns:
 *   False when the chat does not show that card.
 */
export function showInChat(artifactId: string, version: number): boolean {
  const card = document.querySelector<HTMLElement>(
    `[data-artifact-card="${CSS.escape(cardKey(artifactId, version))}"]`,
  );
  if (!card) return false;
  card.scrollIntoView({ block: "center", behavior: "smooth" });
  card.focus({ preventScroll: true });
  return true;
}

/** The version menu: every version, newest first, and a link to the chat message of the shown one. */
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
  const current = versions.find((v) => v.number === shown);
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
      {current?.message_id != null && (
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
