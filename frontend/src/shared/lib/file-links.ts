/** Where a file path in a chat message or a rendered file points, relative to the project folder. */

export interface FileLinkBase {
  /** The project folder on this computer, or null for a hosted repository. */
  folder: string | null;
  /** Whether the project is known to hold this path. */
  has: (path: string) => boolean;
  /** The folder of the file that holds the link, from the project root; "" is the root. */
  from?: string;
}

export interface FileLinkPath {
  /** The path from the project root, or the path as written when it is outside. */
  path: string;
  /** The path is inside the project folder. */
  inside: boolean;
  /** The absolute path, when it is known. */
  full: string | null;
}

// A drive and its separator. `x://` stays a web address.
const DRIVE = /^[a-z]:(?=\\|\/(?!\/))/i;

/** Whether a link target starts at a Windows drive. Markdown encodes a backslash in it. */
export const isDriveHref = (href: string) => DRIVE.test(href.replace(/^([a-z]:)%5C/i, "$1\\"));

/** Write a Windows path with `/`. A run of backslashes is one separator. */
const withSlashes = (path: string) => path.replace(/\\[\\/]*/g, "/");

/** The file name in a path. A backslash separates only in a Windows path; elsewhere a name can hold one. */
export function baseName(path: string): string {
  const windows = DRIVE.test(path) || path.startsWith("\\\\");
  return path.slice(Math.max(path.lastIndexOf("/"), windows ? path.lastIndexOf("\\") : -1) + 1);
}

/** Resolve `.` and `..`; null when the path leaves its root. */
function normal(path: string): string | null {
  const out: string[] = [];
  for (const part of path.split("/")) {
    if (!part || part === ".") continue;
    if (part !== "..") out.push(part);
    else if (out.pop() === undefined) return null;
  }
  return out.join("/");
}

/**
 * Find the project file that a path names.
 *
 * Args:
 *   raw: The path as the message wrote it: relative, absolute or from `~`. In a Windows
 *     folder, a backslash separates too.
 *   base: The project, and the folder of the file that holds the link.
 *
 * Returns:
 *   The path from the project root. A path that leaves the project is not `inside`.
 */
export function resolveFileLink(raw: string, base: FileLinkBase): FileLinkPath {
  const windows = base.folder !== null && DRIVE.test(base.folder);
  const folder = (windows ? withSlashes(base.folder!) : base.folder)?.replace(/\/+$/, "") ?? null;
  // A full Windows path keeps the separator of the folder, or of the path itself.
  const native = (path: string) =>
    (windows ? base.folder! : raw).includes("\\") ? path.replaceAll("/", "\\") : path;
  const inside = (path: string, full: string | null = null): FileLinkPath => ({
    path,
    inside: true,
    full: folder ? (windows ? native(`${folder}/${path}`) : `${folder}/${path}`) : full,
  });
  const home = folder
    ? /^(?:\/(?:Users|home)|[A-Za-z]:\/[Uu]sers)\/[^/]+/.exec(folder)?.[0]
    : undefined;
  const written = windows || DRIVE.test(raw) ? withSlashes(raw) : raw;
  const text = written.startsWith("~/") && home ? home + written.slice(1) : written;
  const drive = DRIVE.exec(text)?.[0] ?? "";
  if (!drive && !text.startsWith("/") && !text.startsWith("~/")) {
    const near = base.from ? normal(`${base.from}/${text}`) : null;
    if (near && base.has(near)) return inside(near);
    const path = normal(text);
    if (path) return inside(path);
    // A `..` that leaves the root can still be right from the file that holds the link.
    return near ? inside(near) : { path: raw, inside: false, full: null };
  }
  const path = normal(text.slice(drive.length));
  let full = raw;
  if (path && drive) full = native(`${drive}/${path}`);
  // A network path (`\\server`) keeps its form.
  else if (path && text.startsWith("/") && !raw.startsWith("\\")) full = `/${path}`;
  const outside = { path: raw, inside: false, full };
  if (!path) return outside;
  if (folder) {
    const parts = `${drive}/${path}`.split("/");
    const depth = folder.split("/").length;
    const head = parts.slice(0, depth).join("/");
    // Windows ignores letter case in a path.
    const same = windows ? head.toLowerCase() === folder.toLowerCase() : head === folder;
    return same && parts.length > depth ? inside(parts.slice(depth).join("/")) : outside;
  }
  // A hosted agent names a file by its place in the sandbox. The longest tail
  // that the repository holds is that file.
  const parts = path.split("/");
  for (let i = 0; i < parts.length; i++) {
    const tail = parts.slice(i).join("/");
    if (base.has(tail)) return inside(tail, full);
  }
  return outside;
}

/**
 * Read a Markdown link's target as a file path with an optional line.
 *
 * Args:
 *   href: The link target, such as `src/app.ts:42`, `docs/plan.md#L7` or `C:/app/main.py`.
 *
 * Returns:
 *   The path and line, or null for a web address, an anchor or an app page.
 */
export function parseFileHref(href: string): { path: string; line: number | null } | null {
  if (!href || href.startsWith("#") || href.startsWith("//")) return null;
  const drive = isDriveHref(href);
  if (!drive && /^[a-z][a-z\d+.-]*:\D/i.test(href)) return null;
  const m =
    /^([^?#]+?)(?::(\d+)(?:[-:]\d+)?)?(?:#(?:L(\d+)(?:C\d+)?(?:-L?\d+(?:C\d+)?)?|.*))?$/.exec(href);
  if (!m?.[1]) return null;
  let path: string;
  try {
    // Decoded after the split: an encoded `#` or `?` is part of the name.
    path = decodeURIComponent(m[1]);
  } catch {
    return null;
  }
  if (!/[^/]\.\w+$/.test(drive ? withSlashes(path) : path)) return null;
  const line = m[2] ?? m[3];
  return { path, line: line ? Number(line) : null };
}
