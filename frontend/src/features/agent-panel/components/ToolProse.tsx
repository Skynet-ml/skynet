"use client";

import * as React from "react";
import { msg } from "@/shared/lib/messages";
import { looksLikeMarkdown } from "@/shared/lib/markdown-hint";
import { cn } from "@/shared/lib/utils";

import { outputMask } from "./OutputBox";
import { ShowMoreButton } from "./ShowMoreButton";

// The feature barrel (and with it every tool row) sits in the app shell's static
// graph, so the markdown parser loads only once a body with markdown opens.
const MessageMarkdown = React.lazy(() =>
  import("@/shared/ui/agent/message-markdown").then((m) => ({ default: m.MessageMarkdown })),
);

// Longer text opens folded, so one report does not push the chat away.
const FOLD_LINES = 24;
const FOLD_CHARS = 1800;

/** A small label above a part of a tool's body. */
export function Section({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="mb-1 text-[0.6875rem]/[1.55] font-medium text-muted-foreground/70">
        {label}
      </div>
      {children}
    </div>
  );
}

/** Text that a person or a model wrote, as the chat shows it: markdown when it has any. */
export function ToolProse({ text }: { text: string }) {
  const [expanded, setExpanded] = React.useState(false);
  const value = text.trim();
  const long = value.length > FOLD_CHARS || value.split("\n").length > FOLD_LINES;
  const folded = long && !expanded;
  const plain = (
    <p dir="auto" className="whitespace-pre-wrap">
      {value}
    </p>
  );
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div
        className={cn(
          "min-w-0 text-[0.8125rem] leading-relaxed text-foreground/90 wrap-anywhere",
          folded && "max-h-80 overflow-hidden",
        )}
        style={folded ? { maskImage: outputMask(false, true) } : undefined}
      >
        {looksLikeMarkdown(value) ? (
          <React.Suspense fallback={plain}>
            <MessageMarkdown content={value} />
          </React.Suspense>
        ) : (
          plain
        )}
      </div>
      {long && (
        <ShowMoreButton
          expanded={expanded}
          label={msg("shared.agent.show_more")}
          onClick={() => setExpanded((v) => !v)}
        />
      )}
    </div>
  );
}
