"use client";

/**
 * Draws a Mermaid diagram, as the Claude and Codex apps do. The message
 * renderer loads this module only when a reply holds a `mermaid` fence, so
 * Mermaid stays out of every other chat.
 */

import * as React from "react";
import mermaid from "mermaid";

import { msg } from "@/shared/lib/messages";
import {
  ArrowsOut,
  Copy,
  DownloadSimple,
  MagnifyingGlassMinus,
  MagnifyingGlassPlus,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { LoadingState } from "@/shared/ui/loading-state";
import { Bone } from "@/shared/ui/skeleton";
import { svgDataUrl } from "./markdown-source";

const ZOOM_MIN = 0.5;
const ZOOM_MAX = 8;
// Claude caps the copied image's longer side.
const PNG_MAX_SIDE = 4096;

let renders = 0;

/** Call `onChange` when the app switches between light and dark. */
function subscribeTheme(onChange: () => void) {
  const observer = new MutationObserver(onChange);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
  return () => observer.disconnect();
}

function readDark() {
  return document.documentElement.classList.contains("dark");
}

/**
 * Give the diagram's root its drawn size in pixels.
 *
 * Mermaid writes `width="100%"` and a max-width style with no height, which
 * gives an <img> no natural size (it collapses, and a PNG export is 300x150).
 *
 * Args:
 *   svg: The SVG text from Mermaid.
 *
 * Returns:
 *   The SVG with width and height from its viewBox, or the input when it has no viewBox.
 */
function sizedSvg(svg: string): string {
  const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
  const root = doc.documentElement;
  const [, , width = 0, height = 0] = (root.getAttribute("viewBox") ?? "").trim().split(/[\s,]+/).map(Number);
  if (!(width > 0) || !(height > 0)) return svg;
  root.setAttribute("width", String(Math.ceil(width)));
  root.setAttribute("height", String(Math.ceil(height)));
  root.style.removeProperty("max-width");
  return new XMLSerializer().serializeToString(root);
}

/**
 * Draw the diagram as a PNG at twice its size, on the page's background color, as in Codex.
 *
 * Args:
 *   svg: The rendered diagram.
 *
 * Returns:
 *   The PNG, or null when the browser cannot draw it.
 */
async function diagramPng(svg: string): Promise<Blob | null> {
  const img = new Image();
  img.src = svgDataUrl(svg);
  await img.decode();
  const scale = Math.min(2, PNG_MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight, 1));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(img.naturalWidth * scale);
  canvas.height = Math.round(img.naturalHeight * scale);
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.fillStyle = getComputedStyle(document.body).backgroundColor;
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
}

function DiagramActions({ svg, onExpand }: { svg: string; onExpand: () => void }) {
  // The PNG goes in as a promise, so the write starts inside the click (Safari
  // drops the click's permission across an await).
  const copy = () =>
    navigator.clipboard.write([
      new ClipboardItem({
        "image/png": diagramPng(svg).then((png) => png ?? Promise.reject(new Error("no PNG"))),
      }),
    ]);
  const download = async () => {
    const png = await diagramPng(svg);
    if (!png) return;
    const url = URL.createObjectURL(png);
    const a = document.createElement("a");
    a.href = url;
    a.download = "diagram.png";
    a.click();
    // Revoking at once can cancel the download in some browsers.
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  };
  return (
    <div className="absolute top-1 end-1 flex gap-0.5 rounded-md bg-[var(--md-code-bg,var(--surface-2))] opacity-0 transition-opacity group-hover/diagram:opacity-100 focus-within:opacity-100 any-pointer-coarse:opacity-100">
      {/* Plain http, as in a paired browser on the network, has no clipboard for images. */}
      {typeof ClipboardItem !== "undefined" && (
        <Button
          variant="ghost"
          size="icon-xs"
          aria-label={msg("shared.agent.copy_diagram_image")}
          onClick={() => void copy().catch(() => {})}
        >
          <Copy className="size-3.5" aria-hidden="true" />
        </Button>
      )}
      <Button
        variant="ghost"
        size="icon-xs"
        aria-label={msg("shared.agent.download_diagram")}
        onClick={() => void download().catch(() => {})}
      >
        <DownloadSimple className="size-3.5" aria-hidden="true" />
      </Button>
      <Button
        variant="ghost"
        size="icon-xs"
        aria-label={msg("shared.agent.expand_diagram")}
        aria-haspopup="dialog"
        onClick={onExpand}
      >
        <ArrowsOut className="size-3.5" aria-hidden="true" />
      </Button>
    </div>
  );
}

/** The diagram in a dialog, with zoom buttons and Ctrl or Cmd with the wheel, as in Claude. */
function DiagramDialog({
  svg,
  open,
  onOpenChange,
}: {
  svg: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [zoom, setZoom] = React.useState(1);
  const clamp = (z: number) => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, z));
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) setZoom(1);
        onOpenChange(next);
      }}
    >
      <DialogContent
        aria-describedby={undefined}
        className="flex h-[85vh] w-[90vw] max-w-[90vw] flex-col px-4 pt-12 pb-4 sm:max-w-[90vw]"
      >
        <DialogTitle className="sr-only">{msg("shared.agent.expand_diagram")}</DialogTitle>
        <div className="absolute top-3 start-3 flex gap-1">
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={msg("shared.agent.diagram_zoom_out")}
            onClick={() => setZoom((z) => clamp(z / 1.25))}
          >
            <MagnifyingGlassMinus className="size-3.5" aria-hidden="true" />
          </Button>
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={msg("shared.agent.diagram_zoom_in")}
            onClick={() => setZoom((z) => clamp(z * 1.25))}
          >
            <MagnifyingGlassPlus className="size-3.5" aria-hidden="true" />
          </Button>
        </div>
        <div
          className="min-h-0 flex-1 overflow-auto"
          onWheel={(e) => {
            if (!e.ctrlKey && !e.metaKey) return;
            e.preventDefault();
            setZoom((z) => clamp(z * (e.deltaY < 0 ? 1.1 : 1 / 1.1)));
          }}
        >
          <img
            src={svgDataUrl(svg)}
            alt="Mermaid"
            className="m-auto max-w-none"
            style={{ width: `${zoom * 100}%` }}
          />
        </div>
      </DialogContent>
    </Dialog>
  );
}

export default function MarkdownMermaid({ code, onError }: { code: string; onError: () => void }) {
  const [svg, setSvg] = React.useState<string | null>(null);
  const [expanded, setExpanded] = React.useState(false);
  const dark = React.useSyncExternalStore(subscribeTheme, readDark, () => false);
  React.useEffect(() => {
    let live = true;
    // Strict mode drops click handlers and HTML labels; plain SVG labels also draw inside an <img>.
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      // Otherwise a parse error leaves Mermaid's error diagram on the page body.
      suppressErrorRendering: true,
      theme: dark ? "dark" : "default",
      htmlLabels: false,
      flowchart: { htmlLabels: false },
    });
    mermaid
      .render(`md-mermaid-${++renders}`, code)
      .then(({ svg: out }) => live && setSvg(sizedSvg(out)))
      .catch(() => live && onError());
    return () => {
      live = false;
    };
  }, [code, dark, onError]);
  if (svg === null)
    return (
      <LoadingState
        name="mermaid-diagram"
        className="h-24 py-0"
        skeleton={<Bone className="h-24 w-full" />}
      />
    );
  // An <img> never runs the diagram's scripts or loads its links, as with SVG fences.
  return (
    <div className="group/diagram relative w-fit max-w-full">
      <img
        src={svgDataUrl(svg)}
        alt="Mermaid"
        className="max-h-[32rem] max-w-full"
        onError={onError}
      />
      <DiagramActions svg={svg} onExpand={() => setExpanded(true)} />
      <DiagramDialog svg={svg} open={expanded} onOpenChange={setExpanded} />
    </div>
  );
}
