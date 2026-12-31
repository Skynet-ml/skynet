"use client";

import * as React from "react";
import { IconSwap } from "@/shared/ui/icon-swap";
import { ArrowsOut, BookOpenText, Code, Eye, Play, TextAlignLeft } from "@/shared/ui/icons";
import {
  defaultUrlTransform,
  type Components,
  type ExtraProps,
  type Options,
  type UrlTransform,
} from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Data, Processor } from "unified";

import {
  codePalette,
  safeFontFamily,
  useCodeAppearance,
  type CodePalette,
} from "@/shared/lib/code-appearance";
import { setCodeWrap, useCodeWrap } from "@/shared/lib/code-wrap";
import { linkedChat } from "@/shared/lib/chat-links";
import { readDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { isDriveHref, parseFileHref } from "@/shared/lib/file-links";
import { openInApp } from "@/shared/lib/in-app-links";
import { msg } from "@/shared/lib/messages";
import { pullBase } from "@/shared/lib/pull-links";
import { cn } from "@/shared/lib/utils";
import { CopyButton, CopyGlyph } from "@/shared/ui/copy-button";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogTitle } from "@/shared/ui/primitives/dialog";
import { LoadingState } from "@/shared/ui/loading-state";
import { ChartSkeleton } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { ChatLink } from "./chat-link";
import { FileLinkMenu } from "./file-actions";
import type { CodeToken } from "./markdown-highlight";
import {
  DISPLAY_MATH_LANG,
  INLINE_MATH_MARK,
  codeBlockFileNames,
  codeBlockLabel,
  guessLanguage,
  HEX_COLOR,
  isHexColor,
  isInlineImageSrc,
  isMathFence,
  isPlainLanguage,
  isSvgFence,
  openFenceStart,
  parseFilePath,
  prepareMath,
  remoteImageHost,
  repairStreamingMarkdown,
  svgDataUrl,
} from "./markdown-source";
import { markdownBlocks, type MarkdownBlock, type PlacedImage } from "./markdown-blocks";
import { fileIcon, fileIconId } from "@/shared/ui/file-icons";
import {
  FileLinkCode,
  FileLinkContext,
  HexSwatch,
  ImageGalleryContext,
  ImageViewer,
  localImagePath,
  MarkdownImage,
  type ImageGallery,
} from "./markdown-media";
import { MARKDOWN_CSS } from "./message-markdown-styles";
import { ModelTagToken } from "./model-tag-token";
import { PullCard } from "./pull-card";
import {
  TAG_LAST,
  TAG_START,
  hasTagMark,
  markTags,
  modelTagCards,
  withoutTagMarks,
  type ModelToken,
} from "./model-tags";
import { cleanCopy } from "./selection-markdown";
import { useSkillHover } from "./skill-hover-card";
import type { ModelTag } from "./types";
import { UiActionsContext, UiBlock, type UiBlockHost } from "./ui-block-view";
import { findSkillMentions } from "./skill-mentions";
import { SkillsContext } from "./skill-names";
import {
  splitToolNames,
  ToolNamesContext,
  ToolNameToken,
  type ToolNameLookup,
} from "./tool-names";
import { cachedHighlight, cacheHighlight, peekHighlight } from "./highlight-cache";
import { isVisualizationFragment, VISUALIZE_LANG } from "./visualization-frame";

const MarkdownMath = React.lazy(() => import("./markdown-math"));
const MarkdownMermaid = React.lazy(() => import("./markdown-mermaid"));
const MarkdownVisualization = React.lazy(() => import("./markdown-visualization"));

interface MarkdownContextValue {
  /** The exact text the parser read, so a table can copy its own source. */
  source: string;
  userTone: boolean;
  /** While a reply streams into an unclosed fence: where that fence's code block ends at the least. */
  openFenceEnd: number | null;
  /** A ```ui fence draws as components: an agent answer inside a chat that provides UiActionsContext. */
  uiBlocks: boolean;
  /** A ```visualize fence runs in a frame: only in an agent's reply bubble. */
  visualizations: boolean;
  /** What a ui block borrows from this message: markdown and math drawing, and its link rule. */
  uiHost: UiBlockHost;
}

const MarkdownContext = React.createContext<MarkdownContextValue>({
  source: "",
  userTone: false,
  openFenceEnd: null,
  uiBlocks: false,
  visualizations: false,
  uiHost: {},
});

function extractCodeText(node: React.ReactNode): string {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractCodeText).join("");
  if (React.isValidElement(node)) {
    const props = node.props as { children?: React.ReactNode };
    return extractCodeText(props.children);
  }
  return "";
}

const HIGHLIGHT_THROTTLE_MS = 120;

/**
 * Whether the element is in or near the viewport, as ChatGPT checks before it
 * highlights a code block. It stays true once the element came near.
 */
function useNearViewport(ref: React.RefObject<HTMLElement | null>) {
  const [near, setNear] = React.useState(false);
  React.useEffect(() => {
    const el = ref.current;
    if (!el || near) return;
    // With no observer (old browsers, test DOMs), highlight at once as before.
    if (typeof IntersectionObserver === "undefined") return setNear(true);
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) setNear(true);
      },
      { rootMargin: "600px 0px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref, near]);
  return near;
}

/** Highlighted tokens for the newest code they still match, at most once per throttle window. */
function useHighlight(language: string, code: string, near: boolean, open: boolean) {
  const [result, setResult] = React.useState<{ code: string; tokens: CodeToken[] } | null>(null);
  const lastRun = React.useRef(0);
  const seq = React.useRef(0);
  const applied = React.useRef(0);
  const mounted = React.useRef(true);
  React.useEffect(
    () => () => {
      mounted.current = false;
    },
    [],
  );
  const cached = language && near ? peekHighlight(language, code) : null;
  React.useEffect(() => {
    if (!language || !near) return;
    const hit = cachedHighlight(language, code);
    // The render reads the cache, but the cache can drop this entry later, so
    // the state keeps its own copy.
    if (hit) {
      setResult({ code, tokens: hit });
      return;
    }
    const wait = Math.max(0, lastRun.current + HIGHLIGHT_THROTTLE_MS - Date.now());
    const id = window.setTimeout(() => {
      lastRun.current = Date.now();
      const run = ++seq.current;
      void import("./markdown-highlight")
        .then((m) => m.highlightTokens(language, code, m.CHAT_HIGHLIGHT_SPECS))
        .then((tokens) => {
          // A slow parse must not overwrite a newer one that finished first.
          if (!tokens) return;
          // A streaming fence changes on every chunk, so only its final text is kept.
          if (!open) cacheHighlight(language, code, tokens);
          if (!mounted.current || run < applied.current) return;
          applied.current = run;
          setResult({ code, tokens });
        })
        .catch(() => {});
    }, wait);
    return () => window.clearTimeout(id);
  }, [language, code, near, open]);
  if (cached) return { code, tokens: cached };
  return result && code.startsWith(result.code) ? result : null;
}

const themeVars = (c: CodePalette) =>
  `--md-code-bg:${c.bg};--code-text:${c.text};--code-keyword:${c.keyword};--code-accent:${c.keyword};` +
  `--code-string:${c.string};--code-comment:${c.comment};--code-number:${c.number};--code-function:${c.fn};` +
  `--code-type:${c.type};--code-attr:${c.type};--code-punct:${c.punct};--code-operator:${c.punct};`;

/** The user's Settings > Code colours for chat code blocks; none for the Skynet themes. */
function CodeThemeStyle() {
  const { light, dark } = useCodeAppearance();
  const rules: string[] = [];
  if (light !== "skynet")
    rules.push(`html:not(.dark) .md-code{${themeVars(codePalette("light", light))}}`);
  if (dark !== "skynet") rules.push(`html.dark .md-code{${themeVars(codePalette("dark", dark))}}`);
  return rules.length ? <style>{rules.join("\n")}</style> : null;
}

const WRAP_CLASS = { on: "whitespace-pre-wrap wrap-anywhere", off: "whitespace-pre" };

// As in the Claude desktop app, only a one-line shell fence gets a Run button: a script or a
// multi-line paste would need the user to read each line first.
const SHELL_LANGS = new Set(["bash", "sh", "zsh", "shell"]);

/** The one-line command a Run button types, or null for a fence that gets no button. */
function runnableLine(language: string, code: string): string | null {
  if (!SHELL_LANGS.has(language.toLowerCase())) return null;
  const line = code.trim().replace(/^\$\s+/, "");
  return line && !line.includes("\n") ? line : null;
}

/** The file name whose icon the code block's header shows; an unknown language shows the plain file icon. */
function codeIconName(language: string): string {
  if (!language) return "code";
  return codeBlockFileNames(language).find((name) => fileIconId(name) !== "file") ?? "code";
}

/** The language's file icon as a one-colour shape, in the header label's grey. */
function CodeLanguageIcon({ name }: { name: string }) {
  const mask = `url(${JSON.stringify(fileIcon(name).src)}) center / contain no-repeat`;
  return (
    <span
      aria-hidden="true"
      data-testid="code-language-icon"
      className="size-4 shrink-0 bg-current text-foreground/70"
      style={{ mask, WebkitMask: mask }}
    />
  );
}

function CodeBlock({
  language,
  guessed,
  code,
  open,
  preview,
}: {
  language: string;
  /** A language guessed for an untagged fence: it colors the code, but as in ChatGPT the header says "Code". */
  guessed?: string;
  code: string;
  open: boolean;
  /** A rendered view of the code (an image or a formula); the header toggles it with the source. */
  preview?: React.ReactNode;
}) {
  const wrap = useCodeWrap();
  const root = React.useRef<HTMLDivElement>(null);
  const near = useNearViewport(root);
  const highlighted = useHighlight(language || guessed || "", code, near, open);
  const tokens = highlighted?.tokens;
  // One element for all the colored text, so that new text does not draw it again.
  const colored = React.useMemo(
    () => (
      <>
        {tokens?.map((t, i) =>
          t.style ? (
            <span key={i} style={t.style}>
              {t.text}
            </span>
          ) : (
            t.text
          ),
        )}
      </>
    ),
    [tokens],
  );
  const [showSource, setShowSource] = React.useState(false);
  const previewing = preview != null && !showSource;
  // As in ChatGPT, plain text such as ASCII art never wraps, so its columns stay aligned.
  const plain = isPlainLanguage(language);
  const wrapLabel = msg(wrap ? "shared.agent.wrap_off" : "shared.agent.wrap_on");
  const viewLabel = msg(showSource ? "shared.agent.show_preview" : "shared.agent.show_source");
  const runCommand = React.useContext(UiActionsContext)?.runCommand;
  const runLine = runCommand && !open ? runnableLine(language, code) : null;
  return (
    <div ref={root} className="md-code app-own-colors" data-language={language || undefined}>
      <CodeThemeStyle />
      <div className="sticky top-0 z-10 flex min-h-12 items-center gap-2 bg-[var(--md-code-bg,var(--surface-2))] ps-4 pe-1.5 text-sm font-medium">
        <CodeLanguageIcon name={codeIconName(language || guessed || "")} />
        <span className="min-w-0 flex-1 truncate text-foreground/70">
          {language
            ? codeBlockLabel(language) || msg("shared.agent.plain_text")
            : msg("shared.agent.code_label")}
        </span>
        <div className="flex shrink-0 items-center gap-0.5">
          {open && (
            <span className="flex size-6 items-center justify-center text-foreground/60">
              <Spinner now size="xs" />
            </span>
          )}
          {preview != null && (
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={viewLabel}
              onClick={() => setShowSource(!showSource)}
            >
              <IconSwap id={showSource ? "eye" : "code"}>
                {showSource ? (
                  <Eye className="size-3.5" aria-hidden="true" />
                ) : (
                  <Code className="size-3.5" aria-hidden="true" />
                )}
              </IconSwap>
            </Button>
          )}
          {!previewing && !plain && (
            <Button
              variant="ghost"
              size="icon-xs"
              aria-pressed={wrap}
              aria-label={wrapLabel}
              onClick={() => setCodeWrap(!wrap)}
            >
              <TextAlignLeft className="size-3.5" aria-hidden="true" />
            </Button>
          )}
          {runLine && (
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={msg("shared.agent.run_in_terminal")}
              title={msg("shared.agent.run_in_terminal")}
              onClick={() => runCommand?.(runLine)}
            >
              <Play className="size-3.5" aria-hidden="true" />
            </Button>
          )}
          {/* As in Codex, a fence that is still streaming has no copy yet. */}
          {!open && (
            <CopyButton
              text={code}
              ariaLabel={msg("shared.agent.copy_code")}
              copiedAriaLabel={msg("shared.agent.copied")}
              copiedMs={2000}
            />
          )}
        </div>
      </div>
      {previewing ? (
        <div className="overflow-auto px-4 pb-3 md:px-5">{preview}</div>
      ) : (
        <pre
          dir="ltr"
          className={cn(
            "overflow-auto px-4 pb-3 text-left md:px-5",
            wrap && !plain ? WRAP_CLASS.on : WRAP_CLASS.off,
          )}
        >
          <code>
            {highlighted ? (
              <>
                {colored}
                {code.slice(highlighted.code.length)}
              </>
            ) : (
              code
            )}
          </code>
        </pre>
      )}
    </div>
  );
}

/** A formula's TeX between its delimiters, for a user who turned math off. */
function MathSource({ tex, display }: { tex: string; display: boolean }) {
  return (
    <code dir="ltr" className={cn("whitespace-pre-wrap", display && "my-2 block text-left")}>
      {display ? `$$${tex}$$` : `\\(${tex}\\)`}
    </code>
  );
}

function MathFallback({ tex }: { tex: string }) {
  return <code dir="ltr">{tex}</code>;
}

function MathFormula({
  tex,
  display,
  onError,
}: {
  tex: string;
  display: boolean;
  onError?: () => void;
}) {
  if (!useDevicePrefs().renderMath) return <MathSource tex={tex} display={display} />;
  return (
    <React.Suspense fallback={<MathFallback tex={tex} />}>
      <MarkdownMath tex={tex} display={display} onError={onError} />
    </React.Suspense>
  );
}

type Edges = { left: boolean; right: boolean };

/** The table as clean HTML for the clipboard, as Codex copies it. */
function tableHtml(table: HTMLTableElement): string {
  const copy = table.cloneNode(true) as HTMLTableElement;
  cleanCopy([copy, ...copy.querySelectorAll("*")]);
  return copy.outerHTML;
}

/** Copy the table's Markdown as plain text and its HTML as rich text; plain text only if rich copy fails. */
async function copyTable(markdown: string, html: string): Promise<boolean> {
  try {
    await navigator.clipboard.write([
      new ClipboardItem({
        "text/plain": new Blob([markdown], { type: "text/plain" }),
        "text/html": new Blob([html], { type: "text/html" }),
      }),
    ]);
    return true;
  } catch {
    try {
      await navigator.clipboard.writeText(markdown);
      return true;
    } catch {
      return false;
    }
  }
}

function TableCopyButton({
  markdown,
  tableRef,
}: {
  markdown: string;
  tableRef: React.RefObject<HTMLTableElement | null>;
}) {
  const [copiedAt, setCopiedAt] = React.useState(0);
  React.useEffect(() => {
    if (!copiedAt) return;
    const id = window.setTimeout(() => setCopiedAt(0), 1500);
    return () => window.clearTimeout(id);
  }, [copiedAt]);
  return (
    <Button
      variant="ghost"
      size="icon-xs"
      aria-label={msg("shared.agent.copy_table")}
      onClick={async () => {
        const table = tableRef.current;
        if (await copyTable(markdown, table ? tableHtml(table) : "")) setCopiedAt(Date.now());
      }}
    >
      <CopyGlyph copied={copiedAt > 0} className="size-3.5" />
    </Button>
  );
}

function TableBlock({
  start,
  end,
  children,
}: {
  start?: number;
  end?: number;
  children: React.ReactNode;
}) {
  const { source } = React.useContext(MarkdownContext);
  const ref = React.useRef<HTMLDivElement>(null);
  const tableRef = React.useRef<HTMLTableElement>(null);
  const [edges, setEdges] = React.useState<Edges | null>(null);
  const [expanded, setExpanded] = React.useState(false);
  React.useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const max = el.scrollWidth - el.clientWidth;
      if (max <= 1) return setEdges(null);
      // In RTL scrollLeft runs from -max to 0.
      const fromLeft =
        getComputedStyle(el).direction === "rtl" ? max + el.scrollLeft : el.scrollLeft;
      setEdges({ left: fromLeft > 1, right: fromLeft < max - 1 });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    el.addEventListener("scroll", measure, { passive: true });
    return () => {
      observer.disconnect();
      el.removeEventListener("scroll", measure);
    };
  }, []);
  const markdown = start !== undefined && end !== undefined ? withoutTagMarks(source.slice(start, end)) : "";
  return (
    <div className="group/table relative any-pointer-coarse:flex any-pointer-coarse:flex-col">
      <div
        ref={ref}
        className="md-table-scroll"
        data-fade-left={edges?.left ? "" : undefined}
        data-fade-right={edges?.right ? "" : undefined}
        role={edges ? "region" : undefined}
        tabIndex={edges ? 0 : undefined}
        aria-label={edges ? msg("shared.agent.scrollable_table") : undefined}
      >
        <table ref={tableRef} dir="auto">
          {children}
        </table>
      </div>
      {/* Touch shows the buttons all the time at 44px, so there they get a row of their own above the table. */}
      <div className="absolute -top-7 end-0 any-pointer-coarse:static any-pointer-coarse:order-first any-pointer-coarse:self-end flex items-center gap-0.5 opacity-0 transition-opacity group-hover/table:opacity-100 focus-within:opacity-100 any-pointer-coarse:opacity-100">
        {markdown && <TableCopyButton markdown={markdown} tableRef={tableRef} />}
        {/* As in Codex, only a table too wide for the message gets a bigger view. */}
        {edges && (
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label={msg("shared.agent.expand_table")}
            aria-haspopup="dialog"
            aria-expanded={expanded}
            onClick={() => setExpanded(true)}
          >
            <ArrowsOut className="size-3.5" aria-hidden="true" />
          </Button>
        )}
      </div>
      <Dialog open={expanded} onOpenChange={setExpanded}>
        <DialogContent
          aria-describedby={undefined}
          className="flex w-fit max-w-[calc(100%-2rem)] flex-col px-4 pt-12 pb-6 sm:max-w-[80vw] sm:px-8"
        >
          <DialogTitle className="sr-only">{msg("shared.agent.table_preview")}</DialogTitle>
          <div
            className="md-root min-h-0 overflow-auto"
            role="region"
            tabIndex={0}
            aria-label={msg("shared.agent.scrollable_table")}
          >
            <table dir="auto">{children}</table>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}

type MdNode = { type: string; value?: string; children?: MdNode[] };

// Raw HTML stays text, except `<br>`, which tables need for a line break in a cell.
function remarkBreakTags() {
  const walk = (node: MdNode) => {
    node.children?.forEach((child, i) => {
      if (child.type === "html" && /^<br\s*\/?>$/i.test(child.value?.trim() ?? "")) {
        node.children![i] = { type: "break" };
      } else {
        walk(child);
      }
    });
  };
  return (tree: MdNode) => walk(tree);
}

type MdExtension = Exclude<NonNullable<Data["fromMarkdownExtensions"]>[number], unknown[]>;
type ExitHandle = NonNullable<NonNullable<MdExtension["exit"]>[string]>;

/**
 * Keep a `C:\` link target as written. Markdown drops a backslash before
 * punctuation, so `C:\repo\.github` would name another file.
 */
function remarkDrivePaths(this: Processor) {
  const data = this.data();
  const read: ExitHandle = function (token) {
    const url = this.resume();
    const written = this.sliceSerialize(token);
    const node = this.stack[this.stack.length - 1] as { url?: string };
    node.url = /^[a-z]:\\/i.test(written) ? written : url;
  };
  (data.fromMarkdownExtensions ??= []).push({
    exit: { resourceDestinationString: read, definitionDestinationString: read },
  });
}

// As in Claude and Codex, only `~~x~~` strikes text through; a single `~` stays text.
const REMARK_PLUGINS: Options["remarkPlugins"] = [
  [remarkGfm, { singleTilde: false }],
  remarkBreakTags,
  remarkDrivePaths,
];

/** Read four spaces at the start of a line as spaces, as the composer does. */
function remarkNoIndentedCode(this: Processor) {
  const data = this.data();
  (data.micromarkExtensions ??= []).push({ disable: { null: ["codeIndented"] } });
}
const TAGGED_REMARK_PLUGINS: Options["remarkPlugins"] = [
  ...REMARK_PLUGINS!,
  remarkNoIndentedCode,
];

type HastNode = {
  type: string;
  position?: { start: { offset?: number } };
  tagName?: string;
  value?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
};

const hastText = (node: HastNode): string =>
  node.type === "text" ? (node.value ?? "") : (node.children ?? []).map(hastText).join("");

const childElements = (node: HastNode, tags: string[]) =>
  (node.children ?? []).filter((c) => c.type === "element" && tags.includes(c.tagName ?? ""));

/** Codex's column widths: a size class from the longest cell text in the column. */
function sizeColumns(table: HastNode) {
  const rows = childElements(table, ["thead", "tbody"]).flatMap((s) => childElements(s, ["tr"]));
  const cells = rows.map((row) => childElements(row, ["th", "td"]));
  const longest: number[] = [];
  cells.forEach((row) =>
    row.forEach((cell, i) => {
      longest[i] = Math.max(longest[i] ?? 0, hastText(cell).length);
    }),
  );
  cells.forEach((row) =>
    row.forEach((cell, i) => {
      const n = longest[i] ?? 0;
      const size = n <= 40 ? "sm" : n <= 100 ? "md" : n <= 160 ? "lg" : "xl";
      cell.properties = { ...cell.properties, dataColSize: size };
      if (/^\d+$/.test(hastText(cell))) cell.properties.dataNumeric = "";
    }),
  );
}

function rehypeTableColumns() {
  const walk = (node: HastNode) => {
    if (node.type === "element" && node.tagName === "table") sizeColumns(node);
    else node.children?.forEach(walk);
  };
  return (tree: HastNode) => walk(tree);
}

const REHYPE_PLUGINS = [rehypeTableColumns];

/** Split prose around each six-digit hex color into a `data-hex` span, outside code and links, as in Codex. */
function rehypeHexSwatches() {
  const split = (text: HastNode): HastNode[] => {
    const value = text.value ?? "";
    const out: HastNode[] = [];
    let last = 0;
    for (const m of value.matchAll(HEX_COLOR)) {
      const hex = m[2] ?? "";
      const start = m.index + (m[1]?.length ?? 0);
      if (start > last) out.push({ type: "text", value: value.slice(last, start) });
      out.push({
        type: "element",
        tagName: "span",
        properties: { dataHex: hex },
        children: [{ type: "text", value: hex }],
      });
      last = start + hex.length;
    }
    if (out.length === 0) return [text];
    if (last < value.length) out.push({ type: "text", value: value.slice(last) });
    return out;
  };
  const walk = (node: HastNode) => {
    if (node.type === "element" && ["code", "pre", "a"].includes(node.tagName ?? "")) return;
    node.children = node.children?.flatMap((child) => {
      if (child.type === "text") return split(child);
      walk(child);
      return [child];
    });
  };
  return (tree: HastNode) => walk(tree);
}

/**
 * Number each image the reader can see, in order, into `images`, so the viewer can step through them.
 *
 * Args:
 *   images: The list to add them to.
 *   allowLink: The surface's link check; a remote image it rejects stays out of the viewer too.
 */
function rehypeGallery(images: PlacedImage[], allowLink?: (href: string) => boolean) {
  const walk = (node: HastNode) => {
    if (node.type === "element" && node.tagName === "img") {
      const src = node.properties?.src;
      if (
        typeof src === "string" &&
        (isInlineImageSrc(src) || (remoteImageHost(src) && (allowLink?.(src) ?? true)))
      ) {
        node.properties = { ...node.properties, dataGalleryIndex: images.length };
        images.push({
          src,
          alt: typeof node.properties.alt === "string" ? node.properties.alt : "",
          at: node.position?.start.offset ?? 0,
        });
      }
    }
    node.children?.forEach(walk);
  };
  return () => (tree: HastNode) => walk(tree);
}

/** True for a hast paragraph that holds only images, more than one, with nothing but spaces between. */
function isImageRun(node: HastNode | undefined): boolean {
  const kids = node?.children ?? [];
  const images = kids.filter((k) => k.type === "element" && k.tagName === "img").length;
  return (
    images > 1 &&
    kids.every((k) =>
      k.type === "element" ? k.tagName === "img" || k.tagName === "br" : !k.value?.trim(),
    )
  );
}

/** Replace each text node outside code and links with what `split` returns for it. */
function splitTextNodes(node: HastNode, split: (text: HastNode) => HastNode[]) {
  if (node.type === "element" && ["code", "pre", "a"].includes(node.tagName ?? "")) return;
  node.children = node.children?.flatMap((child) => {
    // A "raw" node is HTML, which the reader sees as text.
    if (child.type === "text" || child.type === "raw") return split(child);
    splitTextNodes(child, split);
    return [child];
  });
}

/** Wrap each `$name` of an installed skill in a `data-skill` span, outside code and links. */
function rehypeSkillTokens(names: readonly string[]) {
  const split = (text: HastNode): HastNode[] => {
    const value = text.value ?? "";
    const out: HastNode[] = [];
    let last = 0;
    for (const { name, index } of findSkillMentions(value, names)) {
      if (index > last) out.push({ type: "text", value: value.slice(last, index) });
      out.push({
        type: "element",
        tagName: "span",
        properties: { dataSkill: name },
        children: [{ type: "text", value: `$${name}` }],
      });
      last = index + 1 + name.length;
    }
    if (out.length === 0) return [text];
    if (last < value.length) out.push({ type: "text", value: value.slice(last) });
    return out;
  };
  return () => (tree: HastNode) => splitTextNodes(tree, split);
}

/**
 * Wrap each tag that `markTags` marked in a `data-model-tag` span, outside code, and take the
 * marks out of the rest.
 */
function rehypeModelTokens(places: readonly ModelToken[]) {
  const marked = new RegExp(`@${TAG_START}([^${TAG_LAST}]*${TAG_LAST}.)?`, "gsu");
  return () => (tree: HastNode) => {
    let index = 0;
    const clean = (value: unknown): unknown =>
      typeof value === "string"
        ? withoutTagMarks(value)
        : Array.isArray(value)
          ? value.map(clean)
          : value;
    const walk = (node: HastNode, plain: boolean): HastNode[] => {
      // HTML in a message is a "raw" node, which shows as text.
      if (node.type !== "text" && node.type !== "raw") {
        const inside = plain || ["code", "pre"].includes(node.tagName ?? "");
        for (const [name, value] of Object.entries(node.properties ?? {}))
          node.properties![name] = clean(value);
        node.children = node.children?.flatMap((child) => walk(child, inside));
        return [node];
      }
      const value = node.value ?? "";
      if (!hasTagMark(value)) return [node];
      const out: HastNode[] = [];
      let last = 0;
      const push = (end: number) => {
        if (end > last) out.push({ type: "text", value: withoutTagMarks(value.slice(last, end)) });
      };
      for (const m of value.matchAll(marked)) {
        const place = places[index++];
        if (plain || !place || !m[1]) continue;
        push(m.index);
        const shown = withoutTagMarks(m[0]);
        const cut = place.tag.effort ? shown.indexOf("\u00a0") : shown.length;
        out.push({
          type: "element",
          tagName: "span",
          properties: {
            dataModelTag: JSON.stringify({
              tag: place.tag,
              name: shown.slice(1, cut),
              effort: shown.slice(cut),
            }),
          },
          children: [{ type: "text", value: shown }],
        });
        last = m.index + m[0].length;
      }
      push(value.length);
      return out;
    };
    walk(tree, false);
  };
}

/** Wrap each tool name in a `data-tool` span: in plain text, and as a whole inline code. */
function rehypeToolNames(lookup: ToolNameLookup, streaming: boolean) {
  const tool = (name: string): HastNode => ({
    type: "element",
    tagName: "span",
    properties: { dataTool: name },
    children: [{ type: "text", value: name }],
  });
  return () => (tree: HastNode) => {
    // While the reply streams, its last text can still grow into a longer name.
    let tail: HastNode | undefined = streaming ? tree : undefined;
    while (tail?.children?.length) tail = tail.children.at(-1);
    const walk = (node: HastNode) => {
      if (node.type === "element" && ["pre", "a"].includes(node.tagName ?? "")) return;
      node.children = node.children?.flatMap((child) => {
        if (child.type === "text")
          return splitToolNames(child.value ?? "", lookup, child === tail).map((piece) =>
            piece.tool ? tool(piece.text) : { type: "text", value: piece.text },
          );
        if (child.tagName === "code") {
          const text = child.children?.[0];
          const name = child.children?.length === 1 && text !== tail ? text?.value : undefined;
          return name && lookup(name, true) ? [tool(name)] : [child];
        }
        walk(child);
        return [child];
      });
    };
    walk(tree);
  };
}

/** A sent skill mention: the book icon in place of the `$`, then the name, on the bubble's fill. */
function SkillToken({ name }: { name: string }) {
  return (
    <span
      data-skill-token=""
      data-skill-name={name}
      className="cursor-text whitespace-nowrap rounded-[4px] bg-primary-foreground/20 px-0.5 transition-colors data-[skill-hover]:bg-primary-foreground/35"
    >
      <BookOpenText aria-hidden className="me-0.5 inline size-[1em] align-[-0.125em]" />
      {/* The `$` stays in the text, so a copy of the message keeps the mention. */}
      <span className="text-[length:0px]">$</span>
      {name}
    </span>
  );
}

/** A Markdown link; one whose target is a project file opens that file where the chat can. */
function MarkdownLink({ children, href, ...rest }: React.ComponentProps<"a">) {
  const links = React.useContext(FileLinkContext);
  const file = links && href ? parseFileHref(href) : null;
  // The browser reads a drive letter as a scheme, so a drive path never becomes an address.
  const drive = href !== undefined && isDriveHref(href);
  if (links && file && links.canOpen(file.path))
    return (
      <FileLinkMenu target={() => ({ ...links.target(file.path), line: file.line ?? undefined })}>
        <a
          {...rest}
          {...(drive
            ? {
                role: "link",
                tabIndex: 0,
                className: cn(rest.className, "cursor-pointer"),
                onKeyDown: (e: React.KeyboardEvent<HTMLAnchorElement>) => {
                  if (e.key === "Enter" && e.target === e.currentTarget) e.currentTarget.click();
                },
              }
            : { href, target: "_blank", rel: "noreferrer noopener" })}
          title={links.local ? msg("shared.agent.open_file_local_hint") : rest.title}
          onClick={(e) => {
            // File code inside the link opened the file already.
            if (e.defaultPrevented) return;
            // On the web a modifier click stays the browser's own.
            if (!drive && !links.local && (e.metaKey || e.ctrlKey || e.shiftKey)) return;
            e.preventDefault();
            links.open(file.path, file.line, links.local && (e.metaKey || e.ctrlKey));
          }}
        >
          {children}
        </a>
      </FileLinkMenu>
    );
  if (drive) return <>{children}</>;
  const chat = href ? linkedChat(href) : null;
  if (chat) return <ChatLink {...chat} label={children} href={href} rest={rest} />;
  const link = (
    <a
      {...rest}
      href={href}
      onClick={(e) => openInApp(e, href)}
      // A footnote's `#` link moves within this message; every other link opens a new tab.
      {...(href?.startsWith("#") ? {} : { target: "_blank", rel: "noreferrer noopener" })}
    >
      {children}
    </a>
  );
  return href && pullBase(href) ? <PullCard url={href}>{link}</PullCard> : link;
}

/** Settings > Chat: a double-click on inline code selects the whole snippet, not one word. */
function selectSnippet(e: React.MouseEvent) {
  const code = (e.target as Element).closest?.("code");
  if (!code || code.closest("pre, .md-file-link") || !readDevicePrefs().selectInlineCode) return;
  window.getSelection()?.selectAllChildren(code);
}

/** Inline code that names a file: a link when the chat can open it, else plain code. */
function FileCode({
  text,
  file,
  rest,
}: {
  text: string;
  file: { path: string; line: number | null };
  rest: React.ComponentProps<"code">;
}) {
  const links = React.useContext(FileLinkContext);
  if (links?.canOpen(file.path))
    return <FileLinkCode text={text} path={file.path} line={file.line} links={links} />;
  return (
    <code dir="ltr" {...rest}>
      {text}
    </code>
  );
}

/** A file name with a line, such as `setup.py:12`. Only digits follow its colon, and a scheme has no file ending. */
const FILE_LINE_HREF = /^[^/?#:]*[^/?#:]\.[a-z]\w*:\d+(?:[-:]\d+)?(?:#.*)?$/i;

const urlTransform: UrlTransform = (url, key, node) => {
  // MarkdownImage never uses a file's path as an address.
  if (key === "src" && node.tagName === "img" && (isInlineImageSrc(url) || localImagePath(url))) return url;
  // `setup.py:` reads as an unknown scheme, which the default blocks; `./` makes it a path.
  if (key === "href" && FILE_LINE_HREF.test(url)) return `./${url}`;
  // `C:` reads as a scheme too. MarkdownLink opens this path as a file and never as an address.
  if (key === "href" && node.tagName === "a" && isDriveHref(url) && parseFileHref(url)) return url;
  // MarkdownLink makes the engine's own link to a chat a link of this app.
  if (key === "href" && node.tagName === "a" && linkedChat(url)?.native) return url;
  return defaultUrlTransform(url);
};

/** The place of a visualization that the model still writes. */
function CreatingVisualization() {
  return (
    <div role="status" className="md-visualization flex h-60 items-center justify-center">
      <Spinner now size="page" className="text-primary" />
      <span className="sr-only">{msg("shared.agent.visualization_creating")}</span>
    </div>
  );
}

/**
 * Load the visualization frame only near the viewport, as code blocks
 * highlight. A fragment that loops forever still freezes a browser that runs
 * the frame on the app's thread, but only once the user scrolls to it, not
 * every time the chat opens.
 */
function LiveVisualization({ code }: { code: string }) {
  const root = React.useRef<HTMLDivElement>(null);
  const near = useNearViewport(root);
  const place = {
    srLabel: msg("shared.agent.visualization_loading"),
    className: "md-visualization h-60 py-0",
    skeleton: <ChartSkeleton height={240} />,
  };
  // Nothing loads far from the viewport, so that time is no wait to measure.
  if (!near)
    return (
      <div ref={root}>
        <LoadingState wait={null} {...place} />
      </div>
    );
  return (
    <React.Suspense fallback={<LoadingState name="visualization-code" {...place} />}>
      <MarkdownVisualization code={code} />
    </React.Suspense>
  );
}

function PreBlock({ end, children }: { end?: number; children?: React.ReactNode }) {
  const { userTone, openFenceEnd, uiBlocks, visualizations, uiHost } = React.useContext(MarkdownContext);
  const drawMath = useDevicePrefs().renderMath;
  const [svgFailed, setSvgFailed] = React.useState(false);
  const [mathFailed, setMathFailed] = React.useState(false);
  const onMathError = React.useCallback(() => setMathFailed(true), []);
  const [mermaidFailed, setMermaidFailed] = React.useState(false);
  const onMermaidError = React.useCallback(() => setMermaidFailed(true), []);
  const child = React.Children.toArray(children).find(
    (c): c is React.ReactElement<{ className?: string; children?: React.ReactNode }> =>
      React.isValidElement(c),
  );
  const language = /language-([^\s]+)/.exec(child?.props.className ?? "")?.[1] ?? "";
  const code = extractCodeText(child?.props.children).replace(/\n$/, "");
  if (userTone) {
    return (
      <pre
        dir="ltr"
        className="my-2 overflow-x-auto whitespace-pre rounded-[12px] bg-current/10 p-2 text-left"
      >
        {code}
      </pre>
    );
  }
  if (language === DISPLAY_MATH_LANG) return <MathFormula tex={code} display />;
  const open = openFenceEnd !== null && end !== undefined && end >= openFenceEnd;
  // As in ChatGPT, a half-streamed visualization shows a note, not its code, and draws once its fence closes.
  if (
    visualizations &&
    language.toLowerCase() === VISUALIZE_LANG &&
    (open || isVisualizationFragment(code))
  )
    return open ? (
      <CreatingVisualization />
    ) : (
      <LiveVisualization code={code} />
    );
  // Unlike an image, a ui block grows in place as it streams: the parser holds back a half-typed tag.
  if (uiBlocks && language === "ui") return <UiBlock source={code} open={open} host={uiHost} />;
  // A half-streamed image or formula would flicker, so it shows as code until its fence closes.
  const preview = open ? undefined : isSvgFence(language, code) && !svgFailed ? (
    // An <img> never runs the SVG's scripts or loads its links, unlike inline markup.
    // SVG that does not parse shows its source, not a broken image.
    <img
      src={svgDataUrl(code)}
      alt="SVG"
      className="max-h-96 max-w-full"
      onError={() => setSvgFailed(true)}
    />
  ) : isMathFence(language) && drawMath && !mathFailed ? (
    // TeX that KaTeX cannot draw, such as a whole document, shows as highlighted code.
    <MathFormula tex={code} display onError={onMathError} />
  ) : language.toLowerCase() === "mermaid" && !mermaidFailed ? (
    // A diagram Mermaid cannot parse shows its source, as in Codex.
    <React.Suspense
      fallback={
        <LoadingState
          name="mermaid-code"
          className="h-24 py-0"
          skeleton={<Bone className="h-24 w-full" />}
        />
      }
    >
      <MarkdownMermaid code={code} onError={onMermaidError} />
    </React.Suspense>
  ) : undefined;
  // As in Codex, a fence with no tag is colored by a guessed language, but its header names none.
  return (
    <CodeBlock
      language={language}
      guessed={language || open ? undefined : guessLanguage(code)}
      code={code}
      open={open}
      preview={preview}
    />
  );
}

/**
 * Show one Markdown image: inline data at once, a remote one after a click.
 *
 * Args:
 *   props: The image props from react-markdown.
 *
 * Returns:
 *   The image element.
 */
function renderImage({ node, src, alt }: React.ComponentProps<"img"> & ExtraProps) {
  const index = node?.properties?.dataGalleryIndex;
  return (
    <MarkdownImage
      src={typeof src === "string" ? src : ""}
      alt={alt ?? ""}
      index={typeof index === "number" ? index : undefined}
    />
  );
}

const COMPONENTS: Components = {
  // As in Codex, a paragraph of images only is a wrapping grid.
  p: ({ node, ...props }) =>
    isImageRun(node as HastNode | undefined) ? (
      <div dir="auto" className="md-image-grid" {...props} />
    ) : (
      <p dir="auto" {...props} />
    ),
  h1: ({ node: _node, ...props }) => <h1 dir="auto" {...props} />,
  h2: ({ node: _node, ...props }) => <h2 dir="auto" {...props} />,
  h3: ({ node: _node, ...props }) => <h3 dir="auto" {...props} />,
  h4: ({ node: _node, ...props }) => <h4 dir="auto" {...props} />,
  h5: ({ node: _node, ...props }) => <h5 dir="auto" {...props} />,
  h6: ({ node: _node, ...props }) => <h6 dir="auto" {...props} />,
  ul: ({ node: _node, ...props }) => <ul dir="auto" {...props} />,
  ol: ({ node: _node, ...props }) => <ol dir="auto" {...props} />,
  blockquote: ({ node: _node, ...props }) => <blockquote dir="auto" {...props} />,
  span: ({ node: _node, ...props }) => {
    const skill = (props as Record<string, unknown>)["data-skill"];
    if (typeof skill === "string") return <SkillToken name={skill} />;
    const tool = (props as Record<string, unknown>)["data-tool"];
    if (typeof tool === "string") return <ToolNameToken name={tool} />;
    const model = (props as Record<string, unknown>)["data-model-tag"];
    if (typeof model === "string") return <ModelTagToken {...JSON.parse(model)} />;
    const hex = (props as Record<string, unknown>)["data-hex"];
    if (typeof hex === "string")
      return (
        <span>
          {hex}
          <HexSwatch hex={hex} />
        </span>
      );
    return <span {...props} />;
  },
  a: ({ node: _node, ...props }) => <MarkdownLink {...props} />,
  code: ({ node: _node, children, ...rest }) => {
    const text = typeof children === "string" ? children : "";
    if (text.startsWith(INLINE_MATH_MARK))
      return <MathFormula tex={text.slice(1)} display={false} />;
    if (isHexColor(text))
      return (
        <>
          <code dir="ltr" {...rest}>
            {children}
          </code>
          <HexSwatch hex={text} />
        </>
      );
    const file = parseFilePath(text);
    if (file) return <FileCode text={text} file={file} rest={rest} />;
    return (
      <code dir="ltr" {...rest}>
        {children}
      </code>
    );
  },
  pre: ({ node, children }) => <PreBlock end={node?.position?.end.offset}>{children}</PreBlock>,
  table: ({ node, children }) => (
    <TableBlock start={node?.position?.start.offset} end={node?.position?.end.offset}>
      {children}
    </TableBlock>
  ),
  // A remote image loads only after a click that names its host, as in Claude and Codex, so a
  // reply cannot send chat data to a host in its URL unseen.
  img: renderImage,
};

export interface MessageMarkdownProps {
  content: string;
  className?: string;
  /** When set, a link whose href fails this check renders as plain text. */
  allowLink?: (href: string) => boolean;
  /** The user's own message: plain code fences, no paragraph margins. */
  tone?: "user-message";
  /** The models that the user's own message tags; the content holds each one as text. */
  modelTags?: readonly ModelTag[];
  /** The reply is still streaming, so its half-typed tail gets repaired. */
  streaming?: boolean;
  /** Headings sit this many levels deeper for assistive tech, as under a card's own heading. */
  headingLevelOffset?: number;
  /** Draw ```ui fences as components, for the agent's answers. Only a chat that provides UiActionsContext opts in. */
  uiBlocks?: boolean;
  /**
   * Run ```visualize fences in a sandboxed frame. Only the agent's reply bubble
   * opts in: tool output, files and pasted text may hold fences that nobody
   * meant as a chart, so they show as code.
   */
  visualizations?: boolean;
  /**
   * Draw the chat's tool names with their icon and readable name. Only the
   * agent's own words opt in, not files, tool output or pasted text.
   */
  toolNames?: boolean;
}

/** The default renderers, with each heading's aria-level moved `offset` levels deeper (at most 6). */
function headingComponents(offset: number): Components {
  const levels = [1, 2, 3, 4, 5, 6] as const;
  return {
    ...COMPONENTS,
    ...Object.fromEntries(
      levels.map((level) => {
        const Tag = `h${level}` as const;
        const Heading = ({
          node: _node,
          ...props
        }: React.ComponentProps<typeof Tag> & ExtraProps) => (
          <Tag dir="auto" {...props} aria-level={Math.min(level + offset, 6)} />
        );
        return [Tag, Heading];
      }),
    ),
  };
}

const LinkRenderer = COMPONENTS.a as React.ComponentType<React.ComponentProps<"a">>;

const NO_TAGS: readonly ModelTag[] = [];
const NO_PLACES: ModelToken[] = [];

/** One block of a message. A block that did not change does not draw again. */
const DrawnBlock = React.memo(function DrawnBlock({
  block: { nodes, source, openFenceEnd },
  shared,
}: {
  block: MarkdownBlock;
  shared: Omit<MarkdownContextValue, "source" | "openFenceEnd">;
}) {
  const ctx = React.useMemo<MarkdownContextValue>(
    () => ({ ...shared, source, openFenceEnd }),
    [shared, source, openFenceEnd],
  );
  return <MarkdownContext.Provider value={ctx}>{nodes}</MarkdownContext.Provider>;
});

// A code span ends at a run of as many backticks as it starts with.
const CODE_SPAN = /(?<!`)(`+)(?!`)(.*?[^`])\1(?!`)/gs;

/** One line of text as typed, with its backtick code as code. Nothing else is Markdown. */
export function InlineMarkdown({ content }: { content: string }) {
  const parts: React.ReactNode[] = [];
  let end = 0;
  for (const span of content.matchAll(CODE_SPAN)) {
    parts.push(
      content.slice(end, span.index),
      <code
        key={span.index}
        dir="ltr"
        className="rounded-[4px] bg-muted px-1 py-px font-mono text-[0.92em]"
      >
        {span[2]}
      </code>,
    );
    end = span.index + span[0].length;
  }
  return (
    <>
      {parts}
      {content.slice(end)}
    </>
  );
}

export function MessageMarkdown({
  content,
  className,
  allowLink,
  tone,
  modelTags = NO_TAGS,
  streaming,
  headingLevelOffset = 0,
  uiBlocks = false,
  visualizations = false,
  toolNames = false,
}: MessageMarkdownProps) {
  const userTone = tone === "user-message";
  const { source, places } = React.useMemo(() => {
    if (userTone) return markTags(content, modelTags);
    return {
      source: prepareMath(streaming ? repairStreamingMarkdown(content) : content),
      places: NO_PLACES,
    };
  }, [content, streaming, userTone, modelTags]);
  const uiChat = React.useContext(UiActionsContext) !== null;
  const uiHost = React.useMemo<UiBlockHost>(
    () => ({
      // A markdown element draws plain markdown: no ui fences inside, and the same link rule.
      renderMarkdown: (text) => <MessageMarkdown content={text} allowLink={allowLink} />,
      renderMath: (tex) => <MathFormula tex={tex} display />,
      allowLink,
    }),
    [allowLink],
  );
  const shared = React.useMemo(
    () => ({
      userTone,
      uiBlocks: uiBlocks && uiChat && !userTone,
      visualizations: visualizations && !userTone,
      uiHost,
    }),
    [userTone, uiBlocks, uiChat, visualizations, uiHost],
  );
  const skills = React.useContext(SkillsContext);
  const chatTools = React.useContext(ToolNamesContext);
  const toolLookup = toolNames && !userTone ? chatTools : null;
  const hoverCards = React.useMemo(
    () => (places.length ? [...skills, ...modelTagCards(places.map(({ tag }) => tag))] : skills),
    [skills, places],
  );
  const skillHover = useSkillHover(hoverCards);
  const [viewerIndex, setViewerIndex] = React.useState<number | null>(null);
  const galleryImages = React.useMemo<PlacedImage[]>(() => [], []);
  const gallery = React.useMemo<ImageGallery>(
    () => ({ images: galleryImages, open: setViewerIndex }),
    [galleryImages],
  );
  const { font, size } = useCodeAppearance();
  const codeFont = safeFontFamily(font);
  // Settings > Code: the font and size for code blocks, and the font for inline code.
  const codeStyle = {
    "--md-code-font": codeFont ? `${codeFont}, var(--font-mono)` : undefined,
    "--md-code-size": size > 0 ? `${size}px` : undefined,
  } as React.CSSProperties;
  // remark-gfm gives each message the same footnote ids; a prefix per message keeps a
  // footnote link in its own message when two replies in one chat both use [^1].
  const footnoteId = React.useId().replace(/[^\w-]/g, "");
  const footnoteIds = React.useMemo(
    () => ({ clobberPrefix: `user-content-${footnoteId}-` }),
    [footnoteId],
  );
  const components = React.useMemo<Components>(() => {
    const base = headingLevelOffset > 0 ? headingComponents(headingLevelOffset) : COMPONENTS;
    return allowLink
      ? {
          ...base,
          a: ({ node: _node, ...props }) =>
            props.href !== undefined && allowLink(props.href) ? (
              <LinkRenderer {...props} />
            ) : (
              <>{props.children}</>
            ),
          // A surface that limits links limits remote images too: a click on one also
          // sends a request to the host in its URL.
          img: (props) =>
            typeof props.src === "string" &&
            (isInlineImageSrc(props.src) || allowLink(props.src)) ? (
              renderImage(props)
            ) : (
              <span>{props.alt}</span>
            ),
        }
      : base;
  }, [allowLink, headingLevelOffset]);
  const drawBlocks = React.useMemo(
    () =>
      markdownBlocks(
        (live) => ({
          remarkPlugins: places.length > 0 ? TAGGED_REMARK_PLUGINS : REMARK_PLUGINS,
          rehypePlugins: [
            ...REHYPE_PLUGINS,
            rehypeHexSwatches,
            rehypeGallery(galleryImages, allowLink),
            // Before the skills, so that no other step cuts a marked tag in two.
            ...(places.length > 0 ? [rehypeModelTokens(places)] : []),
            ...(userTone && skills.length > 0 ? [rehypeSkillTokens(skills.map((s) => s.name))] : []),
            ...(toolLookup ? [rehypeToolNames(toolLookup, live)] : []),
          ],
          components,
          urlTransform,
          remarkRehypeOptions: footnoteIds,
        }),
        galleryImages,
      ),
    [userTone, skills, places, galleryImages, allowLink, toolLookup, components, footnoteIds],
  );
  // The parse is the slow part of a message, so it runs again only for new text or
  // options, and not each time something around the chat draws.
  const blocks = React.useMemo(() => {
    const live = Boolean(streaming);
    return drawBlocks(source, live, live && !userTone ? openFenceStart(source) : null);
  }, [drawBlocks, source, streaming, userTone]);
  // As in react-markdown, a new paragraph does not change the key of a table or the footnotes after it.
  const keys = React.useMemo(() => {
    const counts = new Map<string, number>();
    return blocks.map(({ name }) => {
      const count = counts.get(name) ?? 0;
      counts.set(name, count + 1);
      return `${name}-${count}`;
    });
  }, [blocks]);
  return (
    <ImageGalleryContext.Provider value={gallery}>
      {/* React hoists this into the head once, however many messages render. */}
      <style href="skynet-message-markdown" precedence="default">
        {MARKDOWN_CSS}
      </style>
      <div
        dir="auto"
        className={cn("md-root", userTone ? "md-user" : "md-fade", className)}
        style={codeStyle}
        onPointerOver={skillHover.onPointerOver}
        onPointerOut={skillHover.onPointerOut}
        onDoubleClick={selectSnippet}
      >
        {blocks.map((block, i) => (
          <React.Fragment key={keys[i]}>
            {i > 0 && "\n"}
            <DrawnBlock block={block} shared={shared} />
          </React.Fragment>
        ))}
        {skillHover.card}
      </div>
      <ImageViewer images={galleryImages} index={viewerIndex} onIndex={setViewerIndex} />
    </ImageGalleryContext.Provider>
  );
}
