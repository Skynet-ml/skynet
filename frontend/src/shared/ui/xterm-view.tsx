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
  DEFAULT_CODE_SIZE,
  codePalette,
  safeFontFamily,
  useCodeAppearance,
} from "@/shared/lib/code-appearance";
import { cn } from "@/shared/lib/utils";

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

const IDLE_MS = 1000;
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

/** Whether the app shows its dark theme; follows the `dark` class on <html>. */
function useDarkMode(): boolean {
  return React.useSyncExternalStore(
    (notify) => {
      const observer = new MutationObserver(notify);
      observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
      return () => observer.disconnect();
    },
    () => document.documentElement.classList.contains("dark"),
    () => false,
  );
}

/**
 * The xterm.js colors for a Settings > Code theme, so the terminal reads like
 * the app's code blocks. The ANSI colors come from the theme's token colors.
 *
 * Args:
 *   c: The code theme's palette.
 *
 * Returns:
 *   The xterm.js theme.
 */
function terminalTheme(c: CodePalette): ITheme {
  const mix = (a: string, b: string) => toRgb(`color-mix(in oklab, ${a}, ${b})`);
  return {
    background: toRgb(c.bg),
    foreground: toRgb(c.text),
    cursor: toRgb(c.text),
    cursorAccent: toRgb(c.bg),
    selectionBackground: mix(c.fn, "transparent 70%"),
    black: toRgb(c.punct),
    red: toRgb(c.keyword),
    green: toRgb(c.string),
    yellow: toRgb(c.type),
    blue: toRgb(c.fn),
    magenta: toRgb(c.number),
    cyan: mix(c.fn, c.string),
    white: toRgb(c.text),
    brightBlack: toRgb(c.comment),
    brightRed: toRgb(c.keyword),
    brightGreen: toRgb(c.string),
    brightYellow: toRgb(c.type),
    brightBlue: toRgb(c.fn),
    brightMagenta: toRgb(c.number),
    brightCyan: mix(c.fn, c.string),
    brightWhite: toRgb(c.text),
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
 *   label: The terminal's accessible name.
 *   className: The host element's classes; it must give the view a size.
 */
export function XtermView({
  io,
  running,
  follow = false,
  onChunk,
  onLost,
  label,
  className,
}: {
  io: ShellIo;
  running: boolean;
  follow?: boolean;
  onChunk?: (chunk: ShellChunk) => void;
  onLost?: () => void;
  label: string;
  className?: string;
}) {
  const hostRef = React.useRef<HTMLDivElement>(null);
  const termRef = React.useRef<XTerm | null>(null);
  const latest = React.useRef({ io, onChunk, onLost, follow });
  React.useEffect(() => {
    latest.current = { io, onChunk, onLost, follow };
  }, [io, onChunk, onLost, follow]);
  // Settings > Code decides the terminal's theme, font and size, as for code blocks.
  const appearance = useCodeAppearance();
  const dark = useDarkMode();
  const palette = codePalette(
    dark ? "dark" : "light",
    dark ? appearance.dark : appearance.light,
  );
  const codeFont = safeFontFamily(appearance.font);
  const fontSize = appearance.size > 0 ? appearance.size : DEFAULT_CODE_SIZE;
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
      await document.fonts?.ready;
      if (!alive) return;
      const { palette, codeFont, fontSize } = look.current;
      const term = new Terminal({
        theme: terminalTheme(palette),
        fontFamily: terminalFont(host, codeFont),
        fontSize,
        lineHeight: 1.5,
        cursorBlink: true,
        cursorInactiveStyle: "outline",
        macOptionIsMeta: true,
        scrollback: 5000,
      });
      const fit = new FitAddon();
      term.loadAddon(fit);
      term.open(host);
      termRef.current = term;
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
    term.options.cursorBlink = running;
  }, [running]);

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
      className={cn("overflow-hidden font-mono", className)}
    />
  );
}
