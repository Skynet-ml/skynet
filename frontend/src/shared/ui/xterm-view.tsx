"use client";

/*
 * A real terminal (xterm.js) on a shell that runs on the Mac. The view reads the
 * shell's byte stream with a long poll and sends every key and size change back.
 * The provider sign-in terminal and the chat's Terminal tab both use it.
 */

import type { ITheme, Terminal as XTerm } from "@xterm/xterm";
import * as React from "react";
import {
  type CodePalette,
  codePalette,
  safeFontFamily,
  useCodeAppearance,
} from "@/shared/lib/code-appearance";
import { useDarkMode } from "@/shared/hooks/use-dark-mode";
import { TERMINAL_SIZE, readDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { quoteFont } from "@/shared/lib/own-fonts";
import { cn } from "@/shared/lib/utils";
import { openInDefaultApp } from "./agent/file-actions";
import { type CommandTracker, fadeIn, trackCommands } from "./xterm-commands";
import { linkTerminal, webLinkHandler } from "./xterm-links";

/** One read of the shell: the output after an offset, and the offset to ask for next. */
export interface ShellChunk {
  data: string;
  offset: number;
  status: string;
  /** The shell's id; a new id means a new shell, so the view starts a clean screen. */
  id?: string;
}

/** How the view talks to its shell. */
export interface ShellIo {
  /** Read the output after `since`; the backend waits a short time for new output. */
  read: (since: number) => Promise<ShellChunk>;
  send: (data: string) => Promise<unknown>;
  resize: (cols: number, rows: number) => Promise<unknown>;
}

/** What a host can do with the view's terminal. */
export interface XtermControl {
  focus: () => void;
  /** Drops the old lines from the view. The shell does not know of it. */
  clear: () => void;
}

const IDLE_MS = 1000;
/** The text size until the user sets one in Settings > Code: near the chat's own text. */
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Turn any CSS color (oklch, var-resolved, named) into the rgb() form xterm.js reads. */
function toRgb(color: string): string {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 1;
  const context = canvas.getContext("2d");
  if (!context) return color;
  context.fillStyle = color;
  context.fillRect(0, 0, 1, 1);
  const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
  return `rgba(${r}, ${g}, ${b}, ${((a ?? 255) / 255).toFixed(3)})`;
}

/**
 * The terminal's font list: the Settings > Code font first, then the app's mono font.
 *
 * Args:
 *   host: The element the terminal sits in; it carries the app's mono font.
 *   codeFont: The Settings > Code font list, or empty.
 *
 * Returns:
 *   A CSS font-family list.
 */
function terminalFont(host: HTMLElement, codeFont: string): string {
  const mono = getComputedStyle(host).fontFamily;
  return codeFont ? `${codeFont}, ${mono}` : mono;
}

/** The terminal's colors: its ground, its text and the hues that programs ask for. */
type TerminalPalette = {
  bg: string;
  text: string;
  muted: string;
  accent: string;
  red: string;
  green: string;
  yellow: string;
  blue: string;
  magenta: string;
  cyan: string;
};

/**
 * Read one of the app's color tokens. The canvas in `toRgb` cannot resolve `var()`.
 *
 * Args:
 *   name: The CSS custom property, for example `--bg`.
 *   fallback: The color when the token is not set.
 *
 * Returns:
 *   The token's color.
 */
function appVar(name: string, fallback: string): string {
  if (typeof document === "undefined") return fallback;
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

/**
 * The terminal's colors. The Skynet theme uses the app's own greys and red: blue, cyan
 * and magenta only decorate, so they are greys; green and yellow keep their meaning.
 * Another Settings > Code theme gives its own token colors.
 *
 * Args:
 *   code: The Settings > Code theme's palette.
 *   own: Whether that theme is Skynet's.
 *
 * Returns:
 *   The palette, on the same ground as the pane around it.
 */
function terminalPalette(code: CodePalette, own: boolean): TerminalPalette {
  const bg = appVar("--background", code.bg);
  const accent = appVar("--primary", code.fn);
  if (!own)
    return {
      bg,
      accent,
      text: code.text,
      muted: code.comment,
      red: code.keyword,
      green: code.string,
      yellow: code.type,
      blue: code.fn,
      magenta: code.number,
      cyan: `color-mix(in oklab, ${code.fn}, ${code.string})`,
    };
  const text = appVar("--foreground", code.text);
  const muted = appVar("--muted-foreground", code.comment);
  return {
    bg,
    accent,
    text,
    muted,
    red: accent,
    green: appVar("--success", code.string),
    yellow: `color-mix(in oklab, ${appVar("--warning", code.type)}, ${muted} 50%)`,
    blue: muted,
    magenta: `color-mix(in oklab, ${text}, ${accent} 45%)`,
    cyan: text,
  };
}

/**
 * The look every terminal in the app shares: Settings > Code decides its theme,
 * font and size, as for code blocks.
 *
 * Returns:
 *   The palette, the font family and the font size in pixels.
 */
function useTerminalLook(): {
  palette: TerminalPalette;
  codeFont: string;
  fontSize: number;
} {
  const appearance = useCodeAppearance();
  const { terminalFont: ownFont, terminalSize } = useDevicePrefs();
  const dark = useDarkMode();
  const theme = dark ? appearance.dark : appearance.light;
  const palette = React.useMemo(() => {
    const code = codePalette(dark ? "dark" : "light", theme);
    return terminalPalette(code, theme === "skynet");
  }, [dark, theme]);
  return {
    palette,
    codeFont: ownFont ? quoteFont(ownFont) : safeFontFamily(appearance.font),
    fontSize: terminalSize || (appearance.size > 0 ? appearance.size : TERMINAL_SIZE),
  };
}

/**
 * The frame of a terminal outside the chat's Terminal tab (provider sign-ins, the
 * Usage page), in the same colors, font and size as the chat's terminal.
 *
 * Args:
 *   props: The section's props; `className` adds to the frame.
 */
export function TerminalFrame({ className, style, ...props }: React.ComponentProps<"section">) {
  const { palette, codeFont, fontSize } = useTerminalLook();
  return (
    <section
      {...props}
      style={{
        background: palette.bg,
        color: palette.text,
        fontFamily: codeFont ? `${codeFont}, var(--font-mono)` : undefined,
        fontSize,
        ...style,
      }}
      className={cn("overflow-hidden rounded-xl border border-border font-mono", className)}
    />
  );
}

/**
 * The xterm.js colors, with the app's scrollbar. The canvas-drawn terminal cannot read CSS variables.
 *
 * Args:
 *   c: The terminal's palette.
 *
 * Returns:
 *   The xterm.js theme.
 */
function terminalTheme(c: TerminalPalette): ITheme {
  const [text, muted, red, green, yellow, blue, magenta, cyan] = [
    c.text,
    c.muted,
    c.red,
    c.green,
    c.yellow,
    c.blue,
    c.magenta,
    c.cyan,
  ].map(toRgb);
  const thumb = toRgb(appVar("--scrollbar-thumb", c.muted));
  const thumbHover = toRgb(appVar("--scrollbar-thumb-hover", c.muted));
  return {
    background: toRgb(c.bg),
    foreground: text,
    cursor: toRgb(c.accent),
    cursorAccent: toRgb(c.bg),
    selectionBackground: toRgb(`color-mix(in oklab, ${c.accent}, transparent 72%)`),
    scrollbarSliderBackground: thumb,
    scrollbarSliderHoverBackground: thumbHover,
    scrollbarSliderActiveBackground: thumbHover,
    black: muted,
    red,
    green,
    yellow,
    blue,
    magenta,
    cyan,
    white: text,
    brightBlack: muted,
    brightRed: red,
    brightGreen: green,
    brightYellow: yellow,
    brightBlue: blue,
    brightMagenta: magenta,
    brightCyan: cyan,
    brightWhite: text,
  };
}

/**
 * Draw a shell with xterm.js. Give the view a new `key` to start on a clean screen.
 *
 * Args:
 *   io: The shell's read, send and resize calls.
 *   running: Whether the shell takes keys.
 *   follow: Keep reading after the shell ends or a read fails, so a new shell shows
 *     (the chat's Terminal tab). Without it the view stops at the end (a sign-in).
 *   onChunk: Gets each read.
 *   onLost: A read failed and the view stopped; only without `follow`.
 *   controlRef: Gets the view's focus and clear calls.
 *   folder: The project folder; Cmd+click then opens the files that the output names.
 *   label: The terminal's accessible name.
 *   className: The host element's classes; it must give the view a size.
 */
export function XtermView({
  io,
  running,
  follow = false,
  onChunk,
  onLost,
  controlRef,
  folder = null,
  label,
  className,
}: {
  io: ShellIo;
  running: boolean;
  follow?: boolean;
  onChunk?: (chunk: ShellChunk) => void;
  onLost?: () => void;
  controlRef?: React.Ref<XtermControl>;
  folder?: string | null;
  label: string;
  className?: string;
}) {
  const hostRef = React.useRef<HTMLDivElement>(null);
  const termRef = React.useRef<XTerm | null>(null);
  const trackerRef = React.useRef<CommandTracker | null>(null);
  const latest = React.useRef({ io, onChunk, onLost, follow, folder });
  React.useEffect(() => {
    latest.current = { io, onChunk, onLost, follow, folder };
  }, [io, onChunk, onLost, follow, folder]);
  React.useImperativeHandle(
    controlRef,
    () => ({
      focus: () => termRef.current?.focus(),
      clear: () => termRef.current?.clear(),
    }),
    [],
  );
  const { palette, codeFont, fontSize } = useTerminalLook();
  const { cursorStyle, cursorBlink, scrollback } = useDevicePrefs();
  const look = React.useRef({ palette, codeFont, fontSize });
  React.useEffect(() => {
    look.current = { palette, codeFont, fontSize };
  }, [palette, codeFont, fontSize]);
  const fitRef = React.useRef<(() => void) | null>(null);

  React.useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let alive = true;
    let observer: ResizeObserver | null = null;
    // Keys go out one request after the other, so they reach the shell in order.
    let keys: Promise<unknown> = Promise.resolve();
    void (async () => {
      const [{ Terminal }, { FitAddon }] = await Promise.all([
        import("@xterm/xterm"),
        import("@xterm/addon-fit"),
      ]);
      // xterm.js measures the font once on open, so a web font must be loaded first.
      // The host has no text, so the browser would not fetch Geist Mono by itself.
      const { codeFont: firstFont, fontSize: firstSize } = look.current;
      await document.fonts
        ?.load(`${firstSize}px ${terminalFont(host, firstFont)}`)
        .catch(() => undefined);
      await document.fonts?.ready;
      if (!alive) return;
      const { palette, codeFont, fontSize } = look.current;
      const prefs = readDevicePrefs();
      const term = new Terminal({
        theme: terminalTheme(palette),
        fontFamily: terminalFont(host, codeFont),
        fontSize,
        lineHeight: 1.5,
        cursorStyle: prefs.cursorStyle,
        cursorBlink: prefs.cursorBlink,
        cursorWidth: 2,
        cursorInactiveStyle: prefs.cursorStyle === "block" ? "outline" : prefs.cursorStyle,
        fontWeightBold: 600,
        macOptionIsMeta: true,
        scrollback: prefs.scrollback,
        // Decorations draw the rail beside a failed command's output.
        allowProposedApi: true,
        linkHandler: webLinkHandler,
      });
      const fit = new FitAddon();
      term.loadAddon(fit);
      term.open(host);
      if (term.element) fadeIn(term.element);
      termRef.current = term;
      trackerRef.current = trackCommands(term);
      linkTerminal(term, () => {
        const { folder } = latest.current;
        return folder && window.skynetDesktop?.openFile
          ? (path) => openInDefaultApp(folder, path)
          : null;
      });
      let size = "";
      const sync = () => {
        // A hidden pane has no size; fitting it would give the shell one column.
        if (host.clientWidth === 0 || host.clientHeight === 0) return;
        fit.fit();
        const next = `${term.cols}x${term.rows}`;
        if (next === size) return;
        size = next;
        void latest.current.io.resize(term.cols, term.rows).catch(() => {});
      };
      sync();
      fitRef.current = sync;
      observer = new ResizeObserver(sync);
      observer.observe(host);
      term.onData((data) => {
        keys = keys.then(() => latest.current.io.send(data).catch(() => {}));
      });
      // Read on each selection, so the setting applies to a terminal that is already open.
      term.onSelectionChange(() => {
        const text = term.getSelection();
        if (text && readDevicePrefs().copyOnSelect)
          void navigator.clipboard?.writeText(text).catch(() => undefined);
      });
      term.focus();

      let offset = 0;
      let shell: string | undefined;
      while (alive) {
        const out = await latest.current.io.read(offset).catch(() => null);
        if (!alive) return;
        if (!out) {
          if (!latest.current.follow) {
            latest.current.onLost?.();
            return;
          }
          await sleep(IDLE_MS);
          continue;
        }
        if (out.id && shell && out.id !== shell) {
          // A new shell: its output starts at 0 on a clean screen.
          term.reset();
          trackerRef.current?.reset();
          shell = out.id;
          offset = 0;
          // The new shell starts at the backend's default size; send ours.
          size = "";
          sync();
          latest.current.onChunk?.(out);
          continue;
        }
        shell = out.id ?? shell;
        if (out.data) term.write(out.data);
        offset = out.offset;
        latest.current.onChunk?.(out);
        if (out.status !== "running") {
          if (!latest.current.follow) return;
          await sleep(IDLE_MS);
        }
      }
    })();
    return () => {
      alive = false;
      fitRef.current = null;
      observer?.disconnect();
      trackerRef.current?.dispose();
      trackerRef.current = null;
      termRef.current?.dispose();
      termRef.current = null;
    };
  }, []);

  React.useEffect(() => {
    const term = termRef.current;
    const host = hostRef.current;
    if (!term || !host) return;
    term.options.theme = terminalTheme(palette);
    term.options.fontFamily = terminalFont(host, codeFont);
    term.options.fontSize = fontSize;
    // A new font size changes how many rows and columns fit.
    fitRef.current?.();
  }, [palette, codeFont, fontSize]);

  React.useEffect(() => {
    const term = termRef.current;
    if (!term) return;
    term.options.disableStdin = !running;
    term.options.cursorStyle = cursorStyle;
    term.options.cursorInactiveStyle = cursorStyle === "block" ? "outline" : cursorStyle;
    term.options.cursorBlink = running && cursorBlink;
    term.options.scrollback = scrollback;
  }, [running, cursorStyle, cursorBlink, scrollback]);

  React.useEffect(() => {
    if (!running) return;
    // On the window, in capture: a dialog or pane around the terminal closes on
    // Escape otherwise. In the terminal, Escape belongs to the shell.
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || !hostRef.current?.contains(document.activeElement)) return;
      event.preventDefault();
      event.stopPropagation();
      void latest.current.io.send("\u001b").catch(() => {});
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [running]);

  return (
    <div
      ref={hostRef}
      aria-label={label}
      style={{ background: palette.bg }}
      // xterm.js paints its own viewport black; the host's ground must show instead.
      className={cn(
        "overflow-hidden font-mono [&_.xterm-viewport]:!bg-transparent",
        className,
      )}
    />
  );
}
