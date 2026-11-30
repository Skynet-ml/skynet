"use client";

import * as React from "react";
import DOMPurify from "dompurify";

import { msg } from "@/shared/lib/messages";
import type { CodeToken } from "@/shared/ui/agent/markdown-highlight";
import { MessageMarkdown } from "@/shared/ui/agent/message-markdown";

import { codeLanguage } from "../lib/frame-document";
import type { ArtifactKind } from "../lib/types";
import { ArtifactFrame } from "./ArtifactFrame";

/**
 * Colour code with the chat's code grammars, loaded on first use.
 *
 * Args:
 *   language: The grammar name.
 *   code: The text.
 *
 * Returns:
 *   The tokens for this exact text, or null while they load or when no grammar matches.
 */
function useTokens(language: string, code: string): CodeToken[] | null {
  const [result, setResult] = React.useState<{ code: string; tokens: CodeToken[] } | null>(null);
  React.useEffect(() => {
    if (language === "text") return;
    let live = true;
    void import("@/shared/ui/agent/markdown-highlight")
      .then((m) => m.highlightTokens(language, code))
      .then((tokens) => {
        if (live && tokens) setResult({ code, tokens });
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [language, code]);
  return result?.code === code ? result.tokens : null;
}

/** The artifact's text as code: highlighted, left to right in every locale. */
export function ArtifactCode({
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
      <code>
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
}

/**
 * Draw an artifact by kind. Markdown renders in the app with no raw HTML,
 * SVG is sanitized and drawn in a frame with no scripts, and HTML, diagrams
 * and React run in the sandboxed frame.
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
  const svg = React.useMemo(
    () =>
      kind === "svg"
        ? DOMPurify.sanitize(content, { USE_PROFILES: { svg: true, svgFilters: true } })
        : "",
    [kind, content],
  );
  switch (kind) {
    case "markdown":
      return (
        <div className="h-full min-h-0 overflow-auto p-4">
          <MessageMarkdown content={content} />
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
    default:
      return (
        <p className="p-4 text-sm text-muted-foreground">{msg("artifacts.no_preview")}</p>
      );
  }
}
