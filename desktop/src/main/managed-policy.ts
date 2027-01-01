import { execFile } from "node:child_process";
import { createPublicKey, verify, type KeyObject } from "node:crypto";
import { readFile, rename, stat, writeFile } from "node:fs/promises";
import { isLinux } from "./platform";

/**
 * The administrator's managed policy as the desktop app reads it. The chat engine (T3) reads the same policy for
 * itself; this file follows T3's rules (`managedPolicyFile.ts`), because the cookie import and the app update run in
 * this process. Only macOS: neither exists on another system.
 * Every doubt is an error and never "no policy": a caller must refuse when `readManagedPolicy` throws.
 */
export const POLICY_FILE = isLinux() ? "/etc/t3code/policy.json" : "/Library/Application Support/T3Code/policy.json";
/** Where macOS puts the preferences of a configuration profile. */
export const POLICY_PROFILE = "/Library/Managed Preferences/com.t3tools.t3code.plist";

const REMOTE_TYPE = "application/t3-managed-policy+jwt";
const REMOTE_TIMEOUT_MS = 5_000;
const REMOTE_MAX_CHARACTERS = 1024 * 1024;

export interface PolicyDocument {
  organization: string;
  limits?: { browserCookieImport?: boolean; updates?: { mode: "auto" | "off"; allowNightly?: boolean } };
  remote?: { url: string; publicKeys: string[]; required?: boolean };
}

/** What the reader takes from the machine. A test gives fakes. */
export interface PolicyMachine {
  /** The text of a file, or undefined only when the file does not exist. */
  read(file: string): Promise<string | undefined>;
  exists(file: string): Promise<boolean>;
  /** The profile's preferences as JSON text. */
  plist(file: string): Promise<string>;
  fetch(url: string, init: RequestInit): Promise<Response>;
  /** The last remote policy that verified, for a start without a network. */
  savedCopy: string;
  save(file: string, text: string): Promise<void>;
}

type Check = (value: unknown) => boolean;
type Fields = Record<string, { check: Check; required?: true }>;

const isObject = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === "object" && !Array.isArray(value);
const text: Check = (value) => typeof value === "string" && value.trim() !== "";
const flag: Check = (value) => typeof value === "boolean";
const any: Check = () => true;
const oneOf = (...values: string[]): Check => (value) => values.includes(value as string);
const matches = (pattern: RegExp): Check => (value) => typeof value === "string" && pattern.test(value.trim());
const list = (item: Check, min = 1): Check => (value) => Array.isArray(value) && value.length >= min && value.every(item);
const record = (key: Check, item: Check): Check => (value) => isObject(value) && Object.entries(value).every(([name, entry]) => key(name) && item(entry));
/** An unknown key can be a limit of a newer version, so it fails the check. */
const fields = (known: Fields): Check => (value) =>
  isObject(value) && Object.keys(value).every((key) => Object.hasOwn(known, key)) && Object.entries(known).every(([key, { check, required }]) => (Object.hasOwn(value, key) ? check(value[key]) : !required));

const must = (check: Check) => ({ check, required: true as const });
const may = (check: Check) => ({ check });
const driver = matches(/^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/);
const httpsUrl = matches(/^https:\/\/[^\s/]+/i);

const isPolicy = fields({
  schemaVersion: must((value) => value === 1),
  organization: must(text),
  supportUrl: may(text),
  settings: may(record(any, fields({ value: must(any), locked: must(flag) }))),
  limits: may(
    fields({
      maxRuntimeMode: may(oneOf("approval-required", "auto-accept-edits", "auto", "full-access")),
      clients: may(list(oneOf("desktop", "local-browser", "remote"))),
      connect: may(flag),
      webhookTasks: may(flag),
      telemetry: may(flag),
      browserCookieImport: may(flag),
      previewTunnel: may(flag),
      worktreeLayoutCommands: may(flag),
      linkedEnvironments: may(flag),
      mcpGateway: may(flag),
      providers: may(
        fields({
          allowedDrivers: may(list(driver)),
          instances: may(
            record(
              driver,
              fields({
                locked: must(flag),
                environment: may(list(fields({ name: must(matches(/^[a-zA-Z_][a-zA-Z0-9_]{0,127}$/)), value: must((value) => typeof value === "string") }), 0)),
                binaryPath: may(text),
                launchArgs: may(text),
              }),
            ),
          ),
        }),
      ),
      updates: may(fields({ mode: must(oneOf("auto", "off")), feedUrl: may(httpsUrl), allowNightly: may(flag) })),
    }),
  ),
  remote: may(fields({ url: must(httpsUrl), publicKeys: must(list(text)), required: may(flag) })),
});

function decode(value: unknown): PolicyDocument {
  if (!isPolicy(value)) throw new Error("the managed policy does not match the policy schema");
  const policy = value as PolicyDocument & { settings?: unknown };
  if (policy.remote && (policy.settings !== undefined || policy.limits !== undefined)) throw new Error("the managed policy has a remote address and its own rules");
  return policy;
}

/** macOS adds `PayloadUUID` and `_manualProfile` beside the profile's keys. No policy key starts like them. */
const withoutProfileKeys = (value: unknown): unknown => (isObject(value) ? Object.fromEntries(Object.entries(value).filter(([key]) => !key.startsWith("Payload") && !key.startsWith("_"))) : value);

/** Some profiles keep the keys below `Forced[0].mcx_preference_settings`. Anything beside that wrapper stays, so that it fails the check. */
function unwrapForced(value: unknown): unknown {
  const preferences = withoutProfileKeys(value);
  const forced = isObject(preferences) && Object.keys(preferences).length === 1 ? preferences["Forced"] : undefined;
  const only: unknown = Array.isArray(forced) && forced.length === 1 ? forced[0] : undefined;
  return isObject(only) && Object.keys(only).length === 1 && Object.hasOwn(only, "mcx_preference_settings") ? withoutProfileKeys(only["mcx_preference_settings"]) : preferences;
}

/** The Ed25519 keys that can be read. A mistake in a new key must not disable the one that it replaces. */
function readableKeys(pems: string[]): KeyObject[] {
  return pems.flatMap((pem) => {
    try {
      // `createPublicKey` also takes a private key, and T3 takes only a public one.
      const key = pem.includes("PRIVATE") ? null : createPublicKey(pem);
      return key?.asymmetricKeyType === "ed25519" ? [key] : [];
    } catch {
      return [];
    }
  });
}

/** The policy inside a signed token. The signature stops edits, and `aud` stops the policy of another address. */
function openToken(token: string, url: string, keys: KeyObject[]): PolicyDocument {
  const [head = "", body = "", signature = "", ...rest] = token.trim().split(".");
  const signed = rest.length === 0 && keys.some((key) => verify(null, Buffer.from(`${head}.${body}`), key, Buffer.from(signature, "base64url")));
  if (!signed) throw new Error("the remote policy is not signed by a known key");
  const parse = (part: string): unknown => JSON.parse(Buffer.from(part, "base64url").toString("utf8"));
  const header = parse(head);
  const claims = parse(body);
  if (!isObject(header) || !isObject(claims)) throw new Error("the remote policy is not a signed policy");
  const type = String(header["typ"] ?? "").toLowerCase();
  const { aud, ...policy } = claims;
  if (header["alg"] !== "EdDSA" || header["crit"] !== undefined || (type.includes("/") ? type : `application/${type}`) !== REMOTE_TYPE) throw new Error("the remote policy has the wrong type");
  if (![aud].flat().includes(url)) throw new Error("the remote policy is for another address");
  const document = decode(policy);
  if (document.remote) throw new Error("a remote policy cannot point at another one");
  return document;
}

async function download(url: string, machine: PolicyMachine): Promise<string> {
  const response = await machine.fetch(url, { redirect: "error", cache: "no-store", credentials: "omit", signal: AbortSignal.timeout(REMOTE_TIMEOUT_MS) });
  if (!response.ok || !response.body) throw new Error("the remote policy cannot be downloaded");
  const decoder = new TextDecoder();
  let token = "";
  for await (const chunk of response.body as unknown as AsyncIterable<Uint8Array>) {
    token += decoder.decode(chunk, { stream: true });
    if (token.length > REMOTE_MAX_CHARACTERS) throw new Error("the remote policy is too large");
  }
  return token;
}

async function readRemote(remote: NonNullable<PolicyDocument["remote"]>, machine: PolicyMachine): Promise<PolicyDocument> {
  const keys = readableKeys(remote.publicKeys);
  if (!keys.length) throw new Error("the managed policy has no Ed25519 public key");
  const url = remote.url.trim();
  try {
    const token = await download(url, machine);
    const document = openToken(token, url, keys);
    await machine.save(machine.savedCopy, token).catch(() => undefined);
    return document;
  } catch (err) {
    // The user owns this copy, so it must pass the same checks.
    const saved = await machine.read(machine.savedCopy).catch(() => undefined);
    if (saved === undefined) throw err;
    return openToken(saved, url, keys);
  }
}

/** The policy of this machine, or null without one. It throws when a policy is there and cannot be used. */
export async function readManagedPolicy(machine: PolicyMachine): Promise<PolicyDocument | null> {
  const file = await machine.read(POLICY_FILE);
  const profile = (await machine.exists(POLICY_PROFILE)) ? unwrapForced(JSON.parse(await machine.plist(POLICY_PROFILE))) : undefined;
  // Two sources: nobody wrote the mix, so none applies.
  if (file !== undefined && profile !== undefined) throw new Error("this computer has a policy file and a policy profile");
  if (file === undefined && profile === undefined) return null;
  const found = decode(profile ?? JSON.parse(file!));
  if (!found.remote) return found;
  try {
    return await readRemote(found.remote, machine);
  } catch (err) {
    if (found.remote.required === false) return found;
    throw err;
  }
}

const missing = (err: unknown) => (err as NodeJS.ErrnoException).code === "ENOENT";

/** This computer. `fetch` is Electron's, because it trusts the certificates that the system trusts. */
export function thisMachine(savedCopy: string, fetch: PolicyMachine["fetch"]): PolicyMachine {
  return {
    savedCopy,
    fetch,
    read: (file) =>
      readFile(file, "utf8").catch((err: unknown) => {
        if (missing(err)) return undefined;
        throw err;
      }),
    exists: (file) =>
      stat(file).then(
        () => true,
        (err: unknown) => {
          if (missing(err)) return false;
          throw err;
        },
      ),
    // An absolute path: another `plutil` earlier on the PATH could say that there is no policy.
    plist: (file) =>
      new Promise((resolve, reject) => {
        execFile("/usr/bin/plutil", ["-convert", "json", "-o", "-", file], { timeout: 10_000, maxBuffer: 8 * 1024 * 1024 }, (err, stdout) => (err ? reject(err) : resolve(stdout)));
      }),
    save: async (file, content) => {
      await writeFile(`${file}.new`, content, { mode: 0o600 });
      await rename(`${file}.new`, file);
    },
  };
}

/** True when the cookie import is allowed. A policy that cannot be used refuses it: cookies are credentials. */
export async function allowsCookieImport(policy: Promise<PolicyDocument | null>): Promise<boolean> {
  try {
    return (await policy)?.limits?.browserCookieImport !== false;
  } catch {
    return false;
  }
}

/** Why the policy turns the app's updates off, or null when they may run. `managedBy` is the organization that says so. */
export interface UpdatesOff {
  reason: string;
  managedBy: string | null;
  /** True when the stable versions still come. */
  previewOnly?: boolean;
}

/** As in T3, a policy that cannot be used also turns the updates off. */
export async function updatesOff(policy: Promise<PolicyDocument | null>): Promise<UpdatesOff | null> {
  try {
    const found = await policy;
    const updates = found?.limits?.updates;
    if (!found || !updates) return null;
    if (updates.mode === "off") return { reason: `${found.organization} manages the updates of this app`, managedBy: found.organization };
    if (updates.allowNightly !== false) return null;
    return { reason: `${found.organization} turned off the preview versions`, managedBy: found.organization, previewOnly: true };
  } catch {
    return { reason: "the managed policy of this computer cannot be used. Contact your administrator", managedBy: null };
  }
}
