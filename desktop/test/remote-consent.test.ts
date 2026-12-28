import fs from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import os from "node:os";
import path from "node:path";
import type { MessageBoxOptions } from "electron";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type ConsentDeps, consentText, createConsent, type Language, parseChange, proveChange, readRemoteControl, type RemoteChange, visible } from "../src/main/remote-consent";
import { loadOrCreateSecrets, SECRETS_FILE, type SecretsCipher, STACK_SECRETS_FILE, WEB_SECRETS_FILE, writeStackSecrets } from "../src/main/secrets";
import { buildChildEnv } from "../src/main/shell-env";

// Test keys. No install uses them.
const TEST_SECRET = "ab".repeat(32);
const TEST_AUTH_SECRET = "test-auth-secret";
const CHALLENGE = Buffer.from(Array.from({ length: 32 }, (_, i) => i));

const change = (action: string, fields: Record<string, string>): RemoteChange => ({
  id: "change-1",
  action,
  fields: Object.entries(fields).map(([name, value]) => ({ name, value })),
  challenge: CHALLENGE,
  expiresAt: 1_800_000_000,
});
const PHONE = { phone_id: "p1", name: "My iPhone", digits: "123456" };

/** What the backend answers for a change. */
const wire = (of: RemoteChange) => ({
  id: of.id,
  action: of.action,
  fields: of.fields,
  challenge: of.challenge.toString("base64"),
  expires_at: of.expiresAt,
});

describe("proveChange", () => {
  it("gives the same proof as the backend for its fixed examples", () => {
    // test_the_exact_bytes_of_a_proof in backend/core/local/tests/test_remote_policy.py.
    expect(proveChange(TEST_SECRET, change("raise_mode", { mode: "auto" }))).toBe(
      "28a688d7fad96ed2030f633d3022b95f7e062162fa8166c06356796b9d919f23",
    );
    // A name that is not ASCII: the length counts bytes, not characters.
    expect(proveChange(TEST_SECRET, change("allow_phone", { phone_id: "phone-1", name: "\u05d8\u05dc\u05e4\u05d5\u05df", digits: "000042" }))).toBe(
      "dcccb2c8a646bfaa979a7d3bcc945d60ee38e4a8549f8d3b2906c9e4f6f30383",
    );
  });

  it("gives another proof when one value moves to another field", () => {
    const first = change("add_folder", { kind: "folder", path: "/a" });
    const second = change("add_folder", { kind: "folde", path: "r/a" });
    expect(proveChange(TEST_SECRET, first)).not.toBe(proveChange(TEST_SECRET, second));
  });
});

describe("parseChange", () => {
  it("reads each known change", () => {
    for (const known of [change("raise_mode", { mode: "auto" }), change("allow_phone", PHONE)]) {
      expect(parseChange(JSON.parse(JSON.stringify(wire(known))), "change-1")).toEqual(known);
    }
  });

  it("refuses an unknown action, an unknown, missing or moved field, and another change", () => {
    const good = wire(change("add_folder", { kind: "folder", path: "/a" }));
    const bad: unknown[] = [
      null,
      "text",
      { ...good, id: "change-2" },
      { ...good, action: "delete_all" },
      { ...good, action: "toString" },
      { ...good, fields: [...good.fields, { name: "extra", value: "x" }] },
      { ...good, fields: good.fields.slice(1) },
      { ...good, fields: [...good.fields].reverse() },
      { ...good, fields: [{ name: "kind", value: 1 }, good.fields[1]] },
      { ...good, fields: [null, good.fields[1]] },
      wire(change("allow_phone", { ...PHONE, device_public_key: "AAA=" })),
      { ...good, challenge: "AAAA" },
      { ...good, expires_at: "1800000000" },
    ];
    expect(parseChange(good, "change-1")).not.toBeNull();
    for (const raw of bad) expect(parseChange(raw, "change-1")).toBeNull();
  });
});

describe("consentText", () => {
  const all = (language: Language) => [
    ...["enabled", "all_chats", "full_access", "terminal", "files", "git", "route", "session_approval"].map((name) =>
      consentText(change("turn_on", { switch: name }), language),
    ),
    ...["auto_accept_edits", "auto"].map((mode) => consentText(change("raise_mode", { mode }), language)),
    consentText(change("allow_chat", { chat_id: "c", title: "T" }), language),
    ...["folder", "clones"].map((kind) => consentText(change("add_folder", { kind, path: "/a" }), language)),
    consentText(change("allow_phone", PHONE), language),
  ];

  it("shows the text of each mode and of the main switch", () => {
    const detail = (of: RemoteChange) => consentText(of, "en")?.detail;
    expect(detail(change("turn_on", { switch: "enabled" }))).toBe(
      "A paired phone can approve commands, so it can run code on this computer. Pair only your own phone.",
    );
    expect(detail(change("raise_mode", { mode: "auto_accept_edits" }))).toBe("A paired phone can then change files on this computer with no question.");
    expect(detail(change("raise_mode", { mode: "auto" }))).toBe(
      "A paired phone can then change files and run most commands on this computer with no question.",
    );
    expect(detail(change("turn_on", { switch: "full_access" }))).toBe("A paired phone can then run any command on this computer with no question.");
    expect(detail(change("turn_on", { switch: "session_approval" }))).toBe(
      "A paired phone can then allow an agent to run every command without a question, until its session ends.",
    );
  });

  it("has its own text for each change, in both languages", () => {
    for (const language of ["en", "he"] as const) {
      const texts = all(language);
      expect(texts).not.toContain(null);
      expect(new Set(texts.map((text) => text?.message + (text?.detail ?? ""))).size).toBe(texts.length);
    }
    // Each line of a Hebrew dialog starts with a Hebrew letter or an isolated value, so the system lays it out from the right.
    for (const text of all("he")) {
      for (const line of `${text?.message}\n${text?.detail}`.split("\n").filter(Boolean)) expect(line).toMatch(/^[\u05d0-\u05ea\u2066\u2068]/);
    }
  });

  it("refuses a value that no dialog knows", () => {
    for (const unknown of [
      change("turn_on", { switch: "everything" }),
      change("turn_on", { switch: "constructor" }),
      change("raise_mode", { mode: "full_access" }),
      change("raise_mode", { mode: "supervised" }),
      change("add_folder", { kind: "disk", path: "/" }),
      change("add_folder", { kind: "folder", path: "" }),
      change("allow_phone", { ...PHONE, digits: "12345" }),
      change("allow_phone", { ...PHONE, name: " " }),
    ]) {
      expect(consentText(unknown, "en")).toBeNull();
    }
  });

  it("shows the name and the digits of a phone, and the whole path of a folder", () => {
    const phone = consentText(change("allow_phone", PHONE), "he")?.detail;
    expect(phone).toContain("\u2068My iPhone\u2069");
    expect(phone).toContain("\u2066123456\u2069");
    const long = `/${"a".repeat(2000)}`;
    expect(consentText(change("add_folder", { kind: "folder", path: long }), "en")?.detail).toContain(long);
  });

  it("makes control and direction characters visible", () => {
    expect(visible("a\nb\u202ec\u2069d\u200be\u3164f\u2028")).toBe("a<U+000A>b<U+202E>c<U+2069>d<U+200B>e<U+3164>f<U+2028>");
    expect(visible("הטלפון של Dana ❤️ 📱")).toBe("הטלפון של Dana ❤️ 📱");
    const detail = consentText(change("allow_chat", { chat_id: "c", title: "x\u2069\n\nAllowed" }), "en")?.detail as string;
    expect(detail.split("\n\n")).toEqual(["\u2068x<U+2069><U+000A><U+000A>Allowed\u2069", "A paired phone can then read this chat and send messages in it."]);
  });

  it("names private networks only on Windows", () => {
    const route = change("turn_on", { switch: "route" });
    expect(consentText(route, "en", "win32")?.detail).toContain("private networks only");
    expect(consentText(route, "en", "darwin")?.detail).not.toContain("private networks");
  });
});

describe("createConsent", () => {
  let server: http.Server;
  let requests: { method: string; url: string; authorization: string; body: string }[];
  let waiting: RemoteChange | null;
  let confirmStatus: number;
  let confirmCode: string;
  let raw: ((of: RemoteChange) => unknown) | null;

  beforeEach(async () => {
    requests = [];
    waiting = { ...change("raise_mode", { mode: "auto" }), expiresAt: Math.floor(Date.now() / 1000) + 120 };
    confirmStatus = 200;
    confirmCode = "";
    raw = null;
    server = http.createServer(async (req, res) => {
      let body = "";
      for await (const chunk of req) body += chunk;
      requests.push({ method: req.method as string, url: req.url as string, authorization: req.headers.authorization ?? "", body });
      const answer = (status: number, value: unknown) =>
        res.writeHead(status, { "content-type": "application/json" }).end(status === 204 ? undefined : JSON.stringify(value));
      if (req.method === "DELETE") return answer(204, null);
      if (!waiting) return answer(410, { code: "local.remote.change_ended" });
      if (req.method === "POST") return answer(confirmStatus, { code: confirmCode });
      return answer(200, raw ? raw(waiting) : wire(waiting));
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  });
  afterEach(() => new Promise((resolve) => server.close(resolve)));

  const setup = (response: number | ((options: MessageBoxOptions) => Promise<number>)) => {
    const show = vi.fn(async (options: MessageBoxOptions) => ({
      response: typeof response === "number" ? response : await response(options),
      checkboxChecked: false,
    }));
    const deps: ConsentDeps = {
      backend: () => ({ origin: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, authSecret: TEST_AUTH_SECRET, consentSecret: TEST_SECRET }),
      language: async () => "en",
      show,
      log: () => {},
    };
    return { show, deps, confirm: createConsent(deps) };
  };
  const posts = () => requests.filter(({ method }) => method === "POST");

  it("shows the change of the backend and proves exactly that change", async () => {
    const { confirm, show } = setup(1);
    expect(await confirm("change-1")).toBe("confirmed");
    expect(show.mock.calls[0][0]).toMatchObject({
      detail: "A paired phone can then change files and run most commands on this computer with no question.",
      buttons: ["Cancel", "Allow"],
      defaultId: 0,
      cancelId: 0,
    });
    expect(requests.map(({ method, url }) => `${method} ${url}`)).toEqual([
      "GET /local/remote-control/changes/change-1",
      "POST /local/remote-control/changes/change-1/confirm",
    ]);
    expect(JSON.parse(posts()[0].body)).toEqual({ proof: proveChange(TEST_SECRET, waiting as RemoteChange) });
    // The key itself never leaves this process.
    for (const request of requests) expect(JSON.stringify(request)).not.toContain(TEST_SECRET);
    expect(requests[0].authorization).toMatch(/^Bearer /);
  });

  it("tells only of a turn-on of phone control that the backend stored", async () => {
    const onTurnOn = vi.fn();
    const answer = async (response: number, next: RemoteChange) => {
      waiting = next;
      await createConsent({ ...setup(response).deps, onTurnOn })("change-1");
      return onTurnOn.mock.calls.length;
    };
    const { expiresAt } = waiting as RemoteChange;
    expect(await answer(1, { ...change("turn_on", { switch: "git" }), expiresAt })).toBe(0);
    expect(await answer(0, { ...change("turn_on", { switch: "enabled" }), expiresAt })).toBe(0);
    expect(await answer(1, { ...change("turn_on", { switch: "enabled" }), expiresAt })).toBe(1);
  });

  it("changes nothing after Cancel, and with no dialog", async () => {
    const { confirm } = setup(0);
    expect(await confirm("change-1")).toBe("refused");
    expect(requests.map(({ method }) => method)).toEqual(["GET", "DELETE"]);

    const broken = setup(async () => Promise.reject(new Error("the window is closed")));
    expect(await broken.confirm("change-1")).toBe("failed");
    expect(posts()).toEqual([]);
  });

  it("shows no dialog for a change that it does not know", async () => {
    const { confirm, show } = setup(1);
    for (const change of [
      (of: RemoteChange) => ({ ...wire(of), action: "delete_all" }),
      (of: RemoteChange) => ({ ...wire(of), fields: [{ name: "mode", value: "root" }] }),
      (of: RemoteChange) => ({ ...wire(of), id: "change-2" }),
    ]) {
      raw = change;
      expect(await confirm("change-1")).toBe("failed");
    }
    expect(show).not.toHaveBeenCalled();
    expect(posts()).toEqual([]);
  });

  it("takes only an id from the page, and makes no request for anything else", async () => {
    const { confirm, deps } = setup(1);
    for (const id of [undefined, null, {}, "", "../switches/enabled", "a/b", "a?b", "x".repeat(65), { id: "change-1" }]) {
      expect(await confirm(id)).toBe("failed");
    }
    expect(await createConsent({ ...deps, backend: () => null })("change-1")).toBe("failed");
    expect(requests).toEqual([]);
  });

  it("shows one dialog at a time", async () => {
    let answer: (response: number) => void = () => {};
    const { confirm, show } = setup(() => new Promise((resolve) => (answer = resolve)));
    const first = confirm("change-1");
    await vi.waitFor(() => expect(show).toHaveBeenCalledOnce());
    expect(await confirm("change-1")).toBe("busy");
    answer(0);
    expect(await first).toBe("refused");
    const next = confirm("change-1");
    await vi.waitFor(() => expect(show).toHaveBeenCalledTimes(2));
    answer(1);
    expect(await next).toBe("confirmed");
  });

  it("says that a change ended: before the dialog, while it is open, and at the backend", async () => {
    const late = setup(async () => {
      vi.spyOn(Date, "now").mockReturnValue(((waiting as RemoteChange).expiresAt + 1) * 1000);
      return 1;
    });
    try {
      expect(await late.confirm("change-1")).toBe("change_ended");
      expect(posts()).toEqual([]);
      // The clock is still late, so now the change is over before a dialog can show.
      expect(await late.confirm("change-1")).toBe("change_ended");
      expect(late.show).toHaveBeenCalledOnce();
    } finally {
      vi.restoreAllMocks();
    }
    confirmStatus = 410;
    expect(await setup(1).confirm("change-1")).toBe("change_ended");
    waiting = null;
    const gone = setup(1);
    expect(await gone.confirm("change-1")).toBe("change_ended");
    expect(gone.show).not.toHaveBeenCalled();
  });

  it("does not say confirmed when the backend refuses the proof", async () => {
    confirmStatus = 403;
    expect(await setup(1).confirm("change-1")).toBe("failed");
    // The two answers for a phone that tell the person what to do.
    confirmStatus = 409;
    for (const [code, result] of [["pairing_ended", "pairing_ended"], ["phone_known", "phone_known"], ["other", "failed"]]) {
      confirmCode = `local.remote.${code}`;
      expect(await setup(1).confirm("change-1")).toBe(result);
    }
  });
});

describe("readRemoteControl", () => {
  it("reads the state, knows a backend with no phone control, and throws for an error", async () => {
    let status = 200;
    const server = http.createServer((req, res) => {
      const known = req.url === "/local/remote-control" && /^Bearer /.test(req.headers.authorization ?? "");
      res.writeHead(known ? status : 400).end(JSON.stringify({ enabled: true, turn_running: true }));
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
    const read = () => readRemoteControl({ origin, authSecret: TEST_AUTH_SECRET, consentSecret: TEST_SECRET });
    try {
      expect(await read()).toEqual({ enabled: true, turn_running: true });
      status = 404;
      expect(await read()).toEqual({});
      status = 500;
      await expect(read()).rejects.toThrow("HTTP 500");
    } finally {
      await new Promise((resolve) => server.close(resolve));
    }
  });
});

describe("the key of the dialogs", () => {
  let dir: string;
  beforeEach(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-consent-"));
  });
  afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

  const old = { pgPassword: "p".repeat(48), backendAuthSecret: "b".repeat(64), authSecret: "a".repeat(64), later: "kept" };
  // Stands in for Electron's safeStorage (DPAPI), which needs a running app.
  const cipher: SecretsCipher = {
    encryptString: (text) => Buffer.from(Buffer.from(text).map((byte) => byte ^ 0x5a)),
    decryptString: (data) => Buffer.from(data.map((byte) => byte ^ 0x5a)).toString(),
  };

  it.each([
    ["darwin", null],
    ["win32", cipher],
  ] as const)("adds only the new key to the file of an earlier build (%s)", (platform, with_) => {
    if (process.platform === "win32" && platform !== "win32") return;
    const file = path.join(dir, SECRETS_FILE);
    const read = () => {
      const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
      return with_ ? JSON.parse(with_.decryptString(Buffer.from(parsed.dpapi, "base64"))) : parsed;
    };
    const text = JSON.stringify(old);
    fs.writeFileSync(file, with_ ? JSON.stringify({ dpapi: with_.encryptString(text).toString("base64") }) : text);
    const first = loadOrCreateSecrets(dir, with_, platform);
    expect(first).toMatchObject({ created: false, replacedLegacy: false, secrets: old });
    expect(first.secrets.remoteConsentSecret).toMatch(/^[0-9a-f]{64}$/);
    expect(read()).toEqual(first.secrets);
    if (process.platform !== "win32") expect(fs.statSync(file).mode & 0o777).toBe(0o600);
    expect(loadOrCreateSecrets(dir, with_, platform).secrets).toEqual(first.secrets);
  });

  it("refuses and keeps a file whose key has another form", () => {
    const text = JSON.stringify({ ...old, remoteConsentSecret: "short" });
    fs.writeFileSync(path.join(dir, SECRETS_FILE), text);
    expect(() => loadOrCreateSecrets(dir, null, "darwin")).toThrow(/incomplete/);
    expect(fs.readFileSync(path.join(dir, SECRETS_FILE), "utf8")).toBe(text);
  });

  it("goes to the backend's file, and not to the web app's file or an environment", () => {
    const session = { BACKEND_AUTH_SECRET: "b".repeat(64), AUTH_SECRET: "a".repeat(64) };
    const stack = writeStackSecrets(dir, { ...session, REMOTE_CONSENT_SECRET: TEST_SECRET });
    const web = writeStackSecrets(dir, session, WEB_SECRETS_FILE);
    expect([path.basename(stack), path.basename(web)]).toEqual([STACK_SECRETS_FILE, WEB_SECRETS_FILE]);
    expect(JSON.parse(fs.readFileSync(stack, "utf8")).REMOTE_CONSENT_SECRET).toBe(TEST_SECRET);
    expect(fs.readFileSync(web, "utf8")).not.toContain(TEST_SECRET);
    // The backend and its setup programs get the first file, and the web app the second one.
    const index = fs.readFileSync(path.join(__dirname, "..", "src", "main", "index.ts"), "utf8");
    expect(index.match(/APP_SECRETS_FILE: \w+/g)).toEqual(["APP_SECRETS_FILE: secretsFile", "APP_SECRETS_FILE: webSecretsFile"]);
    expect(index).toContain("writeStackSecrets(runtimeDir, sessionSecrets, WEB_SECRETS_FILE)");
    expect(() => buildChildEnv({}, { REMOTE_CONSENT_SECRET: TEST_SECRET })).toThrow(/secrets file/);
    expect(buildChildEnv({ REMOTE_CONSENT_SECRET: TEST_SECRET })).toEqual({});
  });
});
