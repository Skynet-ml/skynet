/**
 * The allowed hosts of a user secret, checked and matched as the server does.
 * Keep these rules in step with `clean_secret_host`, `secret_host_regex` and
 * `secret_host_matches` in backend/core/models/blackbox.py. The server stays
 * the authority; this copy only lets the form say no before a request.
 */

/** The backend's REPO_SECRET_HOST_PATTERN: an exact host, or `*.` and a suffix of two or more labels. */
const SECRET_HOST = /^(\*\.)?[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+$/;

/** An allowed host that starts with this is a regex that must match the whole host. */
export const SECRET_HOST_REGEX_PREFIX = "re:";
/** The most allowed hosts one secret may have. */
export const MAX_SECRET_HOSTS = 20;
const REGEX_MAX_CHARS = 200;
const REGEX_MAX_REPEATS = 3;
// The literal domain a regex must end with: two or more labels, each after an escaped dot.
const REGEX_DOMAIN = /(?:\\\.[a-z0-9-]{1,63}){2,}$/;

/** Normalize a typed entry as the server does: a host loses space, case and trailing dots; a regex only space. */
export function cleanSecretHost(entry: string): string {
  const trimmed = entry.trim();
  // Lower case would turn `\D` into `\d`, so a regex stays as written.
  if (trimmed.startsWith(SECRET_HOST_REGEX_PREFIX)) return trimmed;
  return trimmed.replace(/\.+$/, "").toLowerCase();
}

/**
 * Compile a `re:` entry, or return null when the server would refuse it. The
 * pattern must end with a literal domain such as `\.example\.com`, and the
 * shape rules keep a match fast: no quantifier on a group, at most three
 * quantifiers, and no lookaround.
 */
function hostRegex(entry: string): { regex: RegExp; domain: string } | null {
  const pattern = entry.slice(SECRET_HOST_REGEX_PREFIX.length);
  if (pattern.length > REGEX_MAX_CHARS || !/^[\x00-\x7f]*$/.test(pattern)) return null;
  const domain = REGEX_DOMAIN.exec(pattern);
  if (!domain) return null;
  // Escapes and character classes cannot repeat a group, so the shape checks skip them.
  const shape = pattern
    .replace(/\\./g, "x")
    .replace(/\[[^\]]*\]/g, "x")
    .replaceAll("(?:", "(");
  if (shape.includes("(?") || /\)[*+?{]/.test(shape)) return null;
  if ((shape.match(/[*+?{]/g) ?? []).length > REGEX_MAX_REPEATS) return null;
  try {
    return { regex: new RegExp(`^(?:${pattern})$`), domain: domain[0].replaceAll("\\.", ".").slice(1) };
  } catch {
    return null;
  }
}

/**
 * Whether the server takes a cleaned entry: an exact host, `*.` and a suffix
 * of two or more labels (`*.com` would reach a whole top-level domain), or
 * `re:` and a regex that follows the rules of `hostRegex`.
 */
export function isSecretHost(entry: string): boolean {
  if (entry.startsWith(SECRET_HOST_REGEX_PREFIX)) return hostRegex(entry) !== null;
  return entry.length <= 253 && SECRET_HOST.test(entry);
}

/**
 * Whether one allowed-host entry covers a lower-case host: equal for an exact
 * host, below the suffix for `*.suffix`, and a whole-host match that also ends
 * with the literal domain for `re:`.
 */
export function secretHostMatches(host: string, entry: string): boolean {
  if (entry.startsWith(SECRET_HOST_REGEX_PREFIX)) {
    const compiled = hostRegex(entry);
    return compiled !== null && host.endsWith(`.${compiled.domain}`) && compiled.regex.test(host);
  }
  return host === entry || (entry.startsWith("*.") && host.endsWith(entry.slice(1)));
}

/**
 * The allowed hosts as the server stores them: split on commas or spaces,
 * cleaned, in order, without repeats. A `re:` entry keeps its commas, such as
 * the one in `{1,3}`, and ends at a space.
 */
export function parseSecretHosts(text: string): string[] {
  const entries = (text.match(/re:\S+|[^\s,]+/g) ?? []).map((entry) => cleanSecretHost(entry.replace(/,+$/, "")));
  return [...new Set(entries.filter(Boolean))];
}
