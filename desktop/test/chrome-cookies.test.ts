import { createCipheriv, createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  addRecords,
  chromeKey,
  type CookieDetails,
  type CookieSource,
  ImportError,
  importCookies,
  isPrivateHost,
  listSites,
  listSources,
  MAX_COOKIE_AGE_S,
  orderSites,
  promptVisible,
  readPrompt,
  readRecords,
  removeRecords,
  sensitiveKind,
  siteOf,
  TicketBook,
  updatePrompt,
} from "../src/main/chrome-cookies";

// Every test builds fake browser profiles under a temp HOME with a fake password.
// No test reads a real profile or the keychain.
const FAKE_PASSWORD = "fake-safe-storage-password";
const EPOCH = 11_644_473_600;
const NOW = Date.UTC(2030, 0, 1) / 1000;
// Browser time: microseconds since 1601.
const chromeTime = (unix: number) => (unix + EPOCH) * 1e6;
const FUTURE = chromeTime(Date.UTC(2100, 0, 1) / 1000);
const SOON = chromeTime(NOW + 3600);
const PAST = chromeTime(Date.UTC(2001, 0, 1) / 1000);

let home = "";

beforeEach(() => {
  home = fs.mkdtempSync(path.join(os.tmpdir(), "chrome-cookies-test-"));
});

afterEach(() => {
  fs.rmSync(home, { recursive: true, force: true });
});

function encrypt(host: string, value: string, version: number): Buffer {
  const plain = Buffer.from(value, "utf8");
  const body = version >= 24 ? Buffer.concat([createHash("sha256").update(host).digest(), plain]) : plain;
  const cipher = createCipheriv("aes-128-cbc", chromeKey(FAKE_PASSWORD), Buffer.alloc(16, " "));
  return Buffer.concat([Buffer.from("v10"), cipher.update(body), cipher.final()]);
}

type Row = { host: string; name: string; value: string; path?: string; secure?: number; httpOnly?: number; sameSite?: number; expires?: number; access?: number; partition?: string };

function makeProfile(rows: Row[], options: { version?: number; browser?: string[]; profile?: string; network?: boolean; partitions?: boolean } = {}): string {
  const version = options.version ?? 24;
  const folder = path.join(home, "Library", "Application Support", ...(options.browser ?? ["Google", "Chrome"]), options.profile ?? "Default", ...(options.network === false ? [] : ["Network"]));
  fs.mkdirSync(folder, { recursive: true });
  const file = path.join(folder, "Cookies");
  const db = new DatabaseSync(file);
  db.exec("CREATE TABLE meta (key TEXT, value TEXT)");
  db.exec(
    "CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, path TEXT, expires_utc INTEGER, is_secure INTEGER, is_httponly INTEGER, samesite INTEGER, has_expires INTEGER, last_access_utc INTEGER)",
  );
  if (options.partitions) db.exec("ALTER TABLE cookies ADD COLUMN top_frame_site_key TEXT NOT NULL DEFAULT ''");
  db.prepare("INSERT INTO meta VALUES ('version', ?)").run(String(version));
  const insert = db.prepare("INSERT INTO cookies (host_key, name, value, encrypted_value, path, expires_utc, is_secure, is_httponly, samesite, has_expires, last_access_utc) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)");
  for (const row of rows) {
    insert.run(row.host, row.name, encrypt(row.host, row.value, version), row.path ?? "/", row.expires ?? 0, row.secure ?? 1, row.httpOnly ?? 0, row.sameSite ?? -1, row.expires ? 1 : 0, row.access ? chromeTime(row.access) : 0);
  }
  for (const row of rows) if (row.partition) db.prepare("UPDATE cookies SET top_frame_site_key = ? WHERE name = ?").run(row.partition, row.name);
  db.close();
  return file;
}

function localState(browser: string[], cache: Record<string, { name: string; active_time?: number }>): void {
  const root = path.join(home, "Library", "Application Support", ...browser);
  fs.mkdirSync(root, { recursive: true });
  fs.writeFileSync(path.join(root, "Local State"), JSON.stringify({ profile: { info_cache: cache } }));
}

const chrome = (): CookieSource => listSources(home)[0];

describe("sites", () => {
  it("groups hosts by registrable domain", () => {
    expect(siteOf(".www.example.com")).toBe("example.com");
    expect(siteOf("a.b.example.co.uk")).toBe("example.co.uk");
    expect(siteOf("mail.example.de")).toBe("example.de");
    expect(siteOf("WWW.Example.COM.")).toBe("example.com");
    expect(siteOf("shop.example.or.jp")).toBe("example.or.jp");
  });

  it("keeps sites of different owners apart under a shared suffix", () => {
    expect(siteOf(".alice.github.io")).toBe("alice.github.io");
    expect(siteOf("x.bob.github.io")).toBe("bob.github.io");
    expect(siteOf("app.vercel.app")).toBe("app.vercel.app");
    expect(siteOf("github.io")).toBe("github.io");
  });

  it("gives a host with no registrable domain back as it is", () => {
    for (const host of ["10.0.0.1", "localhost", "[::1]", "other.test"]) expect(siteOf(host)).toBe(host);
  });

  it("knows private hosts and sensitive sites", () => {
    for (const host of ["localhost", "10.0.0.1", "[::1]", "printer.local", "app.corp.internal", "x.localhost"]) expect(isPrivateHost(host)).toBe(true);
    expect(isPrivateHost(".example.com")).toBe(false);
    expect(sensitiveKind("paypal.com")).toBe("bank");
    expect(sensitiveKind("mybank.com")).toBe("bank");
    expect(sensitiveKind("gmail.com")).toBe("email");
    expect(sensitiveKind("google.com")).toBe("signin");
    expect(sensitiveKind("example.com")).toBeUndefined();
  });
});

describe("listSources", () => {
  it("finds no profile in an empty home", () => {
    expect(listSources(home)).toEqual([]);
  });

  it("reads profiles from Local State for each browser, the latest first", () => {
    localState(["Google", "Chrome"], { Default: { name: "Personal", active_time: 1 }, "Profile 2": { name: "Work", active_time: 5 }, "System Profile": { name: "x" } });
    makeProfile([], { profile: "Default" });
    makeProfile([], { profile: "Profile 2" });
    makeProfile([], { profile: "System Profile" });
    makeProfile([], { browser: ["BraveSoftware", "Brave-Browser"], network: false });
    expect(listSources(home).map((s) => [s.id, s.browser.name, s.profileName])).toEqual([
      ["chrome:Profile 2", "Chrome", "Work"],
      ["chrome:Default", "Chrome", "Personal"],
      ["brave:Default", "Brave", "Default"],
    ]);
  });
});

describe("listSites", () => {
  it("counts live cookies per public site, without a password", () => {
    makeProfile([
      { host: ".example.com", name: "a", value: "1", access: NOW - 10 },
      { host: "www.example.com", name: "b", value: "2", expires: FUTURE, access: NOW - 5 },
      { host: ".example.com", name: "old", value: "3", expires: PAST },
      { host: ".paypal.com", name: "c", value: "4" },
      { host: "localhost", name: "d", value: "5" },
      { host: "192.168.1.1", name: "e", value: "6" },
      { host: "nas.local", name: "f", value: "7" },
    ]);
    expect(listSites(chrome(), NOW)).toEqual([
      { site: "example.com", count: 2, lastAccess: NOW - 5, kind: undefined },
      { site: "paypal.com", count: 1, lastAccess: 0, kind: "bank" },
    ]);
  });

  it("orders sensitive sites first, then the current site, the latest access and the name", () => {
    const s = (site: string, lastAccess: number, kind?: "bank" | "email") => ({ site, count: 1, lastAccess, kind });
    const sites = [s("b.com", 1), s("a.com", 1), s("new.com", 9), s("here.com", 0), s("gmail.com", 1, "email"), s("paypal.com", 5, "bank")];
    expect(orderSites(sites, "here.com").map((x) => x.site)).toEqual(["paypal.com", "gmail.com", "here.com", "new.com", "a.com", "b.com"]);
  });

  it("reports a missing database as an import error", () => {
    const file = makeProfile([]);
    const source = chrome();
    fs.rmSync(file);
    let error: unknown = null;
    try {
      listSites(source);
    } catch (err) {
      error = err;
    }
    expect(error).toBeInstanceOf(ImportError);
    expect((error as ImportError).code).toBe("nostore");
  });
});

describe("importCookies", () => {
  it("imports only the ticked sites, maps the fields and caps the expiry at 30 days", async () => {
    makeProfile([
      { host: ".example.com", name: "sid", value: "secret-1", path: "/app", httpOnly: 1, sameSite: 1, expires: FUTURE },
      { host: "www.example.com", name: "host_only", value: "secret-2", secure: 0, sameSite: 2 },
      { host: ".example.com", name: "short", value: "secret-3", expires: SOON },
      { host: ".other.test", name: "skip", value: "secret-4" },
    ]);
    const set: CookieDetails[] = [];
    const password = vi.fn(async () => FAKE_PASSWORD);
    const result = await importCookies({ source: chrome(), sites: ["example.com"], password, setCookie: async (d) => void set.push(d), now: NOW });
    expect(result).toEqual({ imported: 3, sites: ["example.com"], failedSites: [] });
    expect(password).toHaveBeenCalledTimes(1);
    expect(set[0]).toMatchObject({ url: "https://example.com/app", name: "sid", value: "secret-1", domain: ".example.com", path: "/app", secure: true, httpOnly: true, sameSite: "lax", expirationDate: NOW + MAX_COOKIE_AGE_S });
    expect(set[1]).toMatchObject({ url: "http://www.example.com/", name: "host_only", secure: false, sameSite: "strict", expirationDate: NOW + MAX_COOKIE_AGE_S });
    expect(set[1].domain).toBeUndefined();
    expect(set[2].expirationDate).toBeCloseTo(NOW + 3600, 0);
  });

  it("leaves out cookies that belong to one top-level site only, and expired ones", async () => {
    makeProfile(
      [
        { host: ".example.com", name: "normal", value: "secret-1" },
        { host: ".example.com", name: "embedded", value: "secret-2", partition: "https://shop.test" },
        { host: ".example.com", name: "old", value: "secret-3", expires: PAST },
        { host: ".embed.com", name: "only", value: "secret-4", partition: "https://shop.test" },
      ],
      { partitions: true },
    );
    expect(listSites(chrome(), NOW).map((s) => [s.site, s.count])).toEqual([["example.com", 1]]);
    const set: CookieDetails[] = [];
    const result = await importCookies({ source: chrome(), sites: ["example.com", "embed.com"], password: async () => FAKE_PASSWORD, setCookie: async (d) => void set.push(d), now: NOW });
    expect(set.map((d) => d.name)).toEqual(["normal"]);
    expect(result.imported).toBe(1);
  });

  it("decrypts values from a database older than version 24", async () => {
    makeProfile([{ host: ".example.com", name: "a", value: "plain-old" }], { version: 20 });
    const set: CookieDetails[] = [];
    await importCookies({ source: chrome(), sites: ["example.com"], password: async () => FAKE_PASSWORD, setCookie: async (d) => void set.push(d), now: NOW });
    expect(set.map((d) => d.value)).toEqual(["plain-old"]);
  });

  it("asks for no password when no site is ticked or every cookie expired", async () => {
    makeProfile([{ host: ".example.com", name: "old", value: "1", expires: PAST }]);
    const password = vi.fn(async () => FAKE_PASSWORD);
    const empty = { imported: 0, sites: [], failedSites: [] };
    expect(await importCookies({ source: chrome(), sites: [], password, setCookie: async () => {}, now: NOW })).toEqual(empty);
    expect(await importCookies({ source: chrome(), sites: ["example.com"], password, setCookie: async () => {}, now: NOW })).toEqual(empty);
    expect(password).not.toHaveBeenCalled();
  });

  it("treats a key that opens nothing as a keychain failure, and a refused cookie as a partial import", async () => {
    makeProfile([
      { host: ".example.com", name: "a", value: "1" },
      { host: ".other.test", name: "b", value: "2" },
    ]);
    await expect(importCookies({ source: chrome(), sites: ["example.com"], password: async () => "wrong", setCookie: async () => {}, now: NOW })).rejects.toMatchObject({ code: "keychain" });
    const partial = await importCookies({
      source: chrome(),
      sites: ["example.com", "other.test"],
      password: async () => FAKE_PASSWORD,
      setCookie: async (d) => {
        if (d.name === "b") throw new Error("refused");
      },
      now: NOW,
    });
    expect(partial).toEqual({ imported: 1, sites: ["example.com"], failedSites: ["other.test"] });
  });

  it("deletes its temporary copy of the database", async () => {
    makeProfile([{ host: ".example.com", name: "a", value: "1" }]);
    const count = () => fs.readdirSync(os.tmpdir()).filter((n) => n.startsWith("skynet-chrome-cookies-")).length;
    const before = count();
    await importCookies({ source: chrome(), sites: ["example.com"], password: async () => FAKE_PASSWORD, setCookie: async () => {}, now: NOW });
    listSites(chrome(), NOW);
    expect(count()).toBe(before);
  });
});

describe("tickets", () => {
  it("are single use and last 5 minutes", () => {
    let now = 0;
    const book = new TicketBook(() => now);
    const a = book.issue("chrome:Default", ["example.com"]);
    expect(book.take(a)).toEqual({ sourceId: "chrome:Default", sites: new Set(["example.com"]), profile: "default" });
    expect(book.take(a)).toBeNull();
    const work = book.issue("chrome:Default", [], "work");
    expect(book.take(work)?.profile).toBe("work");
    const b = book.issue("chrome:Default", []);
    now = 5 * 60 * 1000;
    expect(book.take(b)).toBeNull();
    expect(book.take("made-up")).toBeNull();
  });
});

describe("records and the first-run prompt", () => {
  it("adds, refreshes and removes imported sites", () => {
    const file = path.join(home, "browser-import-sites.json");
    expect(readRecords(file)).toEqual([]);
    addRecords(file, ["b.com", "a.com"], 1);
    expect(addRecords(file, ["a.com"], 2)).toEqual([
      { site: "a.com", importedAt: 2 },
      { site: "b.com", importedAt: 1 },
    ]);
    expect(removeRecords(file, ["a.com"])).toEqual([{ site: "b.com", importedAt: 1 }]);
    expect(removeRecords(file, null)).toEqual([]);
  });

  it("keeps the same site apart in two browser profiles", () => {
    const file = path.join(home, "browser-import-sites.json");
    addRecords(file, ["a.com"], 1);
    expect(addRecords(file, ["a.com"], 2, "work")).toHaveLength(2);
    expect(removeRecords(file, ["a.com"], "work")).toEqual([{ site: "a.com", importedAt: 1 }]);
  });

  it("snoozes 1, 3 and 5 days, then opts out", () => {
    const file = path.join(home, "browser-import-prompt.json");
    const day = 24 * 60 * 60 * 1000;
    expect(promptVisible(readPrompt(file), 0)).toBe(true);
    let p = updatePrompt(file, "snooze", 0);
    expect(promptVisible(p, day - 1)).toBe(false);
    expect(promptVisible(p, day)).toBe(true);
    p = updatePrompt(file, "snooze", day);
    expect(p.until).toBe(4 * day);
    p = updatePrompt(file, "snooze", 4 * day);
    expect(p.until).toBe(9 * day);
    p = updatePrompt(file, "snooze", 9 * day);
    expect(p.state).toBe("dismissed");
    expect(promptVisible(p, 100 * day)).toBe(false);
  });

  it("stops after an opt-out or an import, and keeps the last profile", () => {
    const file = path.join(home, "browser-import-prompt.json");
    expect(updatePrompt(file, "dismiss").state).toBe("dismissed");
    fs.rmSync(file);
    const done = updatePrompt(file, "done", 0, "edge:Default");
    expect(done).toMatchObject({ state: "done", lastSource: "edge:Default" });
    expect(promptVisible(readPrompt(file))).toBe(false);
  });
});
