import { generateKeyPairSync, sign } from "node:crypto";
import { describe, expect, it, vi } from "vitest";

import { allowsCookieImport, POLICY_FILE, POLICY_PROFILE, type PolicyMachine, readManagedPolicy, updatesOff } from "../src/main/managed-policy";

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
