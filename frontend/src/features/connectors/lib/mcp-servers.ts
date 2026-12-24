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

/** One server of a pasted configuration. No field holds a header value or an environment value. */
export type ImportedServer = { name: string; label: string } & (
  | { kind: "url"; url: string }
  | { kind: "command"; command: string; args: string[]; env: string[] }
  /** Its address or command holds what looks like a key, so the user adds it by hand. */
  | { kind: "secret" }
  | { kind: "unsupported" }
);

const SECRET_FLAG = /^--?[\w-]*(key|token|secret|password|passwd|auth|credential|header)[\w-]*$/i;
const RANDOM_TEXT = /^(?=.*\d)(?=.*[a-z])[\w-]{24,}$/i;

/** True when a command line holds what looks like a key. It may refuse too much, never show a key. */
function holdsSecret(parts: readonly string[]): boolean {
  const words = parts.flatMap((part) => part.split(/\s+/)).filter(Boolean);
  return words.some((word, i) => {
    const next = words[i + 1];
    return (
      (SECRET_FLAG.test(word) && next !== undefined && !next.startsWith("-")) ||
      (word.includes("=") && SECRET_FLAG.test(word.split("=")[0]!)) ||
      /^[A-Za-z_]\w*=./.test(word) ||
      /^(authorization:|bearer$)/i.test(word) ||
      /:\/\/[^/]*@/.test(word) ||
      /[?&][^=]+=/.test(word) ||
      word.split(/[/=:,.]/).some((piece) => RANDOM_TEXT.test(piece))
    );
  });
}

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function readServer(label: string, entry: Record<string, unknown>): ImportedServer {
  const base = { name: slug(label), label };
  if (!base.name) return { ...base, kind: "unsupported" };
  const url = [entry.url, entry.serverUrl, entry.httpUrl].find((v) => typeof v === "string");
  if (typeof url === "string") {
    if (!isValidLocalUrl(url)) return { ...base, kind: "unsupported" };
    return holdsSecret([url]) ? { ...base, kind: "secret" } : { ...base, kind: "url", url };
  }
  const args = entry.args ?? [];
  if (
    typeof entry.command !== "string" ||
    !entry.command.trim() ||
    !Array.isArray(args) ||
    !args.every((arg): arg is string => typeof arg === "string")
  )
    return { ...base, kind: "unsupported" };
  if (holdsSecret([entry.command, ...args])) return { ...base, kind: "secret" };
  const env = isObject(entry.env) ? Object.keys(entry.env).filter((n) => ENV_NAME_RE.test(n)) : [];
  return { ...base, kind: "command", command: entry.command, args, env };
}

/**
 * Read the servers of a pasted MCP configuration: an ``mcpServers`` or
 * ``servers`` object, or the object inside it. Header and environment values
 * are dropped here, so they never reach the screen or a request.
 *
 * Returns null when the text is not such a configuration.
 */
export function parseMcpConfig(text: string): ImportedServer[] | null {
  let root: unknown;
  try {
    root = JSON.parse(text);
  } catch {
    return null;
  }
  if (!isObject(root)) return null;
  const map = root.mcpServers ?? root.servers ?? root;
  if (!isObject(map)) return null;
  const entries = Object.entries(map).filter((e): e is [string, Record<string, unknown>] =>
    isObject(e[1]),
  );
  const servers = entries.map(([label, entry]) => readServer(label, entry));
  return servers.some((server) => server.kind !== "unsupported") ? servers : null;
}
