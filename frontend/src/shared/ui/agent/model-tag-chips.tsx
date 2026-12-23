"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { modelLogoSlug } from "@/shared/lib/model-provider";
import { X } from "@/shared/ui/icons";
import { ProviderLogo } from "@/shared/ui/provider-logo";

import type { ModelTag } from "./types";

/** The models a message tags, each with its logo and name; `onRemove` adds a remove button. */
export function ModelTagChips({
  tags,
  onRemove,
}: {
  tags: readonly ModelTag[];
  onRemove?: (value: string) => void;
}) {
  return (
    <ul aria-label={msg("agent.model_tags.label")} className="flex max-w-full flex-wrap gap-1.5">
      {tags.map((tag) => (
        <li
          key={tag.value}
          data-model-tag
          className="inline-flex h-6 min-w-0 max-w-full items-center gap-1.5 rounded-md border border-border bg-card px-2 text-xs"
        >
          <ProviderLogo slug={modelLogoSlug(tag.value)} size={12} />
          <span title={`${tag.label} (${tag.value})`} className="truncate font-medium text-foreground/80" dir="ltr">
            {tag.label}
          </span>
          {onRemove && (
            <button
              type="button"
              onClick={() => onRemove(tag.value)}
              aria-label={formatMsg("agent.model_tags.remove", { model: tag.label })}
              className="relative -me-1 flex size-4 shrink-0 cursor-pointer items-center justify-center rounded text-muted-foreground before:absolute before:-inset-1 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 any-pointer-coarse:before:-inset-3.5"
            >
              <X className="size-3" aria-hidden />
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}
