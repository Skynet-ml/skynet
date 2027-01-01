"use client";

import * as React from "react";

import { openEngineSession, type EngineSession } from "@/features/local-engine";
import type { BrowserPageEvent, BrowserPageInput } from "@/features/local-engine/types";
import { useTabActive } from "@/shared/hooks/use-tab-active";

import { addDownload } from "../lib/page-downloads";
import { createPageInput, pictureSize } from "../lib/page-input";
import { createPagePainter } from "../lib/page-painter";

type Event<T extends BrowserPageEvent["type"]> = Extract<BrowserPageEvent, { type: T }>;

const SIZE_MS = 150;
/** A new picture size restarts the pictures, so it waits until the box rests. */
const PICTURE_MS = 300;
/** A page that gives no picture for so long is not slow: the user must know. */
const NO_PICTURE_MS = 10_000;

export interface BrowserView {
  drawn: boolean;
  /** No picture came for a long time. */
  blank: boolean;
  ended: Event<"ended"> | null;
  /** Null while the engine does not hold the page for this view. */
  control: Event<"control"> | null;
  /** The size of the page, in its own pixels. */
  viewport: { width: number; height: number } | null;
  menu: Event<"selectMenu"> | null;
  chooser: Event<"fileChooser"> | null;
  /** The page copied this text, and this window could not put it on the clipboard. */
  copied: string | null;
  /** Where the agent points. */
  pointer: Event<"pointer"> | null;
}

const EMPTY: BrowserView = {
  drawn: false,
  blank: false,
  ended: null,
  control: null,
  viewport: null,
  menu: null,
  chooser: null,
  copied: null,
  pointer: null,
};

/** The view lost the page, so nothing of it can be answered. */
const LOST = { blank: false, control: null, menu: null, chooser: null, pointer: null } as const;

interface Size {
  width: number;
  height: number;
}

const sizeOf = (element: Element): Size => {
  const { width, height } = element.getBoundingClientRect();
  return { width: Math.max(1, Math.round(width)), height: Math.max(1, Math.round(height)) };
};
const sharp = ({ width, height }: Size): Size => ({
  width: Math.round(width * window.devicePixelRatio),
  height: Math.round(height * window.devicePixelRatio),
});

/** The way to the page: what the last event said (the state of React comes later), and the user's input. */
function createLink() {
  let shown: { session: EngineSession; canvas: HTMLCanvasElement; keys: () => HTMLTextAreaElement | null } | null = null;
  let known: Pick<BrowserView, "control" | "viewport" | "drawn"> = EMPTY;
  let settled: Promise<unknown> = Promise.resolve();
  const send = (input: BrowserPageInput) => {
    // A page that is gone or takes no input now reports that itself.
    if (shown) settled = shown.session.reply(input).catch(() => {});
  };
  const input = createPageInput({
    place: () => {
      const { control, viewport, drawn } = known;
      if (!shown || !viewport || !drawn || !control?.canOperate || control.controller !== "you") return null;
      return { box: shown.canvas.getBoundingClientRect(), picture: shown.canvas, page: viewport };
    },
    send,
    // The requests go one at a time. A move waits for the last one, so moves join and no queue grows.
    later: (run) => void settled.then(() => requestAnimationFrame(run)),
    keyboard: (open) => (open ? shown?.keys()?.focus({ preventScroll: true }) : shown?.keys()?.blur()),
  });
  return {
    send,
    input,
    now: () => known,
    know: (next: Partial<typeof known>) => {
      known = { ...known, ...next };
    },
    attach: (next: typeof shown) => {
      shown = next;
    },
  };
}

/**
 * Show one page of the engine's browser on a canvas, and send the user's input to it.
 *
 * `pageId` is null while there is no page to show. With `follows`, the page has the size of the box.
 * `onPopup` hears of a page that this page opened.
 */
export function useBrowserView(
  chatId: string,
  pageId: string | null,
  follows: boolean,
  onPopup: (id: string) => void,
) {
  const watched = useTabActive();
  const box = React.useRef<HTMLDivElement>(null);
  const canvas = React.useRef<HTMLCanvasElement>(null);
  const keys = React.useRef<HTMLTextAreaElement>(null);
  const [view, setView] = React.useState<BrowserView>(EMPTY);
  const [attempt, retry] = React.useReducer((count: number) => count + 1, 0);
  const popup = React.useRef(onPopup);
  React.useLayoutEffect(() => {
    popup.current = onPopup;
  });
  const [link] = React.useState(createLink);

  React.useEffect(() => {
    link.know(EMPTY);
    setView(EMPTY);
    const element = box.current;
    const target = canvas.current;
    if (!watched || pageId === null || !element || !target) return;
    const change = (next: Partial<BrowserView>) => setView((old) => ({ ...old, ...next }));
    const { send, input } = link;
    let over = false;
    let copies = 0;
    let picture = sharp(sizeOf(element));
    let blank: ReturnType<typeof setTimeout> | undefined;
    const letGo = () => {
      input.clear();
      keys.current?.blur();
    };
    const lose = (ended: BrowserView["ended"]) => {
      if (over) return;
      over = ended !== null;
      clearTimeout(blank);
      link.know({ control: null });
      letGo();
      change({ ...LOST, ended });
    };
    const painter = createPagePainter({
      canvas: () => canvas.current,
      onDone: (id) => send({ type: "seen", id }),
      onDrawn: () => {
        clearTimeout(blank);
        if (link.now().drawn) return;
        link.know({ drawn: true });
        change({ drawn: true, blank: false });
      },
    });

    const hear = (event: BrowserPageEvent): void => {
      switch (event.type) {
        case "frame":
          return painter.paint(event);
        case "viewport": {
          const viewport = { width: event.width, height: event.height };
          link.know({ viewport });
          return change({ viewport });
        }
        case "control": {
          const first = link.now().control === null;
          link.know({ control: event });
          const mine = event.controller === "you";
          if (!mine) letGo();
          if (first && !link.now().drawn) blank = setTimeout(() => change({ blank: true }), NO_PICTURE_MS);
          return change({ control: event, ...(mine ? { pointer: null } : { menu: null }) });
        }
        case "clipboard": {
          // The clipboard is missing on a page without https, and it can refuse.
          const copy = ++copies;
          const written = navigator.clipboard?.writeText(event.text) ?? Promise.reject(new Error("No clipboard."));
          return void written.then(
            () => copy === copies && change({ copied: null }),
            () => copy === copies && change({ copied: event.text }),
          );
        }
        case "download":
          return addDownload(chatId, { ...event, pageId });
        case "fileChooser":
          return change({ chooser: event });
        case "fileChooserClosed":
          return setView((old) => (old.chooser?.id === event.id ? { ...old, chooser: null } : old));
        case "selectMenu":
          return change({ menu: event });
        case "selectMenuClosed":
          return setView((old) => (old.menu?.id === event.id ? { ...old, menu: null } : old));
        case "popup":
          return popup.current(event.tabId);
        case "pointer":
          return change({ pointer: event });
        case "probe":
          return input.probed(event, performance.now());
        case "connecting":
          return lose(null);
        case "ended":
          return lose(event);
      }
    };
    const own = openEngineSession<BrowserPageEvent>("browser", "openView", [{ chatId, pageId, ...picture }], (event) =>
      event.type === "value" ? hear(event.value) : lose({ type: "ended", reason: "disconnected" }),
    );
    link.attach({ session: own, canvas: target, keys: () => keys.current });

    let pictureTimer: ReturnType<typeof setTimeout> | undefined;
    const observer = new ResizeObserver(() => {
      clearTimeout(pictureTimer);
      pictureTimer = setTimeout(() => {
        const wanted = sharp(sizeOf(element));
        const better = pictureSize(picture, wanted.width, wanted.height);
        // A hidden box has no size.
        if (wanted.width < 2 || (better.width === picture.width && better.height === picture.height)) return;
        picture = better;
        send({ type: "frameSize", ...picture });
      }, PICTURE_MS);
    });
    observer.observe(element);
    const onVisibility = () => {
      if (document.visibilityState === "visible") return send({ type: "resume" });
      input.release();
      input.clear();
      send({ type: "pause" });
    };
    document.addEventListener("visibilitychange", onVisibility);
    // React adds passive wheel listeners, and those cannot stop the pane from scrolling.
    const onWheel = (event: WheelEvent) => {
      if (input.wheel(event)) event.preventDefault();
    };
    target.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      over = true;
      // The text of this page must not show over the next one.
      copies += 1;
      link.attach(null);
      own.detach();
      painter.close();
      input.clear();
      observer.disconnect();
      clearTimeout(pictureTimer);
      clearTimeout(blank);
      document.removeEventListener("visibilitychange", onVisibility);
      target.removeEventListener("wheel", onWheel);
    };
  }, [watched, chatId, pageId, attempt, link]);

  // The page takes the size of the box while the user controls it.
  const mine = view.control?.controller === "you";
  React.useEffect(() => {
    const element = box.current;
    if (!follows || !mine || !element) return;
    let size: Size | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tell = () => {
      timer = undefined;
      const next = sizeOf(element);
      if (next.width < 2 || (next.width === size?.width && next.height === size.height)) return;
      size = next;
      link.send({ type: "resize", ...next });
    };
    tell();
    const observer = new ResizeObserver(() => {
      timer ??= setTimeout(tell, SIZE_MS);
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
      clearTimeout(timer);
    };
  }, [follows, mine, link]);

  /** Steer the page. A page that nobody controls comes under the user's control first. */
  const steer = (input: BrowserPageInput) => {
    if (view.control?.controller === "unclaimed") link.send({ type: "takeControl" });
    link.send(input);
  };
  const change = (next: (old: BrowserView) => Partial<BrowserView>) => setView((old) => ({ ...old, ...next(old) }));
  return { view, mine, box, canvas, keys, send: link.send, input: link.input, steer, change, retry };
}
