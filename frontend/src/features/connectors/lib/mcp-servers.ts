/** The backend's rule for a connector name. */
export const NAME_RE = /^[a-z][a-z0-9_-]{0,39}$/;
export const ENV_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

/** True for an HTTPS URL with no query, fragment or credentials, like the backend rule. */
export function isValidMcpUrl(raw: string): boolean {
  if (raw.length > 2048) return false;
  try {
    const url = new URL(raw);
    return (
      url.protocol === "https:" &&
      !!url.hostname &&
      !url.search &&
      !url.hash &&
      !raw.includes("?") &&
      !raw.includes("#") &&
      !url.username &&
      !url.password
    );
  } catch {
    return false;
  }
}

/** True for a URL that a local server can have: HTTP or HTTPS with no user name. */
export function isValidLocalUrl(raw: string): boolean {
  // URL also takes "http:host"; the backend needs "//" before the host.
  if (!/^https?:\/\//i.test(raw)) return false;
  try {
    const url = new URL(raw);
    // URL drops an empty user name ("http://@host"); the backend refuses any "@" in that part.
    const authority = raw.replace(/^https?:\/\//i, "").split(/[/?#]/)[0] ?? "";
    return (
      (url.protocol === "http:" || url.protocol === "https:") &&
      !!url.hostname &&
      !authority.includes("@")
    );
  } catch {
    return false;
  }
}

/** The host of a server URL, or the URL itself when it does not parse. */
export function serverHost(serverUrl: string): string {
  try {
    return new URL(serverUrl).host;
  } catch {
    return serverUrl;
  }
}

/** A valid connector name from any text, or an empty string when nothing is left of it. */
function slug(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^[^a-z]+|-+$/g, "")
    .slice(0, 40);
}

/** A free name for a pasted URL, from its host: ``https://mcp.linear.app/mcp`` gives ``linear``. */
export function nameFromUrl(raw: string, taken: ReadonlySet<string>): string {
  if (!isValidMcpUrl(raw)) return "";
  const labels = new URL(raw).hostname.split(".");
  const base = slug(labels.length > 1 ? labels[labels.length - 2]! : labels[0]!).slice(0, 36);
  if (!base) return "";
  if (!taken.has(base)) return base;
  let next = 2;
  while (taken.has(`${base}-${next}`)) next += 1;
  return `${base}-${next}`;
}
