/** The backend's REPO_SECRET_NAME_PATTERN: an environment variable name. */
export const SECRET_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;

/** The backend's REPO_SECRET_HOST_PATTERN: an exact host, or `*.` and a suffix of two or more labels. */
const SECRET_HOST = /^(\*\.)?[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+$/;

/** Normalize a typed host as the server does: trimmed, lower case, no trailing dots. */
export function cleanSecretHost(host: string): string {
  return host.trim().replace(/\.+$/, "").toLowerCase();
}

/**
 * Whether the server takes a cleaned host: an exact host, or `*.` and a suffix
 * of two or more labels (`*.com` would reach a whole top-level domain). No regex.
 */
export function isSecretHost(host: string): boolean {
  return host.length <= 253 && SECRET_HOST.test(host);
}

/**
 * Read the secret name that a remote MCP `request_secret` link fills in
 * (`?settings=secrets&secret=NAME`, SKY-641). A link carries a name only;
 * anything that is not a valid name is ignored.
 */
export function secretNameFromSearch(search: string): string | null {
  const name = new URLSearchParams(search).get("secret");
  return name && SECRET_NAME.test(name) ? name : null;
}

/** Drop the `secret` parameter from a URL, so a reload does not fill the name in again. */
export function withoutSecretParam(href: string): string {
  const url = new URL(href);
  url.searchParams.delete("secret");
  return `${url.pathname}${url.search}${url.hash}`;
}
