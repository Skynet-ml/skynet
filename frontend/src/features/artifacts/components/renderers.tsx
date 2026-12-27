"use client";

import * as React from "react";
import DOMPurify from "dompurify";

import { msg } from "@/shared/lib/messages";
import type { CodeToken } from "@/shared/ui/agent/markdown-highlight";
import { MessageMarkdown } from "@/shared/ui/agent/message-markdown";

import { ComponentView } from "../kit/ComponentView";
import { codeLanguage } from "../lib/frame-document";
import type { ArtifactKind } from "../lib/types";
import { AppFrame, ArtifactFrame } from "./ArtifactFrame";

/**
 * Colour code with the chat's code grammars, loaded on first use.
 *
 * Args:
 *   language: The grammar name.
 *   code: The text.
 *
 * Returns:
 *   The tokens for this exact text and grammar, or null while they load or when no grammar matches.
 */
function useTokens(language: string, code: string): CodeToken[] | null {
  const [result, setResult] = React.useState<{ language: string; code: string; tokens: CodeToken[] } | null>(
    null,
  );
  React.useEffect(() => {
    if (language === "text") return;
    let live = true;
    void import("@/shared/ui/agent/markdown-highlight")
      .then((m) => m.highlightTokens(language, code))
      .then((tokens) => {
        // The plain text is on screen by now, so the colours may wait for a click.
        if (live && tokens) React.startTransition(() => setResult({ language, code, tokens }));
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [language, code]);
  return result?.language === language && result.code === code ? result.tokens : null;
}

/**
 * The artifact's text as code: highlighted, left to right in every locale. A
 * long file is thousands of nodes, so it draws again only for new text.
 */
export const ArtifactCode = React.memo(function ArtifactCode({
  content,
  kind,
  title,
}: {
  content: string;
  kind: ArtifactKind;
  title: string;
}) {
  const tokens = useTokens(codeLanguage(kind, title), content);
  return (
    <pre
      dir="ltr"
      className="h-full min-h-0 overflow-auto whitespace-pre p-4 text-start font-mono text-xs leading-5 text-foreground"
    >
      {/* The key builds the coloured text apart from the page and swaps it in once.
          Without it React searches for the place of each of thousands of spans. */}
      <code key={tokens ? "tokens" : "text"}>
        {tokens
          ? tokens.map((t, i) => (
              <span key={i} style={t.style}>
                {t.text}
              </span>
            ))
          : content}
      </code>
    </pre>
  );
});

// A click on an SVG link loads a page into the frame: a srcdoc document resolves `#id`
// against the app's URL, and a page that never ends its load would stay on screen. The
// SVG frame runs no script that could stop it, so every link loses its target.
// DOMPurify drops <use> by default because it can load another file; a <use> of a
// shape in the same SVG is safe, so only that target stays. The URL parser trims C0
// control characters and spaces, so the check trims them too.
const fixLinks = (node: Element, data: { attrName: string; attrValue: string; keepAttr: boolean }) => {
  if (!/^(xlink:)?href$/.test(data.attrName)) return;
  const tag = node.nodeName.toLowerCase();
  const local = data.attrValue.replace(/^[\u0000-\u0020]+/, "").startsWith("#");
  if (tag === "a" || (tag === "use" && !local)) data.keepAttr = false;
};

/**
 * Sanitize an SVG artifact for its preview frame.
 *
 * Args:
 *   content: The artifact's SVG text.
 *
 * Returns:
 *   The SVG with no scripts, no link targets and no use of another file.
 */
function sanitizeSvg(content: string): string {
  // The hook is global to DOMPurify, so it lives only for this call.
  DOMPurify.addHook("uponSanitizeAttribute", fixLinks);
  try {
    return DOMPurify.sanitize(content, { USE_PROFILES: { svg: true, svgFilters: true }, ADD_TAGS: ["use"] });
  } finally {
    DOMPurify.removeHook("uponSanitizeAttribute", fixLinks);
  }
}

/**
 * Draw an artifact by kind. Markdown renders in the app with no raw HTML,
 * SVG is sanitized and drawn in a frame with no scripts, HTML, diagrams
 * and React run in the sandboxed frame, and a component view draws its
 * checked JSON tree with the app's own kit (SKY-1054).
 */
export function ArtifactPreview({
  content,
  kind,
  title,
  onError,
  artifactId = null,
}: {
  content: string;
  kind: ArtifactKind;
  title: string;
  onError: (message: string) => void;
  /** The saved artifact the frame shows, so its bridge can call the artifact's routes. */
  artifactId?: string | null;
}) {
  const svg = React.useMemo(() => (kind === "svg" ? sanitizeSvg(content) : ""), [kind, content]);
  switch (kind) {
    case "markdown":
      return (
        // The padding sits on an inner box: on the scroll box itself, a code block's
        // sticky header stops below the top padding and code scrolls above it.
        <div className="h-full min-h-0 overflow-auto">
          <div className="p-4">
            <MessageMarkdown content={content} />
          </div>
        </div>
      );
    case "code":
      return <ArtifactCode content={content} kind={kind} title={title} />;
    case "svg":
      return <ArtifactFrame kind="svg" content={svg} title={title} onError={onError} />;
    case "html":
    case "diagram":
    case "react":
      return <ArtifactFrame kind={kind} content={content} title={title} onError={onError} artifactId={artifactId} />;
    case "app":
      // A new version gets a new frame, so its state starts fresh.
      return <AppFrame key={content} artifactId={artifactId} content={content} title={title} onError={onError} />;
    case "component_view":
      return <ComponentView content={content} title={title} onError={onError} artifactId={artifactId} />;
    default:
      return (
        <p className="p-4 text-sm text-muted-foreground">{msg("artifacts.no_preview")}</p>
      );
  }
}
