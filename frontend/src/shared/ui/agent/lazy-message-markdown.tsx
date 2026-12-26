"use client";

import * as React from "react";

import type { MessageMarkdown as Renderer } from "./message-markdown";

// react-markdown + remark-gfm (the micromark/mdast/hast tree, ~40-60 KB gzip)
// only matter once the agent chat actually renders a message, but the panel is
// mounted on every authenticated route. Lazy-load it so the parser stays out of
// the global first-load chunk.
let loaded: typeof Renderer | null = null;

const load = () =>
  import("./message-markdown").then((m) => {
    loaded = m.MessageMarkdown;
    return { default: m.MessageMarkdown };
  });

const LazyRenderer = React.lazy(load);

/**
 * Load the Markdown code before the messages arrive, so a saved chat opens at its final height.
 * A failed load changes nothing: the messages then show their raw text and load the code again.
 */
export function preloadMessageMarkdown() {
  void load().catch(() => {});
}

/**
 * MessageMarkdown in its own chunk. Until the chunk is here it suspends, so put it in a
 * Suspense that shows the raw text (next/dynamic would show nothing). When the code is already
 * loaded it renders at once: a React.lazy always shows its fallback for a moment first.
 */
export function MessageMarkdown(props: React.ComponentProps<typeof Renderer>) {
  // Kept from the first render, so a chunk that lands later does not mount the message again.
  const [Body] = React.useState<React.ComponentType<typeof props>>(() => loaded ?? LazyRenderer);
  return <Body {...props} />;
}

/** The text as typed, while the Markdown code loads. */
export function RawText({ text }: { text: string }) {
  return (
    <span dir="auto" className="block whitespace-pre-wrap">
      {text}
    </span>
  );
}
