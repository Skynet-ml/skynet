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

/** Read the JSON object of strings in ``file``, or return no values when no file is named. */
export function readSecretsFile(file: string | undefined): Record<string, string> {
  if (!file) return {};
  const data: unknown = JSON.parse(readFileSync(file, "utf8"));
  if (!data || typeof data !== "object" || Array.isArray(data) || !Object.values(data).every((v) => typeof v === "string")) {
    throw new Error(`APP_SECRETS_FILE ${file} is not a JSON object of strings`);
  }
  return data as Record<string, string>;
}

export const fileSecrets = readSecretsFile(process.env.APP_SECRETS_FILE);

/** The shared secret for backend bearer tokens and the internal /auth calls, or undefined when none is set. */
export const backendAuthSecret =
  fileSecrets.BACKEND_AUTH_SECRET ?? process.env.BACKEND_AUTH_SECRET ?? fileSecrets.AUTH_SECRET ?? process.env.AUTH_SECRET;
