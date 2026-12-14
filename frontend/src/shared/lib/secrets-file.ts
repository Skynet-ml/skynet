import { readFileSync } from "node:fs";

/**
 * Server-only: the secrets that the Mac app writes to APP_SECRETS_FILE.
 *
 * Any process of the same user can read another process's environment
 * (KERN_PROCARGS2), so the Mac app passes Next.js only the path of a JSON file
 * with AUTH_SECRET and BACKEND_AUTH_SECRET (SKY-1182). The values win over the
 * env vars and stay out of process.env. Hosted deploys set no APP_SECRETS_FILE,
 * so they keep the env vars.
 */

/**
 * Read the string values of the JSON object in ``file``.
 *
 * A missing, unreadable or damaged file gives no values, and a value that is not
 * a string is skipped, so the env vars still apply. This module loads with
 * auth.ts, and a throw here would stop every page, sign-in included.
 */
export function readSecretsFile(file: string | undefined): Record<string, string> {
  if (!file) return {};
  let data: unknown;
  try {
    data = JSON.parse(readFileSync(file, "utf8"));
  } catch (error) {
    // Never log the parser's message: V8 quotes the text near the error, which can be part of a secret.
    const reason = error instanceof SyntaxError ? "invalid JSON" : ((error as NodeJS.ErrnoException).code ?? "read error");
    console.error(`APP_SECRETS_FILE ${file} cannot be read: ${reason}`);
    return {};
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    console.error(`APP_SECRETS_FILE ${file} is not a JSON object`);
    return {};
  }
  return Object.fromEntries(
    Object.entries(data).filter((entry): entry is [string, string] => typeof entry[1] === "string"),
  );
}

/** Pick the shared backend secret: the file, then the env, for BACKEND_AUTH_SECRET and then AUTH_SECRET. */
export function pickBackendAuthSecret(
  file: Record<string, string>,
  env: Record<string, string | undefined>,
): string | undefined {
  return file.BACKEND_AUTH_SECRET ?? env.BACKEND_AUTH_SECRET ?? file.AUTH_SECRET ?? env.AUTH_SECRET;
}

export const fileSecrets = readSecretsFile(process.env.APP_SECRETS_FILE);

/** The shared secret for backend bearer tokens and the internal /auth calls, or undefined when none is set. */
export const backendAuthSecret = pickBackendAuthSecret(fileSecrets, process.env);
