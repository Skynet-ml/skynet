/** The size and the colors of a visual that an agent made as a page. */

import type { VisualTheme } from "@/features/local-engine/types";

const MIN_HEIGHT = 80;
const MAX_HEIGHT = 20_000;

/** The names that T3 tells the agent to use, and Skynet's own token for each one that differs. */
const TOKENS: Record<string, string> = {
  ...Object.fromEntries(
    [
      "background foreground muted muted-foreground card card-foreground popover popover-foreground",
      "secondary secondary-foreground border input ring primary primary-foreground accent",
      "accent-foreground destructive warning success info chart-1 chart-2 chart-3 chart-4 chart-5 chart-6",
      "radius font-sans font-mono",
    ]
      .flatMap((names) => names.split(" "))
      .map((name) => [name, name]),
  ),
  "accent-surface": "accent",
  "code-background": "muted",
  "destructive-foreground": "destructive",
  "warning-foreground": "warning",
  "warning-surface": "warning-dim",
  "success-foreground": "success",
  "info-foreground": "info",
};

const APP_TOKENS: Record<string, string> = {
  "--color-background-primary": "background",
  "--color-background-secondary": "card",
  "--color-background-tertiary": "muted",
  "--color-background-inverse": "foreground",
  "--color-background-warning": "warning-dim",
  "--color-background-success": "success-dim",
  "--color-text-primary": "foreground",
  "--color-text-secondary": "muted-foreground",
  "--color-text-tertiary": "muted-foreground",
  "--color-text-inverse": "background",
  "--color-text-info": "info",
  "--color-text-danger": "destructive",
  "--color-text-success": "success",
  "--color-text-warning": "warning",
  "--color-border-primary": "border",
  "--color-border-secondary": "input",
  "--color-border-danger": "destructive",
  "--color-ring-primary": "ring",
  "--font-sans": "font-sans",
  "--font-mono": "font-mono",
  "--border-radius-md": "radius",
};

type ReadToken = (name: string) => string;

function pick(tokens: Record<string, string>, read: ReadToken): Record<string, string> {
  return Object.fromEntries(
    Object.entries(tokens)
      .map(([name, token]) => [name, read(`--${token}`).trim()] as const)
      .filter(([, value]) => value),
  );
}

export const appVariables = (read: ReadToken) => pick(APP_TOKENS, read);

/** A text that T3 takes as a color (`packages/contracts/src/preview.ts`). It refuses the whole theme for one other text. */
const T3_COLOR =
  /^(?:#[\da-f]{3,8}|[a-z]+|(?:rgba?|hsla?|oklch|oklab|lch|lab|hwb|color)\([a-z\d.,%+ /-]{1,80}\))$/i;

/** Skynet's colors for the picture of a page that the agent checks before it shows the page. */
export function pictureTheme(dark: boolean, read: ReadToken): VisualTheme {
  const colors = Object.entries(pick(TOKENS, read))
    .filter(([name, value]) => !/^(radius$|font-)/.test(name) && T3_COLOR.test(value))
    .map(([name, value]) => [`--${name}`, value]);
  return { appearance: dark ? "dark" : "light", colors: Object.fromEntries(colors) };
}

/** Puts Skynet's colors after the page's own first theme, so the page's later rules still win. */
export function themedPage(html: string, dark: boolean, read: ReadToken): string {
  const rules = Object.entries(pick(TOKENS, read))
    .map(([name, value]) => `--${name}:${value.replace(/[<>{};]/g, "")};`)
    .join("");
  const style = `<style>:root{color-scheme:${dark ? "dark" : "light"};${rules}}html{background:var(--background)}</style>`;
  const theme = html.indexOf('<style id="t3-theme">');
  const end = theme < 0 ? -1 : html.indexOf("</style>", theme);
  return end < 0 ? style + html : html.slice(0, end + 8) + style + html.slice(end + 8);
}

/** The height that the page needs at `width`, from the heights that T3 measured. */
export function fitHeight(
  { height, heights }: { height: number; heights: ReadonlyArray<readonly [number, number]> },
  width: number,
): number {
  const sorted = heights.toSorted((a, b) => a[0] - b[0]);
  const below = sorted.findLast(([at]) => at <= width);
  const above = sorted.find(([at]) => at >= width);
  // Between two widths the taller one, so the end of the page is never cut.
  const fitted = Math.max(below?.[1] ?? 0, above?.[1] ?? 0) || height;
  return clampHeight(fitted, MIN_HEIGHT, MAX_HEIGHT);
}

export function clampHeight(height: number, min: number, max: number): number {
  return Math.round(Math.min(max, Math.max(min, height)));
}

export type PageMessage = { kind: "size"; height: number } | { kind: "link"; url: string };

export function readPageMessage(data: unknown): PageMessage | null {
  if (typeof data !== "object" || data === null) return null;
  const { jsonrpc, method, params } = data as Record<string, unknown>;
  if (jsonrpc !== "2.0" || typeof params !== "object" || params === null) return null;
  const { height, url } = params as Record<string, unknown>;
  if (method === "ui/notifications/size-changed")
    return typeof height === "number" && Number.isFinite(height) && height > 0
      ? { kind: "size", height: clampHeight(height, MIN_HEIGHT, MAX_HEIGHT) }
      : null;
  if (method === "ui/open-link" && typeof url === "string" && /^https?:\/\//i.test(url))
    return { kind: "link", url };
  return null;
}
