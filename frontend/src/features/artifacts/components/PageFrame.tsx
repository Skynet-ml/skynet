"use client";

import { useRouter } from "next/navigation";
import * as React from "react";

import { useKeyRules } from "@/shared/lib/key-rules";
import { msg } from "@/shared/lib/messages";
import { MediaViewer, type MediaAttachment } from "@/shared/ui/agent/media-attachments";
import {
  chatLink,
  isPageShortcut,
  readPageAsk,
  shortcutsMessage,
  withSelectionReport,
} from "../lib/page-bridge";
import { readPageMessage } from "../lib/visual-page";
import { ArtifactFrame } from "./ArtifactFrame";
import { PageSelection, type PageSelectionActions } from "./PageSelection";

interface Selected {
  text: string;
  at: { x: number; top: number; bottom: number };
}

/** The sandboxed frame of a page that an agent drew, with what the page can ask of the app. */
export function PageFrame({
  content,
  title,
  onError,
  onHeight,
  onCite,
  onAskSide,
}: PageSelectionActions & {
  content: string;
  title: string;
  onError: (message: string) => void;
  onHeight?: (height: number) => void;
}) {
  const router = useRouter();
  const box = React.useRef<HTMLDivElement>(null);
  const menu = React.useRef<HTMLDivElement>(null);
  const rules = useKeyRules();
  const [selected, setSelected] = React.useState<Selected | null>(null);
  const [images, setImages] = React.useState<{ media: MediaAttachment[]; index: number | null }>({
    media: [],
    index: null,
  });
  const cites = Boolean(onCite || onAskSide);
  const shown = React.useMemo(
    () => (cites ? withSelectionReport(content) : content),
    [cites, content],
  );
  const closeMenu = React.useCallback(() => setSelected(null), []);
  React.useEffect(closeMenu, [closeMenu, shown]);

  React.useEffect(() => {
    const element = box.current!;
    const tell = () => {
      for (const frame of element.querySelectorAll("iframe"))
        frame.contentWindow?.postMessage(shortcutsMessage(rules), "*");
    };
    tell();
    // A frame's load does not bubble, and a new document gets a new frame.
    element.addEventListener("load", tell, true);
    return () => element.removeEventListener("load", tell, true);
  }, [rules]);

  /** The frame while the user is in it. A page can ask at any time, so nothing else counts. */
  const activeFrame = () => {
    const active = document.activeElement;
    return active instanceof HTMLIFrameElement && box.current?.contains(active) ? active : null;
  };
  const userActs = () => navigator.userActivation?.isActive === true;

  const onMessage = (data: unknown) => {
    const message = readPageMessage(data);
    if (message?.kind === "size") return onHeight?.(message.height);
    const frame = activeFrame();
    if (message?.kind === "link") {
      if (!frame || !userActs()) return;
      const chat = chatLink(message.url);
      if (chat) router.push(chat);
      else window.open(message.url, "_blank", "noopener,noreferrer");
      return;
    }
    const ask = readPageAsk(data);
    if (ask?.kind === "no-selection") {
      // The page also reports this when the focus moves to the buttons.
      const used =
        menu.current?.contains(document.activeElement) || menu.current?.matches(":hover");
      if (ask.scrolled || !used) closeMenu();
      return;
    }
    if (!ask || !frame) return;
    if (ask.kind === "selection") {
      if (!cites) return;
      const place = frame.getBoundingClientRect();
      const inside = (y: number) => Math.min(Math.max(place.top + y, place.top), place.bottom);
      const x = place.left + (ask.left + ask.right) / 2;
      setSelected({
        text: ask.text,
        at: {
          x: Math.min(Math.max(x, place.left), place.right),
          top: inside(ask.top),
          bottom: inside(ask.bottom),
        },
      });
    } else if (!userActs()) return;
    else if (ask.kind === "images") {
      closeMenu();
      setImages({
        media: ask.images.map(({ src, name }, at) => ({
          id: `page-image-${at}`,
          name: name || msg("shared.agent.media_preview_image"),
          kind: "image",
          url: src,
        })),
        index: ask.index,
      });
    } else if (isPageShortcut(ask.press, rules))
      frame.dispatchEvent(
        new KeyboardEvent("keydown", { ...ask.press, bubbles: true, cancelable: true }),
      );
  };

  return (
    <div ref={box} className="h-full min-h-0">
      <ArtifactFrame
        kind="html"
        remote
        content={shown}
        title={title}
        onError={onError}
        onFrameMessage={onMessage}
      />
      {selected && (
        <PageSelection
          ref={menu}
          {...selected}
          onCite={onCite}
          onAskSide={onAskSide}
          onClose={closeMenu}
        />
      )}
      <MediaViewer
        media={images.media}
        index={images.index}
        onIndex={(index) => setImages((last) => ({ ...last, index }))}
        onClose={() => setImages((last) => ({ ...last, index: null }))}
      />
    </div>
  );
}
