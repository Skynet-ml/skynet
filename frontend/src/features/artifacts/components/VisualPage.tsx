"use client";

import * as React from "react";

import type { ChatVisual } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { ArrowsOut, DownloadSimple } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { fitHeight, themedPage } from "../lib/visual-page";
import { readAppToken, saveFile, useDarkTheme } from "../lib/visual-browser";
import { PageFrame } from "./PageFrame";
import type { PageSelectionActions } from "./PageSelection";

// A page whose height follows its frame would grow with no end.
const MAX_GROWTHS = 5;

/** A page that an agent drew, in the artifact's sandboxed frame. */
export function VisualPage({
  page,
  onCite,
  onAskSide,
}: PageSelectionActions & { page: Extract<ChatVisual, { kind: "html" }> }) {
  const dark = useDarkTheme();
  const content = React.useMemo(() => themedPage(page.html, dark, readAppToken), [page.html, dark]);
  const title = page.title || msg("shared.agent.visualization");
  const [expanded, setExpanded] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [run, setRun] = React.useState(0);

  const box = React.useRef<HTMLDivElement>(null);
  const [width, setWidth] = React.useState(0);
  React.useLayoutEffect(() => {
    const element = box.current!;
    const measure = () => setWidth(element.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const [grown, setGrown] = React.useState({ width: 0, height: 0, count: 0 });
  const fitted = fitHeight(page, width);
  const height = grown.width === width ? Math.max(fitted, grown.height) : fitted;

  const grow = (wanted: number) => {
    if (wanted <= height) return;
    setGrown((last) => {
      const count = last.width === width ? last.count : 0;
      return count < MAX_GROWTHS ? { width, height: wanted, count: count + 1 } : last;
    });
  };
  // The message box is under the large view, so a use of the text closes that view.
  const collapseThen = (action: ((text: string) => void) | undefined) =>
    action &&
    ((text: string) => {
      setExpanded(false);
      action(text);
    });
  const frame = (inChat: boolean) => (
    <PageFrame
      key={run}
      content={content}
      title={title}
      onError={(text) =>
        setError(
          text === msg("artifacts.frame_navigated") ? text : msg("shared.agent.visualization_error"),
        )
      }
      onHeight={inChat ? grow : undefined}
      onCite={collapseThen(onCite)}
      onAskSide={collapseThen(onAskSide)}
    />
  );
  return (
    <div className="group/viz relative">
      <div ref={box} style={{ height }}>
        {frame(true)}
      </div>
      <div
        role="toolbar"
        aria-label={msg("shared.agent.visualization_actions")}
        className="absolute top-1 end-1 flex gap-0.5 rounded-md bg-background opacity-0 transition-opacity group-hover/viz:opacity-100 focus-within:opacity-100 any-pointer-coarse:opacity-100"
      >
        <CopyButton
          text={page.html}
          ariaLabel={msg("shared.agent.copy_code")}
          copiedAriaLabel={msg("shared.agent.copied")}
          copiedMs={2000}
        />
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label={msg("shared.agent.visualization_download")}
          onClick={() => saveFile(new Blob([content], { type: "text/html" }), "visualization.html")}
        >
          <DownloadSimple className="size-3.5" aria-hidden="true" />
        </Button>
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label={msg("shared.agent.visualization_expand")}
          aria-haspopup="dialog"
          onClick={() => setExpanded(true)}
        >
          <ArrowsOut className="size-3.5" aria-hidden="true" />
        </Button>
      </div>
      {error && (
        <InlineErrorRow
          message={error}
          action={
            <Button
              variant="outline"
              size="xs"
              onClick={() => {
                setError(null);
                setRun((count) => count + 1);
              }}
            >
              {msg("shared.agent.visualization_reload")}
            </Button>
          }
        />
      )}
      <Dialog open={expanded} onOpenChange={setExpanded}>
        <DialogContent
          aria-describedby={undefined}
          className="flex h-[90vh] w-[90vw] max-w-[90vw] flex-col px-4 pt-12 pb-4 sm:max-w-[90vw]"
        >
          <DialogTitle className="sr-only">{title}</DialogTitle>
          <div className="min-h-0 flex-1">{frame(false)}</div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
