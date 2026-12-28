import { randomBytes } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { isWindows, type Platform } from "./platform";

export interface LocalSecrets {
  pgPassword: string;
  backendAuthSecret: string;
  authSecret: string;
  /** Proves the person's answer in a phone control dialog (SKY-1710). 64 lower-case hex digits. */
  remoteConsentSecret: string;
}

/** Encrypts the secrets for this Windows user (DPAPI). index.ts passes Electron's; other systems have none. */
export interface SecretsCipher {
  encryptString(text: string): Buffer;
  decryptString(data: Buffer): string;
}

export const SECRETS_FILE = "secrets.json";
/** The keychain-encrypted file of earlier builds. It is never decrypted (see loadOrCreateSecrets). */
export const LEGACY_SECRETS_FILE = "secrets.bin";

/**
 * Create the data folder with mode 0700, or narrow an existing one to 0700.
 * A recursive mkdir does not change the mode of a folder that exists, and
 * Electron or an earlier build can create it with 0755.
 */
export function ensurePrivateDir(dir: string): void {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  if ((fs.statSync(dir).mode & 0o077) !== 0) fs.chmodSync(dir, 0o700);
}

function recoveryHint(file: string): string {
  return `Quit Skynet, remove ${file}, and open Skynet again. It then creates new secrets and sets the new Postgres password on the existing volume, so your data stays.`;
}

function generate(): LocalSecrets {
  return {
    pgPassword: randomBytes(24).toString("hex"),
    backendAuthSecret: randomBytes(32).toString("hex"),
    authSecret: randomBytes(32).toString("hex"),
    remoteConsentSecret: randomBytes(32).toString("hex"),
  };
}

/** Files of builds before phone control have no remoteConsentSecret, so it can be missing, but it cannot have another form. */
function isComplete(value: unknown): value is Omit<LocalSecrets, "remoteConsentSecret"> & { remoteConsentSecret?: string } {
  const v = value as Partial<LocalSecrets> | null;
  if (v?.remoteConsentSecret !== undefined && !/^[0-9a-f]{64}$/.test(String(v.remoteConsentSecret))) return false;
  return !!v && [v.pgPassword, v.backendAuthSecret, v.authSecret].every((s) => typeof s === "string" && s.length >= 32);
}

/**
 * Load the local secrets from `secrets.json`, or create them.
 *
 * The file is plain JSON with mode 0600 in the user's data folder. The secrets
 * protect only services bound to 127.0.0.1, so the keychain adds little: any
 * process that runs as the user can already read the Postgres volume and the
 * app's data. The keychain also cost too much. An ad-hoc signed app gets a new
 * signature on every rebuild or update, so safeStorage asked for the login
 * password again, and the synchronous call blocked the main thread (Quit and
 * SIGTERM did nothing) while the prompt was open.
 *
 * An old `secrets.bin` is not decrypted, because that would open the same
 * prompt. New secrets replace it. startPostgres sets the new password on the
 * existing volume, so the data stays; only local web sessions sign out once.
 *
 * Windows has no file mode 0600 and DPAPI never asks for a password, so there
 * the file holds `{"dpapi": "<base64>"}`. Without a cipher it throws.
 */
export function loadOrCreateSecrets(
  dataDir: string,
  cipher: SecretsCipher | null = null,
  platform?: Platform,
): { secrets: LocalSecrets; created: boolean; replacedLegacy: boolean } {
  const file = path.join(dataDir, SECRETS_FILE);
  if (isWindows(platform) && !cipher) throw new Error("Windows cannot encrypt the local secrets.");
  if (fs.existsSync(file)) {
    let parsed: unknown;
    try {
      parsed = JSON.parse(fs.readFileSync(file, "utf8"));
      if (cipher) parsed = JSON.parse(cipher.decryptString(Buffer.from(String((parsed as { dpapi?: unknown }).dpapi), "base64")));
    } catch (err) {
      throw new Error(`${file} cannot be read (${(err as Error).message}). ${recoveryHint(file)}`);
    }
    // A damaged file is never replaced on its own: the user decides, and the hint says what happens.
    if (!isComplete(parsed)) throw new Error(`${file} is incomplete. ${recoveryHint(file)}`);
    fs.chmodSync(file, 0o600);
    // Only the missing key is new: another Postgres password or session key would break the present install.
    const secrets = { ...parsed, remoteConsentSecret: parsed.remoteConsentSecret ?? generate().remoteConsentSecret };
    if (parsed.remoteConsentSecret === undefined) saveSecrets(dataDir, secrets, cipher, platform);
    return { secrets, created: false, replacedLegacy: false };
  }
  const secrets = generate();
  saveSecrets(dataDir, secrets, cipher, platform);
  const legacy = path.join(dataDir, LEGACY_SECRETS_FILE);
  const replacedLegacy = fs.existsSync(legacy);
  if (replacedLegacy) fs.rmSync(legacy, { force: true });
  return { secrets, created: true, replacedLegacy };
}

/** Write `secrets.json` in one step, so a crash leaves the old file or the new one. */
function saveSecrets(dataDir: string, secrets: LocalSecrets, cipher: SecretsCipher | null, platform?: Platform): void {
  const file = path.join(dataDir, SECRETS_FILE);
  const text = JSON.stringify(secrets);
  const content = cipher ? JSON.stringify({ dpapi: cipher.encryptString(text).toString("base64") }) : text;
  ensurePrivateDir(dataDir);
  const tmp = `${file}.tmp`;
  fs.rmSync(tmp, { force: true });
  // fsync before and after the rename, so a crash cannot leave an empty secrets.json.
  const fd = fs.openSync(tmp, "wx", 0o600);
  try {
    fs.writeFileSync(fd, content);
    fs.fsyncSync(fd);
  } finally {
    fs.closeSync(fd);
  }
  fs.renameSync(tmp, file);
  // Windows refuses to sync a folder (EPERM).
  if (!isWindows(platform)) {
    const dirFd = fs.openSync(dataDir, "r");
    try {
      fs.fsyncSync(dirFd);
    } finally {
      fs.closeSync(dirFd);
    }
  }
}

/** The file that hands the backend its secrets (SKY-1182). */
export const STACK_SECRETS_FILE = "stack-secrets.json";
/**
 * The file of the web app. It is not the backend's file, because the web app must not get REMOTE_CONSENT_SECRET.
 * Keep both files in one folder: the command sandbox closes the folder of the backend's file.
 */
export const WEB_SECRETS_FILE = "web-secrets.json";

/**
 * The variables that hold a secret. The stack reads them from STACK_SECRETS_FILE,
 * never from its environment: any process of the same user can read another
 * process's environment (KERN_PROCARGS2), and no sandbox profile blocks that.
 */
export const SECRET_ENV_KEYS = ["REMOTE_DB_URL", "BACKEND_AUTH_SECRET", "AUTH_SECRET", "REMOTE_CONSENT_SECRET"] as const;

export type StackSecrets = { BACKEND_AUTH_SECRET: string; AUTH_SECRET: string; REMOTE_DB_URL?: string; REMOTE_CONSENT_SECRET?: string } & DevSecrets;

/** Provider keys of a dev run. A packaged app never reads them. */
export type DevSecrets = { SONIOX_API_KEY?: string };

/** The developer's own file in the data folder; dev mode refuses .env files in the checkout. */
export const DEV_SECRETS_FILE = "dev-secrets.json";

/** Read the dictation key of a dev run, or nothing when the file is absent. */
export function loadDevSecrets(dataDir: string): DevSecrets {
  const file = path.join(dataDir, DEV_SECRETS_FILE);
  if (!fs.existsSync(file)) return {};
  const key: unknown = JSON.parse(fs.readFileSync(file, "utf8")).SONIOX_API_KEY;
  return typeof key === "string" && key ? { SONIOX_API_KEY: key } : {};
}

/**
 * Write the secrets of the backend or of the web app to a 0600 JSON file in a private folder, and return
 * its path. The text is plain, so on Windows the folder must not be in the
 * roaming profile. The children get only the path, in APP_SECRETS_FILE.
 * The file is written again on every start, so it follows the current secrets.
 */
export function writeStackSecrets(dataDir: string, values: StackSecrets, name: string = STACK_SECRETS_FILE): string {
  ensurePrivateDir(dataDir);
  const file = path.join(dataDir, name);
  const tmp = `${file}.tmp`;
  fs.rmSync(tmp, { force: true });
  const fd = fs.openSync(tmp, "wx", 0o600);
  try {
    fs.writeFileSync(fd, JSON.stringify(values));
    fs.fsyncSync(fd);
  } finally {
    fs.closeSync(fd);
  }
  fs.renameSync(tmp, file);
  return file;
}
