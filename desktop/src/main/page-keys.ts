/** The user's own keys for a page of the Browser tab. The web app reads them from its key rules. */
import type { Input } from "./agent-browser";

const COMMANDS: Readonly<Record<string, Input>> = {
  "preview.refresh": { type: "reload" },
  "preview.focusUrl": { type: "ask-address" },
  "preview.find": { type: "ask-find" },
  "preview.zoomIn": { type: "zoom-step", step: 1 },
  "preview.zoomOut": { type: "zoom-step", step: -1 },
  "preview.resetZoom": { type: "zoom-step", step: 0 },
};

/** The commands that only these keys give when the user has rules; the tab keys stay fixed. */
const PAGE_TYPES: ReadonlySet<unknown> = new Set(Object.values(COMMANDS).map((command) => command.type));

export type PageKeys = ReadonlyMap<string, Input>;

/** A key press in a page, as Electron gives it. */
export interface PageInput {
  key: string;
  code: string;
  meta: boolean;
  control: boolean;
  alt: boolean;
  shift: boolean;
}

/**
 * Read the keys that the web app sends.
 *
 * Args:
 *   raw: A list of `{ command, key }`, or null when the user has no rules.
 *
 * Returns:
 *   The command of each key; null keeps the fixed keys. Unknown entries are left out.
 */
export function parsePageKeys(raw: unknown): PageKeys | null {
  if (!Array.isArray(raw)) return null;
  return new Map(
    raw.slice(0, 256).flatMap((entry: unknown) => {
      const { command, key } = (entry ?? {}) as Record<string, unknown>;
      if (typeof command !== "string" || typeof key !== "string" || !Object.hasOwn(COMMANDS, command)) return [];
      return [[key, COMMANDS[command]!] as const];
    }),
  );
}

// The same places as `key-rules.ts` in the web app: Shift and other layouts change these characters.
const PLACES: Readonly<Record<string, string>> = {
  BracketLeft: "[",
  BracketRight: "]",
  Comma: ",",
  Period: ".",
  Slash: "/",
  Backslash: "\\",
  Semicolon: ";",
  Quote: "'",
  Backquote: "`",
  Minus: "-",
  Equal: "=",
  Space: "space",
};

function nameOf({ key, code }: PageInput): string {
  if (/^[a-z]$/i.test(key)) return key.toLowerCase();
  const place = /^(?:Key([A-Z])|Digit(\d))$/.exec(code);
  if (place) return (place[1] ?? place[2]!).toLowerCase();
  return PLACES[code] ?? (key === "Escape" ? "esc" : key.toLowerCase());
}

/**
 * Give the command of a key press in a page.
 *
 * Args:
 *   keys: The user's keys, or null for the fixed keys.
 *   input: The key press.
 *   mac: Whether Cmd is the main modifier.
 *   fixed: The command of the fixed keys for this press.
 *
 * Returns:
 *   The command, or null when the page keeps the key.
 */
export function pageCommand(keys: PageKeys | null, input: PageInput, mac: boolean, fixed: Input | null): Input | null {
  if (!keys) return fixed;
  const written = (name: string, shift: boolean) =>
    [
      (mac ? input.meta : input.control) && "mod",
      !mac && input.meta && "meta",
      mac && input.control && "ctrl",
      input.alt && "alt",
      shift && "shift",
      name,
    ]
      .filter(Boolean)
      .join("+");
  // Many keyboards have the plus sign on Shift, so there `mod++` is `mod+shift+=`.
  const chosen = keys.get(written(nameOf(input), input.shift)) ?? (input.key === "+" ? keys.get(written("+", false)) : undefined);
  return chosen ?? (fixed && PAGE_TYPES.has(fixed.type) ? null : fixed);
}
