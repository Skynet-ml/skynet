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
 *   raw: The path as the message wrote it: relative, absolute or from `~`.
 *   base: The project, and the folder of the file that holds the link.
 *
 * Returns:
 *   The path from the project root. A path that leaves the project is not `inside`.
 */
export function resolveFileLink(raw: string, base: FileLinkBase): FileLinkPath {
  const folder = base.folder?.replace(/\/+$/, "") ?? null;
  const inside = (path: string, full: string | null = null): FileLinkPath => ({
    path,
    inside: true,
    full: folder ? `${folder}/${path}` : full,
  });
  const home = folder ? /^\/(?:Users|home)\/[^/]+/.exec(folder)?.[0] : undefined;
  const text = raw.startsWith("~/") && home ? home + raw.slice(1) : raw;
  if (!text.startsWith("/") && !text.startsWith("~/")) {
    const near = base.from ? normal(`${base.from}/${text}`) : null;
    if (near && base.has(near)) return inside(near);
    const path = normal(text);
    if (path) return inside(path);
    // A `..` that leaves the root can still be right from the file that holds the link.
    return near ? inside(near) : { path: raw, inside: false, full: null };
  }
  const path = normal(text);
  const outside = {
    path: raw,
    inside: false,
    full: path && text.startsWith("/") ? `/${path}` : raw,
  };
  if (!path) return outside;
  if (folder)
    return `/${path}`.startsWith(`${folder}/`)
      ? inside(`/${path}`.slice(folder.length + 1))
      : outside;
  // A hosted agent names a file by its place in the sandbox. The longest tail
  // that the repository holds is that file.
  const parts = path.split("/");
  for (let i = 0; i < parts.length; i++) {
    const tail = parts.slice(i).join("/");
    if (base.has(tail)) return inside(tail, text.startsWith("/") ? `/${path}` : raw);
  }
  return outside;
}

/**
 * Read a Markdown link's target as a file path with an optional line.
 *
 * Args:
 *   href: The link target, such as `src/app.ts:42` or `docs/plan.md#L7`.
 *
 * Returns:
 *   The path and line, or null for a web address, an anchor or an app page.
 */
export function parseFileHref(href: string): { path: string; line: number | null } | null {
  if (!href || href.startsWith("#") || href.startsWith("//") || /^[a-z][a-z\d+.-]*:\D/i.test(href))
    return null;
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
  if (!/[^/]\.\w+$/.test(path)) return null;
  const line = m[2] ?? m[3];
  return { path, line: line ? Number(line) : null };
}
