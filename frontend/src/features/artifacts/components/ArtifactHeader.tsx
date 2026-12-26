"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { ArrowLeft, Check, Code, Copy, DownloadSimple, Eye } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Segmented } from "@/shared/ui/segmented";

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

/** The kind's name for the chat card; empty for an unknown kind, which shows no label. */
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
      return "";
  }
}

/** The artifact's header: version menu, Preview and Code, the share actions, copy and download. */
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
  /** Share (SKY-1057); absent while nothing saved shows. */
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
    void navigator.clipboard?.writeText(content).then(
      () => setCopied(true),
      () => {},
    );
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

  // The tab already names the artifact, so the header holds only its controls.
  return (
    <div className="shrink-0 border-b border-border/60">
      <div className="flex min-h-11 flex-wrap items-center justify-end gap-x-2 gap-y-1 px-2 py-1.5">
        <div className="me-auto flex items-center gap-2">
          {onBack && (
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={msg("artifacts.back")}
              onClick={onBack}
            >
              <ArrowLeft className="rtl:-scale-x-100" aria-hidden />
            </Button>
          )}
          {versions && <div className="flex shrink-0 items-center">{versions}</div>}
          {kind === "app" && content !== null && appNetworkOn(content) && (
            <span
              title={msg("artifacts.runtime.network_on_hint")}
              className="shrink-0 rounded-md bg-amber-500/15 px-1.5 py-0.5 text-xs font-medium text-amber-700 dark:text-amber-300"
            >
              {msg("artifacts.runtime.network_on")}
            </span>
          )}
        </div>
        <Segmented<ArtifactView>
          size="sm"
          iconOnly
          segmentClassName="min-w-9"
          value={view}
          onChange={onView}
          options={[
            {
              value: "preview",
              label: msg("artifacts.preview"),
              tip: msg("artifacts.preview"),
              icon: <Eye aria-hidden className="size-3.5" />,
            },
            {
              value: "code",
              label: msg("artifacts.code"),
              tip: msg("artifacts.code"),
              icon: <Code aria-hidden className="size-3.5" />,
            },
          ]}
        />
        {/* A pane too narrow for one row puts these below the version menu and the views. */}
        <div className="flex min-w-0 flex-wrap items-center justify-end gap-2">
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
