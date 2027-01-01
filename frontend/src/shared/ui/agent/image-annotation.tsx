"use client";

/*
 * Drawing over an image in the composer before it goes out: a pen, an arrow, a text label and
 * an eraser. Done puts one flat picture in the place of the attached one.
 */

import { Dialog as DialogPrimitive } from "radix-ui";
import * as React from "react";

import {
  arrowPath,
  flattenMarks,
  LABEL_FONT,
  LABEL_WEIGHT,
  labelDirection,
  labelOutline,
  labelOutlineWidth,
  markAt,
  strokePath,
  type Mark,
  type Point,
  type Size,
} from "@/shared/lib/image-marks";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ArrowUpRight, ArrowUUpLeft, Eraser, PencilSimple, TextT, X } from "@/shared/ui/icons";
import { Kbd } from "@/shared/ui/kbd";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { readImageColorSpace } from "./image-color-space";

export interface AnnotationImage {
  id: string;
  name: string;
  url: string;
}

/** Opens the drawing window for an image in the viewer. Null where an image cannot change. */
export const AnnotateContext = React.createContext<((image: AnnotationImage) => void) | null>(null);

/** Gives the images of a draft the drawing window, when the host can replace a file. */
export function AnnotateImages({
  onReplace,
  children,
}: {
  onReplace?: (id: string, file: File) => void;
  children: React.ReactNode;
}) {
  const [image, setImage] = React.useState<AnnotationImage | null>(null);
  return (
    <AnnotateContext.Provider value={onReplace ? setImage : null}>
      {children}
      {image && onReplace && (
        <ImageAnnotation
          image={image}
          onClose={() => setImage(null)}
          onSave={(file) => {
            onReplace(image.id, file);
            setImage(null);
          }}
        />
      )}
    </AnnotateContext.Provider>
  );
}

type Tool = "draw" | "arrow" | "text" | "erase";

// The widths are in screen pixels, so a line looks the same on a small and on a large picture.
const STROKE = 4;
const LABEL = 20;

const TOOLS = [
  { id: "draw", key: "shared.annotate.draw", letter: "d", Icon: PencilSimple },
  { id: "arrow", key: "shared.annotate.arrow", letter: "a", Icon: ArrowUpRight },
  { id: "text", key: "shared.annotate.text", letter: "t", Icon: TextT },
  { id: "erase", key: "shared.annotate.erase", letter: "e", Icon: Eraser },
] as const;

/** The letter of a key. A layout without Latin letters, such as Hebrew, gives the letter at the key's place. */
function keyLetter(e: KeyboardEvent): string {
  const other = /^[\p{L}\p{M}]+$/u.test(e.key) && !/\p{Script=Latin}/u.test(e.key);
  return ((other && /^Key([A-Z])$/.exec(e.code)?.[1]) || e.key).toLowerCase();
}

/** The colours of the original file. A file that cannot be read gets the usual space. */
const colorSpaceOf = (url: string) =>
  fetch(url)
    .then((answer) => answer.blob())
    .then(readImageColorSpace)
    .catch(() => "srgb" as const);

const COLORS = [
  { value: "#ef4444", key: "shared.annotate.red" },
  { value: "#f59e0b", key: "shared.annotate.orange" },
  { value: "#22c55e", key: "shared.annotate.green" },
  { value: "#ffffff", key: "shared.annotate.white" },
  { value: "#000000", key: "shared.annotate.black" },
] as const;

const TOOL_CLASS =
  "flex size-8 cursor-pointer items-center justify-center rounded-soft text-white/70 press hover:bg-white/10 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white/60 disabled:cursor-default disabled:opacity-30";

export function ImageAnnotation({
  image,
  onClose,
  onSave,
}: {
  image: AnnotationImage;
  onClose: () => void;
  onSave: (file: File) => void;
}) {
  const picture = React.useRef<HTMLImageElement | null>(null);
  const nextId = React.useRef(0);
  const [size, setSize] = React.useState<Size | null>(null);
  const [tool, setTool] = React.useState<Tool>("draw");
  const [color, setColor] = React.useState<string>(COLORS[0].value);
  const [marks, setMarks] = React.useState<readonly Mark[]>([]);
  const [history, setHistory] = React.useState<ReadonlyArray<readonly Mark[]>>([]);
  const [line, setLine] = React.useState<{ pointer: number; width: number; points: Point[] } | null>(
    null,
  );
  const [label, setLabel] = React.useState<{ at: Point; size: number; text: string } | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [failed, setFailed] = React.useState(false);

  const commit = (next: readonly Mark[]) => {
    setHistory((prev) => [...prev, marks]);
    setMarks(next);
    return next;
  };
  const newId = () => (nextId.current += 1);
  const finishLabel = () => {
    if (!label) return marks;
    setLabel(null);
    const text = label.text.trim();
    if (!text) return marks;
    return commit([
      ...marks,
      { id: newId(), kind: "text", color, size: label.size, text, at: label.at },
    ]);
  };
  const undo = () => {
    if (label) return setLabel(null);
    const previous = history.at(-1);
    if (!previous || saving) return;
    setHistory(history.slice(0, -1));
    setMarks(previous);
  };
  const done = async () => {
    if (saving || line || !picture.current) return;
    const all = finishLabel();
    if (!all.length) return onClose();
    setSaving(true);
    setFailed(false);
    const target = picture.current;
    const file = await colorSpaceOf(image.url)
      .then((colorSpace) => flattenMarks(target, all, image.name, colorSpace))
      .catch(() => null);
    if (file) return onSave(file);
    setSaving(false);
    setFailed(true);
  };

  const chooseTool = (id: Tool) => {
    finishLabel();
    setTool(id);
  };
  const onKey = React.useEffectEvent((e: KeyboardEvent) => {
    const tag = e.target instanceof Element ? e.target.tagName : null;
    if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || tag === "INPUT") return;
    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.code === "KeyZ") {
      e.preventDefault();
      undo();
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || saving || line) return;
    // Enter on a button presses that button.
    if (e.key === "Enter" && tag !== "BUTTON") {
      e.preventDefault();
      void done();
      return;
    }
    const next = TOOLS.find(({ letter }) => letter === keyLetter(e));
    if (next) chooseTool(next.id);
  });
  // A button that goes off loses the focus to the page, so the keys are read from the whole page.
  React.useEffect(() => {
    const listen = (e: KeyboardEvent) => onKey(e);
    document.addEventListener("keydown", listen);
    return () => document.removeEventListener("keydown", listen);
  }, []);

  const pointOf = (e: React.PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    const scale = size && box.width ? size.width / box.width : 1;
    const clamp = (value: number, max: number) => Math.max(0, Math.min(max, Math.round(value)));
    return {
      scale,
      at: {
        x: clamp((e.clientX - box.left) * scale, size?.width ?? 0),
        y: clamp((e.clientY - box.top) * scale, size?.height ?? 0),
      },
    };
  };
  const lineMark = (id: number): Mark | null => {
    if (!line || (tool !== "draw" && tool !== "arrow")) return null;
    const points = tool === "draw" ? line.points : [line.points[0]!, line.points.at(-1)!];
    const path =
      tool === "draw" ? strokePath(points) : arrowPath(points[0]!, points[1]!, line.width);
    return path ? { id, kind: tool, color, width: line.width, path, points } : null;
  };
  const live = lineMark(0);
  const shown = live ? [...marks, live] : marks;

  return (
    <DialogPrimitive.Root open onOpenChange={(open) => !open && !saving && onClose()}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/95" />
        <DialogPrimitive.Content
          aria-describedby={undefined}
          className="fixed inset-0 z-50 flex flex-col outline-none"
          // A click beside the picture must not lose the drawing.
          onPointerDownOutside={(e) => e.preventDefault()}
          onEscapeKeyDown={(e) => {
            if (!label) return;
            e.preventDefault();
            setLabel(null);
          }}
          // Not on the first tool: Enter must save the drawing there too.
          onOpenAutoFocus={(e) => {
            e.preventDefault();
            (e.currentTarget as HTMLElement).focus();
          }}
        >
          <DialogPrimitive.Title className="sr-only">
            {msg("shared.annotate.title")}
          </DialogPrimitive.Title>
          <div className="flex min-h-16 flex-wrap items-center justify-center gap-1 px-4 py-2">
            <div role="radiogroup" aria-label={msg("shared.annotate.tools")} className="flex gap-1">
              {TOOLS.map(({ id, key, letter, Icon }) => (
                <TooltipButton
                  key={id}
                  tooltip={
                    <span className="flex items-center gap-2">
                      {msg(key)}
                      <Kbd>{letter.toUpperCase()}</Kbd>
                    </span>
                  }
                  side="bottom"
                >
                  <button
                    type="button"
                    role="radio"
                    aria-checked={tool === id}
                    aria-label={msg(key)}
                    aria-keyshortcuts={letter}
                    onClick={() => chooseTool(id)}
                    className={cn(TOOL_CLASS, tool === id && "bg-white/20 text-white")}
                  >
                    <Icon className="size-4" aria-hidden />
                  </button>
                </TooltipButton>
              ))}
            </div>
            <div
              role="radiogroup"
              aria-label={msg("shared.annotate.color")}
              className="mx-2 flex gap-1"
            >
              {COLORS.map(({ value, key }) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={color === value}
                  aria-label={msg(key)}
                  onClick={() => {
                    setColor(value);
                    if (tool === "erase") setTool("draw");
                  }}
                  className={cn(TOOL_CLASS, color === value && "bg-white/20")}
                >
                  <span
                    className="size-4 rounded-full ring-1 ring-white/40 ring-inset"
                    style={{ background: value }}
                  />
                </button>
              ))}
            </div>
            <TooltipButton tooltip={msg("shared.annotate.undo")} side="bottom">
              <button
                type="button"
                aria-label={msg("shared.annotate.undo")}
                disabled={saving || (!label && !history.length)}
                onClick={undo}
                className={TOOL_CLASS}
              >
                <ArrowUUpLeft className="size-4" aria-hidden />
              </button>
            </TooltipButton>
            <TooltipButton tooltip={msg("shared.annotate.cancel")} side="bottom">
              <button
                type="button"
                aria-label={msg("shared.annotate.cancel")}
                disabled={saving}
                onClick={onClose}
                className={TOOL_CLASS}
              >
                <X className="size-4" aria-hidden />
              </button>
            </TooltipButton>
            <Button size="sm" onClick={() => void done()} disabled={saving || !size}>
              {msg("shared.annotate.done")}
            </Button>
            {failed && (
              <p role="alert" className="w-full text-center text-xs text-white">
                {msg("shared.annotate.failed")}
              </p>
            )}
          </div>
          <div className="flex min-h-0 flex-1 items-center justify-center px-6 pb-6">
            {/* The drawing is on the picture's own left-to-right pixels, in every language. */}
            <div dir="ltr" className="relative max-h-full max-w-full">
              <img
                ref={picture}
                src={image.url}
                alt={image.name}
                draggable={false}
                onLoad={(e) =>
                  setSize({
                    width: e.currentTarget.naturalWidth,
                    height: e.currentTarget.naturalHeight,
                  })
                }
                className="block max-h-[calc(100dvh-6rem)] max-w-full select-none"
              />
              {size && (
                <svg
                  data-annotation=""
                  viewBox={`0 0 ${size.width} ${size.height}`}
                  className={cn(
                    "absolute inset-0 size-full touch-none",
                    tool === "text" ? "cursor-text" : "cursor-crosshair",
                  )}
                  fill="none"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  onPointerDown={(e) => {
                    if (e.button !== 0 || saving || line) return;
                    // The browser must not move the focus away from a new label.
                    e.preventDefault();
                    const { at, scale } = pointOf(e);
                    if (tool === "erase") {
                      const hit = markAt(marks, at);
                      if (hit) commit(marks.filter((mark) => mark !== hit));
                    } else if (tool === "text") {
                      finishLabel();
                      setLabel({ at, size: LABEL * scale, text: "" });
                    } else {
                      e.currentTarget.setPointerCapture?.(e.pointerId);
                      setLine({ pointer: e.pointerId, width: STROKE * scale, points: [at] });
                    }
                  }}
                  onPointerMove={(e) => {
                    if (line?.pointer !== e.pointerId) return;
                    const { at } = pointOf(e);
                    setLine((prev) => prev && { ...prev, points: [...prev.points, at] });
                  }}
                  onPointerUp={(e) => {
                    if (line?.pointer !== e.pointerId) return;
                    const mark = lineMark(newId());
                    setLine(null);
                    if (mark) commit([...marks, mark]);
                  }}
                  onPointerCancel={() => setLine(null)}
                >
                  {shown.map((mark) =>
                    mark.kind === "text" ? (
                      <text
                        key={mark.id}
                        x={mark.at.x}
                        y={mark.at.y}
                        fill={mark.color}
                        stroke={labelOutline(mark.color)}
                        strokeWidth={labelOutlineWidth(mark.size)}
                        fontFamily={LABEL_FONT}
                        fontWeight={LABEL_WEIGHT}
                        fontSize={mark.size}
                        dominantBaseline="middle"
                        direction={labelDirection(mark.text)}
                        // A right-to-left text ends at its left side, so each label starts at the same x.
                        textAnchor={labelDirection(mark.text) === "rtl" ? "end" : "start"}
                        className="whitespace-pre select-none [paint-order:stroke]"
                      >
                        {mark.text}
                      </text>
                    ) : (
                      <path
                        key={mark.id}
                        d={mark.path}
                        stroke={mark.color}
                        strokeWidth={mark.width}
                      />
                    ),
                  )}
                </svg>
              )}
              {label && size && (
                <input
                  autoFocus
                  dir="auto"
                  value={label.text}
                  aria-label={msg("shared.annotate.text")}
                  onChange={(e) => setLabel({ ...label, text: e.target.value })}
                  onKeyDown={(e) => {
                    if (e.key !== "Enter" || e.nativeEvent.isComposing) return;
                    e.preventDefault();
                    finishLabel();
                  }}
                  className="absolute w-48 -translate-y-1/2 border border-white/60 bg-black/60 px-1 text-xl font-semibold outline-none"
                  style={{
                    left: `${(label.at.x / size.width) * 100}%`,
                    top: `${(label.at.y / size.height) * 100}%`,
                    color,
                  }}
                />
              )}
            </div>
          </div>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
