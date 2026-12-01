"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ArrowLeft, Check, Copy, DownloadSimple } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import { downloadName } from "../lib/frame-document";
import { appNetworkOn, type ArtifactKind } from "../lib/types";

export type ArtifactView = "preview" | "code";

/**
 * The dir for an artifact title. Chromium gives dir="auto" "ltr" when the text has no letter
 * (for example "2026"), so such a title gets no dir and keeps the UI direction (SKY-1070).
 * A letter is close to, not the same as, a bidi strong character: rare cases such as
 * modifier letters (U+02B9) or Roman numerals can resolve differently.
 */
export const titleDir = (text: string) => (/\p{L}/u.test(text) ? "auto" : undefined);

/** The kind's name for the header and the chat card. */
export function kindLabel(kind: ArtifactKind | null): string {
  switch (kind) {
    case "markdown":
      return msg("artifacts.kind.markdown");
    case "code":
      return msg("artifacts.kind.code");
    case "html":
      return msg("artifacts.kind.html");
    case "svg":
      return msg("artifacts.kind.svg");
    case "diagram":
      return msg("artifacts.kind.diagram");
    case "react":
      return msg("artifacts.kind.react");
    case "app":
      return msg("artifacts.kind.app");
    default:
      return msg("artifacts.kind.other");
  }
}

/** The artifact's header: title, version menu, Preview and Code, the library and share actions, copy and download. */
export function ArtifactHeader({
  title,
  kind,
  content,
  view,
  onView,
  versions,
  actions,
  onBack,
}: {
  title: string;
  kind: ArtifactKind | null;
  /** The text that copy and download take; null while nothing loaded. */
  content: string | null;
  view: ArtifactView;
  onView: (view: ArtifactView) => void;
  /** The version menu, once the versions loaded. */
  versions?: React.ReactNode;
  /** "Save to library" and Share (SKY-1057); absent while nothing saved shows. */
  actions?: React.ReactNode;
  /** The phone view's way back to the chat. */
  onBack?: () => void;
}) {
  const [copied, setCopied] = React.useState(false);
  React.useEffect(() => {
    if (!copied) return;
    const id = window.setTimeout(() => setCopied(false), 1500);
    return () => window.clearTimeout(id);
  }, [copied]);

  const copy = () => {
    if (content === null) return;
    void navigator.clipboard?.writeText(content).then(() => setCopied(true), () => {});
  };
  const download = () => {
    if (content === null) return;
    const url = URL.createObjectURL(new Blob([content], { type: "text/plain;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = downloadName(title, kind ?? "code");
    a.click();
    // Some browsers start the download after the click returns.
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  };
  const name = title || msg("artifacts.untitled");
  const viewClass = (active: boolean) =>
    cn(
      "h-7 rounded-md px-2.5 text-xs font-medium transition-colors",
      active ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground",
    );

  // Below 32rem of pane width the controls take a second row, so the title keeps room (SKY-1065).
  return (
    <div className="@container shrink-0 border-b border-border/60">
      <div className="flex min-h-11 flex-wrap items-center gap-x-2 gap-y-1 px-2 py-1.5 @lg:h-11 @lg:flex-nowrap @lg:py-0">
        {onBack && (
          <Button variant="ghost" size="icon-sm" aria-label={msg("artifacts.back")} onClick={onBack}>
            <ArrowLeft className="rtl:-scale-x-100" aria-hidden />
          </Button>
        )}
        {/* The group takes its direction from the title, its first strong text, so an RTL title and its label start on the right in the LTR UI (SKY-1070).
            A dir on the title would hide its text from that check; the label's own dir keeps its words in UI order. */}
        <div dir={titleDir(name)} className="flex min-w-0 flex-1 items-baseline gap-2">
          <h2 className="truncate text-sm font-medium text-foreground">
            {name}
          </h2>
          {/* The title gives up its width first, and the label's cap keeps 3rem of it; a min-width would pad a short title. */}
          <span dir="auto" className="min-w-0 max-w-[calc(100%-3.5rem)] shrink-[0.01] truncate text-xs text-muted-foreground">
            {kindLabel(kind)}
          </span>
          {kind === "app" && content !== null && appNetworkOn(content) && (
            <span
              title={msg("artifacts.runtime.network_on_hint")}
              className="shrink-0 rounded-md bg-amber-500/15 px-1.5 py-0.5 text-xs font-medium text-amber-700 dark:text-amber-300"
            >
              {msg("artifacts.runtime.network_on")}
            </span>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2 @max-lg:basis-full">
          {versions}
          <div className="flex shrink-0 items-center gap-0.5 rounded-lg bg-muted/40 p-0.5">
            <button
              type="button"
              aria-pressed={view === "preview"}
              className={viewClass(view === "preview")}
              onClick={() => onView("preview")}
            >
              {msg("artifacts.preview")}
            </button>
            <button
              type="button"
              aria-pressed={view === "code"}
              className={viewClass(view === "code")}
              onClick={() => onView("code")}
            >
              {msg("artifacts.code")}
            </button>
          </div>
          {actions}
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={copied ? msg("artifacts.copied") : msg("artifacts.copy")}
            disabled={content === null}
            onClick={copy}
          >
            {copied ? <Check aria-hidden /> : <Copy aria-hidden />}
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={msg("artifacts.download")}
            disabled={content === null}
            onClick={download}
          >
            <DownloadSimple aria-hidden />
          </Button>
        </div>
      </div>
    </div>
  );
}
