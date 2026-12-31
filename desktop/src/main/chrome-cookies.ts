import { createDecipheriv, createHash, pbkdf2Sync, randomUUID } from "node:crypto";
import { copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";

import { getDomain } from "tldts";

// Copy cookies from the user's local Chromium browsers (Chrome, Edge, Brave,
// Chromium) into the agent browser's session, for the sites that the user picks.
// No Electron import here, so tests run it on fake profiles under a temp HOME.
// Never log or return a cookie value.

/** One Chromium browser that the import reads, and its macOS keychain item. */
export interface BrowserKind {
  id: "chrome" | "edge" | "brave" | "chromium";
  name: string;
  /** The folder under ~/Library/Application Support. */
  dir: string[];
  keychain: { service: string; account: string };
}

export const BROWSERS: readonly BrowserKind[] = [
  { id: "chrome", name: "Chrome", dir: ["Google", "Chrome"], keychain: { service: "Chrome Safe Storage", account: "Chrome" } },
  { id: "edge", name: "Edge", dir: ["Microsoft Edge"], keychain: { service: "Microsoft Edge Safe Storage", account: "Microsoft Edge" } },
  { id: "brave", name: "Brave", dir: ["BraveSoftware", "Brave-Browser"], keychain: { service: "Brave Safe Storage", account: "Brave" } },
  { id: "chromium", name: "Chromium", dir: ["Chromium"], keychain: { service: "Chromium Safe Storage", account: "Chromium" } },
];

/** One browser profile that has a cookie database. */
export interface CookieSource {
  /** "<browser id>:<profile folder>", the id that the web app sends back. */
  id: string;
  browser: BrowserKind;
  profileName: string;
  cookies: string;
}

/** Why a sensitive site is not like the others: the site list shows it as a badge. */
export type SiteKind = "bank" | "email" | "signin";

/** One site that has cookies in a profile. */
export interface ImportSite {
  site: string;
  count: number;
  /** The latest cookie access, in Unix seconds. */
  lastAccess: number;
  kind?: SiteKind;
}

/** One cookie in the shape of Electron's `session.cookies.set` details. */
export interface CookieDetails {
  url: string;
  name: string;
  value: string;
  domain?: string;
  path: string;
  secure: boolean;
  httpOnly: boolean;
  expirationDate?: number;
  sameSite: "unspecified" | "no_restriction" | "lax" | "strict";
}

interface CookieRow {
  host_key: string;
  name: string;
  value: string;
  encrypted_value: Uint8Array;
  path: string;
  /** Seconds since 1601: Chrome's microseconds overflow a safe JavaScript number. */
  expires_s: number;
  is_secure: number;
  is_httponly: number;
  samesite: number;
  has_expires: number;
}

/** Why an import failed. The web app shows one message for each code. */
export type ImportErrorCode = "keychain" | "nostore" | "locked" | "eperm" | "timeout" | "failed";

/** An import failure with the code that the web app shows. It never holds a cookie value. */
export class ImportError extends Error {
  constructor(
    readonly code: ImportErrorCode,
    message: string = code,
  ) {
    super(message);
  }
}

// Chrome stores times since 1601-01-01; Unix time starts 11644473600 s later.
const EPOCH_DELTA_S = 11_644_473_600;
const SAME_SITE: Record<number, CookieDetails["sameSite"]> = { 0: "no_restriction", 1: "lax", 2: "strict" };
/** No imported cookie lives longer than this, so a stolen profile copy goes stale. */
export const MAX_COOKIE_AGE_S = 30 * 24 * 60 * 60;
const TICKET_MS = 5 * 60 * 1000;
const PROFILE_DIR = /^(Default|Profile \d+)$/;

// Sites that hold money, mail or other sites' sign-in. They come first in the list with a badge.
const SENSITIVE: Record<string, SiteKind> = Object.fromEntries([
  ...["paypal.com", "stripe.com", "venmo.com", "wise.com", "revolut.com", "coinbase.com", "chase.com", "bankofamerica.com", "wellsfargo.com", "citi.com", "capitalone.com", "americanexpress.com", "schwab.com", "fidelity.com", "vanguard.com", "robinhood.com", "klarna.com", "n26.com", "monzo.com", "hsbc.com", "barclays.co.uk"].map((s) => [s, "bank"]),
  ...["gmail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "proton.me", "protonmail.com", "icloud.com", "fastmail.com", "zoho.com", "aol.com", "gmx.com", "gmx.net", "mail.ru", "yandex.ru"].map((s) => [s, "email"]),
  ...["google.com", "microsoft.com", "microsoftonline.com", "apple.com", "okta.com", "auth0.com", "onelogin.com", "login.gov", "facebook.com", "github.com"].map((s) => [s, "signin"]),
]) as Record<string, SiteKind>;

/** The site that a cookie host belongs to: example.com for .www.example.com, alice.github.io for x.alice.github.io. */
export function siteOf(host: string): string {
  const name = host.toLowerCase().replace(/^\.+|\.+$/g, "");
  // Private suffixes count: two github.io sites belong to two owners. An IP address or a bare suffix is its own site.
  return getDomain(name, { allowPrivateDomains: true }) ?? name;
}

/**
 * The WHERE term for cookies that belong to one top-level site only (CHIPS).
 * A copy without the partition would go to that host on every site.
 */
function unpartitioned(db: DatabaseSync): string {
  return columnsOf(db).has("top_frame_site_key") ? "top_frame_site_key = ''" : "1";
}

function columnsOf(db: DatabaseSync): Set<string> {
  return new Set((db.prepare("PRAGMA table_info(cookies)").all() as { name: string }[]).map((c) => c.name));
}

/** True for hosts that are not public sites: IP addresses, localhost, .local and .internal names. */
export function isPrivateHost(host: string): boolean {
  const h = host.replace(/^\./, "").toLowerCase();
  return /^[\d.]+$/.test(h) || h.includes(":") || h.startsWith("[") || h === "localhost" || /\.(localhost|local|internal)$/.test(h);
}

/** The badge of a sensitive site, or undefined for an ordinary one. */
export function sensitiveKind(site: string): SiteKind | undefined {
  if (SENSITIVE[site]) return SENSITIVE[site];
  return /(^|[.-])bank|bank\./.test(site) ? "bank" : undefined;
}

/**
 * List the browser profiles that have a cookie database, from each browser's Local State.
 *
 * Args:
 *   home: The home folder.
 *
 * Returns:
 *   The profiles, browser by browser, the most recently used profile first.
 */
export function listSources(home: string): CookieSource[] {
  const sources: CookieSource[] = [];
  for (const browser of BROWSERS) {
    const root = join(home, "Library", "Application Support", ...browser.dir);
    let cache: Record<string, { name?: unknown; active_time?: unknown }> = {};
    try {
      const state = JSON.parse(readFileSync(join(root, "Local State"), "utf8")) as { profile?: { info_cache?: typeof cache } };
      cache = state.profile?.info_cache ?? {};
    } catch {
      // A browser without Local State still has its Default profile.
      cache = { Default: {} };
    }
    const dirs = Object.keys(cache)
      .filter((dir) => PROFILE_DIR.test(dir))
      .sort((a, b) => Number(cache[b].active_time ?? 0) - Number(cache[a].active_time ?? 0));
    for (const dir of dirs) {
      const cookies = cookiePath(join(root, dir));
      if (!cookies) continue;
      const name = cache[dir].name;
      sources.push({ id: `${browser.id}:${dir}`, browser, profileName: typeof name === "string" && name ? name : dir, cookies });
    }
  }
  return sources;
}

/** The cookie database of a profile folder, or null. Chrome 96 moved it into Network/. */
function cookiePath(profile: string): string | null {
  for (const path of [join(profile, "Network", "Cookies"), join(profile, "Cookies")]) {
    if (existsSync(path)) return path;
  }
  return null;
}

/**
 * Read a cookie database from a temporary copy: the browser holds the live file open and locked.
 *
 * Args:
 *   source: The Cookies database path.
 *   read: Reads what it needs from the open copy.
 *
 * Returns:
 *   What `read` returns.
 *
 * Raises:
 *   ImportError: "nostore", "eperm" or "locked" when the file cannot be read.
 */
function withCopy<T>(source: string, read: (db: DatabaseSync) => T): T {
  const dir = mkdtempSync(join(tmpdir(), "skynet-chrome-cookies-"));
  try {
    const copy = join(dir, "Cookies");
    copyFileSync(source, copy);
    // Recent writes may still sit in the write-ahead log.
    for (const suffix of ["-wal", "-journal"]) {
      if (existsSync(source + suffix)) copyFileSync(source + suffix, copy + suffix);
    }
    const db = new DatabaseSync(copy);
    try {
      return read(db);
    } finally {
      db.close();
    }
  } catch (err) {
    throw err instanceof ImportError ? err : new ImportError(readErrorCode(err));
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

/** Map a file or SQLite failure to the message that the web app shows. */
function readErrorCode(err: unknown): ImportErrorCode {
  const code = (err as { code?: unknown }).code;
  if (code === "ENOENT") return "nostore";
  if (code === "EPERM" || code === "EACCES") return "eperm";
  if (code === "EBUSY" || /locked|busy/i.test((err as Error).message ?? "")) return "locked";
  return "failed";
}

/**
 * List the sites that have live cookies in a profile. It decrypts nothing.
 *
 * Args:
 *   source: The profile from {@link listSources}.
 *   now: Unix seconds; expired cookies do not count.
 *
 * Returns:
 *   The public sites with their counts, latest access and badge, sorted by name.
 */
export function listSites(source: CookieSource, now = Date.now() / 1000): ImportSite[] {
  const rows = withCopy(source.cookies, (db) => {
    const access = columnsOf(db).has("last_access_utc") ? "last_access_utc / 1000000" : "0";
    return db
      .prepare(`SELECT host_key AS host, COUNT(*) AS n, MAX(${access}) AS access FROM cookies WHERE ${unpartitioned(db)} AND (has_expires = 0 OR expires_utc / 1000000 > ?) GROUP BY host_key`)
      .all(now + EPOCH_DELTA_S) as { host: string; n: number; access: number }[];
  });
  const sites = new Map<string, ImportSite>();
  for (const { host, n, access } of rows) {
    if (isPrivateHost(host)) continue;
    const site = siteOf(host);
    if (!site) continue;
    const last = Number(access) > 0 ? Number(access) - EPOCH_DELTA_S : 0;
    const entry = sites.get(site) ?? { site, count: 0, lastAccess: 0, kind: sensitiveKind(site) };
    entry.count += Number(n);
    entry.lastAccess = Math.max(entry.lastAccess, last);
    sites.set(site, entry);
  }
  return [...sites.values()].sort((a, b) => a.site.localeCompare(b.site));
}

/**
 * Order the site list: sensitive sites first; in each group the current site, then the latest access, then the name.
 *
 * Args:
 *   sites: The sites from {@link listSites}.
 *   current: The site of the page that shows now, or null.
 *
 * Returns:
 *   A new, ordered list.
 */
export function orderSites(sites: readonly ImportSite[], current: string | null): ImportSite[] {
  const rank = (s: ImportSite) => [s.kind ? 0 : 1, s.site === current ? 0 : 1, -s.lastAccess] as const;
  return [...sites].sort((a, b) => {
    const [x, y] = [rank(a), rank(b)];
    return x[0] - y[0] || x[1] - y[1] || x[2] - y[2] || a.site.localeCompare(b.site);
  });
}

/** Derive the macOS cookie key from the browser's "Safe Storage" keychain password. */
export function chromeKey(password: string): Buffer {
  return pbkdf2Sync(password, "saltysalt", 1003, 16, "sha1");
}

/**
 * Decrypt one cookie value.
 *
 * Args:
 *   row: The cookie row.
 *   key: The key from {@link chromeKey}.
 *   hashed: True when the database version is 24 or later: the plain text starts with SHA-256(host_key).
 *
 * Returns:
 *   The value, or null when it is not a v10 value that the key opens.
 */
function decrypt(row: CookieRow, key: Buffer, hashed: boolean): string | null {
  const data = Buffer.from(row.encrypted_value);
  if (data.length === 0) return row.value;
  if (data.subarray(0, 3).toString("latin1") !== "v10") return null;
  try {
    const decipher = createDecipheriv("aes-128-cbc", key, Buffer.alloc(16, " "));
    let plain = Buffer.concat([decipher.update(data.subarray(3)), decipher.final()]);
    if (hashed) {
      const digest = createHash("sha256").update(row.host_key).digest();
      if (plain.length < 32 || !plain.subarray(0, 32).equals(digest)) return null;
      plain = plain.subarray(32);
    }
    return plain.toString("utf8");
  } catch {
    return null;
  }
}

/**
 * Turn a cookie row and its plain value into Electron cookie details.
 *
 * Args:
 *   row: The cookie row.
 *   value: The plain value.
 *   now: Unix seconds. Every cookie expires at most {@link MAX_COOKIE_AGE_S} later, and a
 *     session cookie gets that expiry too, so the user stays signed in after a restart.
 *
 * Returns:
 *   The details for `session.cookies.set`.
 */
export function toDetails(row: CookieRow, value: string, now: number): CookieDetails {
  const host = row.host_key.replace(/^\./, "");
  const secure = row.is_secure === 1;
  const cap = now + MAX_COOKIE_AGE_S;
  const expires = row.has_expires === 1 && row.expires_s > 0 ? row.expires_s - EPOCH_DELTA_S : cap;
  const details: CookieDetails = {
    url: `${secure ? "https" : "http"}://${host}${row.path || "/"}`,
    name: row.name,
    value,
    path: row.path || "/",
    secure,
    httpOnly: row.is_httponly === 1,
    sameSite: SAME_SITE[row.samesite] ?? "unspecified",
    expirationDate: Math.min(expires, cap),
  };
  // A host-only cookie has no domain attribute; Chrome marks a domain cookie with a leading dot.
  if (row.host_key.startsWith(".")) details.domain = row.host_key;
  return details;
}

/** What an import did, in counts and site names only. */
export interface ImportResult {
  imported: number;
  /** The sites that got at least one cookie. */
  sites: string[];
  /** The sites where at least one cookie did not import. */
  failedSites: string[];
}

/**
 * Copy the cookies of the given sites from one profile.
 *
 * Args:
 *   options.source: The profile from {@link listSources}.
 *   options.sites: The sites that the user picked.
 *   options.password: Reads the browser's "Safe Storage" password. macOS asks the user first.
 *   options.setCookie: Stores one cookie in the target session.
 *   options.now: Unix seconds.
 *
 * Returns:
 *   The counts and site names. It never returns a value.
 */
export async function importCookies(options: {
  source: CookieSource;
  sites: readonly string[];
  password: () => Promise<string>;
  setCookie: (details: CookieDetails) => Promise<void>;
  now?: number;
}): Promise<ImportResult> {
  const now = options.now ?? Date.now() / 1000;
  const wanted = new Set(options.sites.map((s) => s.toLowerCase()));
  const result: ImportResult = { imported: 0, sites: [], failedSites: [] };
  if (wanted.size === 0) return result;
  const { rows, hashed } = withCopy(options.source.cookies, (db) => {
    const meta = db.prepare("SELECT value FROM meta WHERE key = 'version'").get() as { value: string } | undefined;
    const all = db.prepare(`SELECT host_key, name, value, encrypted_value, path, expires_utc / 1000000 AS expires_s, is_secure, is_httponly, samesite, has_expires FROM cookies WHERE ${unpartitioned(db)}`).all() as unknown as CookieRow[];
    return { rows: all.filter((row) => !isPrivateHost(row.host_key) && wanted.has(siteOf(row.host_key))), hashed: Number(meta?.value ?? 0) >= 24 };
  });
  const live = rows.filter((row) => row.has_expires !== 1 || row.expires_s - EPOCH_DELTA_S > now);
  if (live.length === 0) return result;
  const key = chromeKey(await options.password());
  const ok = new Set<string>();
  const failed = new Set<string>();
  let locked = 0;
  for (const row of live) {
    const site = siteOf(row.host_key);
    const value = decrypt(row, key, hashed);
    try {
      if (value === null) {
        locked += 1;
        throw new Error("undecryptable");
      }
      await options.setCookie(toDetails(row, value, now));
      result.imported += 1;
      ok.add(site);
    } catch {
      failed.add(site);
    }
  }
  // A wrong key opens nothing: that is a keychain failure, not an empty profile.
  if (locked === live.length) throw new ImportError("keychain");
  result.sites = [...ok].sort();
  result.failedSites = [...failed].sort();
  return result;
}

/** Single-use, short-lived tickets: an import runs only on sites that a consented listing showed. */
export class TicketBook {
  private readonly tickets = new Map<string, { sourceId: string; sites: Set<string>; profile: string; expires: number }>();

  constructor(private readonly clock: () => number = Date.now) {}

  /** Issue a ticket for one source, the sites that the list showed, and the profile that gets them. */
  issue(sourceId: string, sites: readonly string[], profile = "default"): string {
    const ticket = randomUUID();
    this.tickets.set(ticket, { sourceId, sites: new Set(sites), profile, expires: this.clock() + TICKET_MS });
    return ticket;
  }

  /** Use up a ticket. Returns null when it is unknown, used or older than 5 minutes. */
  take(ticket: string): { sourceId: string; sites: Set<string>; profile: string } | null {
    const entry = this.tickets.get(ticket);
    this.tickets.delete(ticket);
    for (const [id, t] of this.tickets) if (t.expires <= this.clock()) this.tickets.delete(id);
    if (!entry || entry.expires <= this.clock()) return null;
    return { sourceId: entry.sourceId, sites: entry.sites, profile: entry.profile };
  }
}

/** One imported site that the manage screen lists. */
export interface ImportRecord {
  site: string;
  /** Unix milliseconds. */
  importedAt: number;
  /** The built-in browser's profile that has the cookies. Records of the default profile have none. */
  profile?: string;
}

const recordKey = (record: { site: string; profile?: string }) => `${record.profile ?? "default"}/${record.site}`;

/** Read the imported-site records. A missing or broken file is an empty list. */
export function readRecords(file: string): ImportRecord[] {
  try {
    const raw = JSON.parse(readFileSync(file, "utf8")) as unknown;
    if (!Array.isArray(raw)) return [];
    return raw.filter((r): r is ImportRecord => typeof r?.site === "string" && typeof r?.importedAt === "number");
  } catch {
    return [];
  }
}

/** Add or refresh records for imported sites, and return the new list. */
export function addRecords(file: string, sites: readonly string[], now = Date.now(), profile = "default"): ImportRecord[] {
  const bySite = new Map(readRecords(file).map((r) => [recordKey(r), r]));
  for (const site of sites) {
    const record = { site, importedAt: now, ...(profile !== "default" && { profile }) };
    bySite.set(recordKey(record), record);
  }
  const list = [...bySite.values()].sort((a, b) => a.site.localeCompare(b.site));
  writeFileSync(file, `${JSON.stringify(list, null, 2)}\n`);
  return list;
}

/** Remove records, or all of them when `sites` is null, and return what is left. */
export function removeRecords(file: string, sites: readonly string[] | null, profile?: string): ImportRecord[] {
  const drop = sites ? new Set(sites) : null;
  const list = readRecords(file).filter((r) => (profile !== undefined && (r.profile ?? "default") !== profile) || (drop !== null && !drop.has(r.site)));
  writeFileSync(file, `${JSON.stringify(list, null, 2)}\n`);
  return list;
}

/** The first-run card's state: "pending" until the user imports or opts out. */
export interface PromptState {
  state: "pending" | "dismissed" | "done";
  snoozes: number;
  /** Unix milliseconds: the card stays hidden until then. */
  until: number;
  /** The profile id of the last import, preselected next time. */
  lastSource?: string;
}

const DAY_MS = 24 * 60 * 60 * 1000;
/** "Not now" hides the card for 1, then 3, then 5 days; the next "Not now" opts out. */
const SNOOZE_DAYS = [1, 3, 5];

/** Read the prompt state. A missing or broken file means "pending". */
export function readPrompt(file: string): PromptState {
  try {
    const raw = JSON.parse(readFileSync(file, "utf8")) as Partial<PromptState>;
    const state = raw.state === "dismissed" || raw.state === "done" ? raw.state : "pending";
    return { state, snoozes: Number(raw.snoozes) || 0, until: Number(raw.until) || 0, lastSource: typeof raw.lastSource === "string" ? raw.lastSource : undefined };
  } catch {
    return { state: "pending", snoozes: 0, until: 0 };
  }
}

/** True when the first-run card may show now. */
export function promptVisible(prompt: PromptState, now = Date.now()): boolean {
  return prompt.state === "pending" && now >= prompt.until;
}

/**
 * Apply the user's answer to the first-run card and save it.
 *
 * Args:
 *   file: The prompt file.
 *   action: "snooze" (Not now, Esc), "dismiss" (Don't show again), or "done" (an import worked).
 *   now: Unix milliseconds.
 *   lastSource: The profile of a finished import.
 *
 * Returns:
 *   The new state.
 */
export function updatePrompt(file: string, action: "snooze" | "dismiss" | "done", now = Date.now(), lastSource?: string): PromptState {
  const prompt = readPrompt(file);
  if (action === "done") {
    prompt.state = "done";
    if (lastSource) prompt.lastSource = lastSource;
  } else if (action === "dismiss") {
    prompt.state = "dismissed";
  } else if (prompt.state === "pending") {
    if (prompt.snoozes >= SNOOZE_DAYS.length) prompt.state = "dismissed";
    else prompt.until = now + SNOOZE_DAYS[prompt.snoozes] * DAY_MS;
    prompt.snoozes += 1;
  }
  writeFileSync(file, `${JSON.stringify(prompt, null, 2)}\n`);
  return prompt;
}
