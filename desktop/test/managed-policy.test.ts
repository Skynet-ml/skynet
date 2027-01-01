import { generateKeyPairSync, sign } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";

import { allowsCookieImport, POLICY_PROFILE, policyFile, type PolicyMachine, readManagedPolicy as readPolicy, thisMachine, updatesOff } from "../src/main/managed-policy";

const POLICY_FILE = policyFile("darwin");
const readManagedPolicy = (computer: PolicyMachine) => readPolicy(computer, "darwin");

const URL_ = "https://policy.example.com/t3.jwt";
const SAVED = "/data/managed-policy.jwt";
const keys = generateKeyPairSync("ed25519");
const pem = keys.publicKey.export({ type: "spki", format: "pem" }).toString();
const base = { schemaVersion: 1, organization: "Example Corp" };
const denied = { ...base, limits: { browserCookieImport: false } };

const token = (claims: object, { key = keys.privateKey, header = {} }: { key?: typeof keys.privateKey; header?: object } = {}) => {
  const body = [{ alg: "EdDSA", typ: "t3-managed-policy+jwt", ...header }, { aud: URL_, ...claims }].map((part) => Buffer.from(JSON.stringify(part)).toString("base64url")).join(".");
  return `${body}.${sign(null, Buffer.from(body), key).toString("base64url")}`;
};

/** A made-up computer: files by path, and one answer for the policy's address. */
function machine(files: Record<string, string>, answer: () => Response = () => new Response("", { status: 503 })) {
  return {
    savedCopy: SAVED,
    read: async (file) => files[file],
    exists: async (file) => file in files,
    plist: async (file) => files[file]!,
    registry: async (key) => Promise.reject(new Error(`no registry: ${key}`)),
    fetch: vi.fn(async () => answer()),
    save: vi.fn(async (file: string, text: string) => void (files[file] = text)),
  } satisfies PolicyMachine;
}
const file = (policy: unknown): Record<string, string> => ({ [POLICY_FILE]: JSON.stringify(policy) });
const allowed = (files: Record<string, string>, answer?: () => Response) => allowsCookieImport(readManagedPolicy(machine(files, answer)));
const remote = (more: object = {}) => file({ ...base, remote: { url: URL_, publicKeys: [pem], ...more } });

describe("the managed policy of this computer", () => {
  it("allows the import without a policy, and follows the limit of one", async () => {
    expect(await readManagedPolicy(machine({}))).toBeNull();
    expect(await allowed({})).toBe(true);
    expect(await allowed(file(base))).toBe(true);
    expect(await allowed(file({ ...base, limits: { browserCookieImport: true } }))).toBe(true);
    expect(await allowed(file(denied))).toBe(false);
  });

  it("reads a configuration profile, also below the Forced wrapper", async () => {
    const profile = { PayloadUUID: "x", _manualProfile: true, ...denied };
    expect((await readManagedPolicy(machine({ [POLICY_PROFILE]: JSON.stringify(profile) })))?.limits).toEqual({ browserCookieImport: false });
    const forced = { Forced: [{ mcx_preference_settings: profile }] };
    expect((await readManagedPolicy(machine({ [POLICY_PROFILE]: JSON.stringify(forced) })))?.limits).toEqual({ browserCookieImport: false });
    await expect(readManagedPolicy(machine({ [POLICY_PROFILE]: JSON.stringify({ ...forced, extra: 1 }) }))).rejects.toThrow();
  });

  it("takes every field of the policy schema", async () => {
    const full = {
      ...base,
      supportUrl: "it@example.com",
      settings: { defaultThreadEnvMode: { value: "worktree", locked: true } },
      limits: {
        maxRuntimeMode: "auto",
        clients: ["desktop"],
        mcpGateway: false,
        providers: { allowedDrivers: ["codex"], instances: { codex: { locked: true, environment: [{ name: "A_B", value: "" }], binaryPath: "/bin/x" } } },
        updates: { mode: "auto", feedUrl: "https://example.com/feed", allowNightly: false },
      },
    };
    expect(await allowed(file(full))).toBe(true);
  });

  it.each([
    ["is not JSON", { [POLICY_FILE]: "{" }],
    ["has another version", file({ ...base, schemaVersion: 2 })],
    ["has no organization", file({ schemaVersion: 1, organization: " " })],
    ["has an unknown key", file({ ...base, limit: {} })],
    ["has an unknown limit", file({ ...base, limits: { browserCookies: false } })],
    ["has a limit of the wrong type", file({ ...base, limits: { browserCookieImport: "false" } })],
    ["has a bad nested value", file({ ...base, limits: { updates: { feedUrl: "https://example.com" } } })],
    ["has an address and its own limits", file({ ...base, limits: {}, remote: { url: URL_, publicKeys: [pem], required: false } })],
    ["comes from two sources", { ...file(base), [POLICY_PROFILE]: JSON.stringify(base) }],
    ["has no usable key", file({ ...base, remote: { url: URL_, publicKeys: ["x"] } })],
  ])("refuses when the policy %s", async (_name, files) => {
    expect(await allowed(files)).toBe(false);
  });

  it("refuses when the file or the profile cannot be read", async () => {
    const fail = async () => Promise.reject(new Error("EACCES"));
    expect(await allowsCookieImport(readManagedPolicy({ ...machine({}), read: fail }))).toBe(false);
    expect(await allowsCookieImport(readManagedPolicy({ ...machine({}), exists: fail }))).toBe(false);
    expect(await allowsCookieImport(readManagedPolicy({ ...machine({ [POLICY_PROFILE]: "{}" }), plist: fail }))).toBe(false);
  });

  it("uses a signed remote policy, saves it, and uses the saved one without a network", async () => {
    const files = remote();
    const online = machine(files, () => new Response(token(denied)));
    expect((await readManagedPolicy(online))?.limits).toEqual({ browserCookieImport: false });
    expect(online.fetch).toHaveBeenCalledWith(URL_, expect.objectContaining({ redirect: "error", credentials: "omit" }));
    expect(files[SAVED]).toBe(token(denied));
    expect((await readManagedPolicy(machine(files)))?.limits).toEqual({ browserCookieImport: false });
    // An edited copy does not pass.
    files[SAVED] = token(base, { key: generateKeyPairSync("ed25519").privateKey });
    expect(await allowed(files)).toBe(false);
  });

  it.each([
    ["another key signed", token(base, { key: generateKeyPairSync("ed25519").privateKey })],
    ["is for another address", token({ ...base, aud: "https://other.example.com" })],
    ["has another type", token(base, { header: { typ: "jwt" } })],
    ["has no signature", token(base, { header: { alg: "none" } }).replace(/[^.]*$/, "")],
    ["points at another one", token({ ...base, remote: { url: URL_, publicKeys: [pem] } })],
    ["has an unknown key", token({ ...base, exp: 1 })],
    ["is too large", "a".repeat(1024 * 1024 + 1)],
  ])("refuses a remote policy that %s", async (_name, text) => {
    expect(await allowed(remote(), () => new Response(text))).toBe(false);
  });

  it("applies the pointer itself only when the remote policy is not required", async () => {
    expect(await allowed(remote())).toBe(false);
    expect(await allowed(remote({ required: false }))).toBe(true);
    expect(await allowed(remote({ required: false }), () => new Response(token(denied)))).toBe(false);
  });

  it("ignores an unreadable key beside a good one", async () => {
    expect(await allowed(remote({ publicKeys: ["broken", pem] }), () => new Response(token(base)))).toBe(true);
  });

  it("turns the updates off only for the mode off, and for a policy that cannot be used", async () => {
    const off = (files: Record<string, string>, answer?: () => Response) => updatesOff(readManagedPolicy(machine(files, answer)));
    const updates = (mode: string) => ({ ...base, limits: { updates: { mode } } });
    expect(await off({})).toBeNull();
    expect(await off(file(denied))).toBeNull();
    expect(await off(file(updates("auto")))).toBeNull();
    expect(await off(file(updates("off")))).toEqual({ reason: "Example Corp manages the updates of this app", managedBy: "Example Corp" });
    expect(await off(remote(), () => new Response(token(updates("off"))))).toMatchObject({ managedBy: "Example Corp" });
    expect(await off(file({ ...base, limits: { updates: { mode: "auto", allowNightly: false } } }))).toEqual({ reason: "Example Corp turned off the preview versions", managedBy: "Example Corp", previewOnly: true });
    expect(await off(file({ ...base, limits: { updates: { mode: "off", allowNightly: false } } }))).not.toHaveProperty("previewOnly");
    expect(await off(file(updates("never")))).toMatchObject({ reason: expect.stringContaining("cannot be used"), managedBy: null });
  });
});

describe("the managed policy of a Windows computer", () => {
  const POLICIES = "HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies";
  const T3 = `${POLICIES}\\T3Tools\\T3Code`;
  const WINDOWS_FILE = "C:\\Program Files\\T3Code\\policy.json";
  type Key = { values?: [name: string, type: string, data: string][]; subkeys?: string[] };

  /** A fake `reg.exe query`: it prints a key as the real one does, and fails for a key that is not there. */
  function windows(keys: Record<string, Key>, files: Record<string, string> = {}): PolicyMachine {
    return {
      ...machine(files),
      registry: async (key) => {
        const found = keys[key];
        if (!found) throw new Error("exit 1");
        const values = (found.values ?? []).map((value) => `    ${value.join("    ")}`);
        return ["", ...(values.length ? [key, ...values, ""] : []), ...(found.subkeys ?? []).map((name) => `${key}\\${name}`), ""].join("\r\n");
      },
    };
  }
  const NONE = { [POLICIES]: { subkeys: ["Microsoft"] } };
  const withKey = (key: Key, lists: Record<string, Key> = {}) => ({
    [POLICIES]: { subkeys: ["Microsoft", "T3Tools"] },
    [`${POLICIES}\\T3Tools`]: { subkeys: ["T3Code"] },
    [T3]: { ...key, subkeys: Object.keys(lists) },
    ...Object.fromEntries(Object.entries(lists).map(([name, list]) => [`${T3}\\${name}`, list])),
  });
  const read = (keys: Record<string, Key>, files?: Record<string, string>) => readPolicy(windows(keys, files), "win32");
  const org: [string, string, string] = ["Organization", "REG_SZ", "Example Corp"];

  it("finds no policy without the file and the key, and follows the file", async () => {
    expect(await read(NONE)).toBeNull();
    expect(await read({ [POLICIES]: { subkeys: ["T3Tools"] }, [`${POLICIES}\\T3Tools`]: {} })).toBeNull();
    expect(await updatesOff(read(NONE, { [WINDOWS_FILE]: JSON.stringify({ ...base, limits: { updates: { mode: "off" } } }) }))).toMatchObject({ managedBy: "Example Corp" });
  });

  it("follows the whole policy in the Policy value", async () => {
    const policy = { ...base, limits: { updates: { mode: "off" } } };
    const value: Key = { values: [["policy", "REG_SZ", JSON.stringify(policy)]] };
    expect(await read(withKey(value))).toEqual(policy);
    // Group Policy can leave the empty keys of its lists.
    expect(await read(withKey(value, { Clients: {} }))).toEqual(policy);
  });

  it("follows the values of the Group Policy template", async () => {
    const values: Key["values"] = [
      ["organization", "REG_SZ", "Example Corp"],
      ["SupportUrl", "REG_SZ", ""],
      ["Settings", "REG_SZ", '{"a":{"value":1,"locked":true}}'],
      ["BrowserCookieImport", "REG_DWORD", "0x0"],
      ["Telemetry", "REG_DWORD", "0x1"],
      ["Updates", "REG_DWORD", "0x1"],
      ["UpdatesMode", "REG_SZ", "auto"],
      ["AllowNightly", "REG_DWORD", "0x0"],
      ["AllowedDrivers", "REG_DWORD", "0x0"],
    ];
    const lists = { clients: { values: [["Desktop", "REG_DWORD", "0x1"], ["remote", "REG_DWORD", "0x0"]] }, AllowedDrivers: { values: [["codex", "REG_DWORD", "0x0"]] } } as Record<string, Key>;
    expect(await read(withKey({ values }, lists))).toEqual({
      ...base,
      settings: { a: { value: 1, locked: true } },
      limits: { browserCookieImport: false, telemetry: true, updates: { mode: "auto", allowNightly: false }, clients: ["desktop"] },
    });
  });

  it("takes a key with only disabled policies as no policy", async () => {
    const keys = withKey({ values: [["Updates", "REG_DWORD", "0x0"], ["UpdatesMode", "REG_SZ", "off"]] });
    expect(await read(keys)).toBeNull();
    expect(await read(keys, { [WINDOWS_FILE]: JSON.stringify(base) })).toEqual(base);
  });

  it.each<[string, Record<string, Key>, Record<string, string>?]>([
    ["comes from the file and the key", withKey({ values: [org] }), { [WINDOWS_FILE]: JSON.stringify(base) }],
    ["has a Policy value and a template value", withKey({ values: [["Policy", "REG_SZ", JSON.stringify(base)], org] })],
    ["has a Policy value and a list", withKey({ values: [["Policy", "REG_SZ", JSON.stringify(base)]] }, { Clients: { values: [["desktop", "REG_DWORD", "0x1"]] } })],
    ["has a Policy value that Windows expands", withKey({ values: [["Policy", "REG_EXPAND_SZ", JSON.stringify(base)]] })],
    ["has a Policy value that is not JSON", withKey({ values: [["Policy", "REG_SZ", "{"]] })],
    ["has a Policy value of more than one line", withKey({ values: [["Policy", "REG_SZ", '{\r\n"schemaVersion":1,"organization":"x"}']] })],
    ["has no organization", withKey({ values: [["UpdatesMode", "REG_SZ", "off"]] })],
    ["has an unknown value", withKey({ values: [org, ["UpdateMode", "REG_SZ", "off"]] })],
    ["has an unknown key", withKey({ values: [org] }, { Other: {} })],
    ["has a key in a list", withKey({ values: [org] }, { Clients: { subkeys: ["x"] } })],
    ["has a limit of the wrong type", withKey({ values: [org, ["Connect", "REG_SZ", "0"]] })],
    ["has a limit that is not 0 or 1", withKey({ values: [org, ["Connect", "REG_DWORD", "0x2"]] })],
    ["has a group of the wrong type", withKey({ values: [org, ["Updates", "REG_SZ", "1"]] })],
    ["has a text value of the wrong type", withKey({ values: [org, ["UpdatesMode", "REG_DWORD", "0x1"]] })],
    ["allows no client", withKey({ values: [org, ["Clients", "REG_DWORD", "0x1"]] })],
    ["is in a key that cannot be read", { ...withKey({}), [T3]: undefined as never }],
    ["cannot be looked for", {}],
  ])("turns the updates off when the policy %s", async (_name, keys, files) => {
    expect(await updatesOff(read(keys, files))).toMatchObject({ reason: expect.stringContaining("cannot be used") });
  });

  // Windows programs write this mark at the start of a file, and T3 reads past it.
  it("reads a file that starts with a byte order mark", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "managed-policy-"));
    try {
      fs.writeFileSync(path.join(dir, "policy.json"), "\uFEFF{}");
      expect(await thisMachine("", async () => new Response()).read(path.join(dir, "policy.json"))).toBe("{}");
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});
