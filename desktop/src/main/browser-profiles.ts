import { createHash } from "node:crypto";

import { AGENT_BROWSER_PARTITION } from "./agent-browser";

// The browser's profiles. Each one keeps its cookies and storage apart. The web
// app owns their names; this file only says where the pages of one keep data.

/** The profile that always exists. It is the browser's one session from before there were profiles. */
export const DEFAULT_PROFILE = "default";

/** Incognito pages keep nothing after the app closes. The id says it, so no page can lose that by a late list. */
export const isIncognito = (id: string): boolean => id === "incognito" || id.startsWith("incognito-");

/** Read a profile id that came from outside, or null. */
export const profileId = (raw: unknown): string | null => (typeof raw === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(raw) ? raw : null);

/** How a new tab starts. The user picks it in the settings. */
export interface TabDefaults {
  /** The profile of the user's own new tabs. */
  profile: string;
  zoom: number;
  colorScheme: "system" | "light" | "dark";
  /** The page size of an agent's tab that asks for none; null fills the pane. */
  viewport: { width: number; height: number } | null;
}

export const TAB_DEFAULTS: TabDefaults = { profile: DEFAULT_PROFILE, zoom: 1, colorScheme: "system", viewport: null };

const inRange = (value: unknown, min: number, max: number): value is number => typeof value === "number" && value >= min && value <= max;

/** Read the defaults that the web app sent. A bad part falls back to the browser's own. */
export function parseTabDefaults(raw: unknown): TabDefaults {
  const given = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const size = given.viewport as { width?: unknown; height?: unknown } | null | undefined;
  return {
    profile: profileId(given.profile) ?? DEFAULT_PROFILE,
    zoom: inRange(given.zoom, 0.25, 5) ? given.zoom : 1,
    colorScheme: given.colorScheme === "light" || given.colorScheme === "dark" ? given.colorScheme : "system",
    viewport: size && inRange(size.width, 240, 3840) && inRange(size.height, 240, 3840) ? { width: Math.round(size.width), height: Math.round(size.height) } : null,
  };
}

/** The session partition of a profile. The id goes in as a hash, so it never reaches a file name. */
export function partitionOf(id: string): string {
  if (id === DEFAULT_PROFILE) return AGENT_BROWSER_PARTITION;
  const name = `skynet-agent-browser-${createHash("sha256").update(id).digest("hex").slice(0, 16)}`;
  return isIncognito(id) ? name : `persist:${name}`;
}
