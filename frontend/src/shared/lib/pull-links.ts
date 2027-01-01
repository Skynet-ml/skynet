/**
 * What a web link says about a pull request or a commit: its tab, comment, file, lines and commit.
 * The rules are those of the T3 engine, for the link shapes of GitHub, GitLab, Gitea, Bitbucket and Azure DevOps.
 */

type Side = "left" | "right";

export interface LinkedLines {
  start: number;
  side: Side;
  end: number;
  endSide: Side;
  /** The line on the old side of a GitLab link. The link means it when the change removed that line. */
  oldLine?: number;
}

export type PullTarget =
  | { kind: "code" | "commits" | "checks" | "artifacts" }
  /** `digest` is the hash of the file's path. */
  | { kind: "diff"; digest: string; range: LinkedLines | null }
  | { kind: "timeline" | "summary"; anchor: string };

const PULL =
  /^\/.+?\/(?:-\/)?(?:pull|pulls|merge_requests|pull-requests|pullrequest)\/\d+(?=\/|$)/i;
const COMMIT_PATHS = [
  /^\/[^/]+\/[^/]+\/(?:commit|pull\/\d+\/(?:commits|changes))\/([0-9a-f]+)\/?$/i,
  /^\/(?!groups\/)[^/]+(?:\/[^/]+)+\/-\/commit\/([0-9a-f]+)\/?$/i,
  /^\/[^/]+\/[^/]+\/(?:commits|pull-requests\/\d+\/commits)\/([0-9a-f]+)\/?$/i,
];
const COMMIT_ID = /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/i;

function parse(link: string): URL | null {
  if (!URL.canParse(link)) return null;
  const url = new URL(link);
  return url.protocol === "https:" || url.protocol === "http:" ? url : null;
}

function hashOf(link: string | null | undefined): string {
  const url = link ? parse(link) : null;
  try {
    return url ? decodeURIComponent(url.hash.slice(1)) : "";
  } catch {
    return "";
  }
}

/** The address of the pull request itself, without a tab, a query or an anchor. Null for any other link. */
export function pullBase(link: string): string | null {
  const url = parse(link);
  const path = url && PULL.exec(url.pathname)?.[0];
  return path ? `${url.origin}${path}` : null;
}

const CHECKOUT_COMMAND =
  /^(?:gh\s+(?:pr\s+(?:checkout|co)|co)|glab\s+mr\s+checkout|(?:(?:fj|gt)\s+pr|tea\s+(?:pr|pulls?))\s+(?:checkout|co)|az\s+repos\s+pr\s+checkout\s+(?:--id|-i)|cafe\s+pr\s+checkout)\s+(\S+)$/i;

/** The pull request that a text names: its link, its number, or a command that checks it out. Null for other text. */
export function pullReference(text: string): string | null {
  const typed = text.trim();
  const named = (CHECKOUT_COMMAND.exec(typed)?.[1] ?? typed).replace(/^(["'])(.+)\1$/, "$2");
  const number = /^#?(\d+)$/.exec(named)?.[1];
  if (number) return Number.isSafeInteger(Number(number)) && Number(number) > 0 ? number : null;
  return pullBase(named);
}

/** The complete id of the commit that a link opens. A short id is not enough to find one commit. */
export function linkedCommit(link: string): string | null {
  const path = parse(link)?.pathname ?? "";
  const id = COMMIT_PATHS.map((shape) => shape.exec(path)?.[1]).find(Boolean);
  return id && COMMIT_ID.test(id) ? id.toLowerCase() : null;
}

/** The commit that a pull request link shows in the Code tab. */
export function pullCommit(link: string): string | null {
  const url = parse(link);
  if (!url) return null;
  const id = /\/-\/merge_requests\/\d+\/diffs\/?$/i.test(url.pathname)
    ? url.searchParams.get("commit_id")
    : /\/(?:(?:pulls?|pull-requests)\/\d+\/commits|pull\/\d+\/changes)\/([a-f0-9]+)\/?$/i.exec(
        url.pathname,
      )?.[1];
  return id && COMMIT_ID.test(id) ? id.toLowerCase() : null;
}

function tabOf({ pathname, searchParams }: URL, artifacts: boolean): PullTarget | null {
  if (/\/pullrequest\/\d+\/?$/i.test(pathname))
    return searchParams.get("_a")?.toLowerCase() === "files" ? { kind: "code" } : null;
  const [, tab, rest = ""] =
    /\/(?:pulls?|pull-requests|-\/merge_requests)\/\d+\/([a-z]+)(?:\/(.*))?$/i.exec(pathname) ?? [];
  switch (tab?.toLowerCase()) {
    case "files":
    case "changes":
    case "diffs":
    case "diff":
      return { kind: "code" };
    case "commits":
      if (!rest) return { kind: "commits" };
      return COMMIT_ID.test(rest.replace(/\/$/, "")) ? { kind: "code" } : null;
    case "checks":
    case "pipelines":
      return rest ? null : { kind: "checks" };
    case "artifacts":
      return artifacts ? { kind: "artifacts" } : null;
    default:
      return null;
  }
}

const isLine = (line: number) => Number.isSafeInteger(line) && line >= 1;

function oneLine(start: number, side: Side, oldLine = 0): LinkedLines | null {
  if (!isLine(start)) return null;
  return { start, side, end: start, endSide: side, ...(isLine(oldLine) && { oldLine }) };
}

/** GitLab names a line `<sha1 of the path>_<old>_<new>`, or `line_<start of the sha1>_<old>` or `_A<new>`. */
function gitLabTarget(anchor: string, file: string | null): PullTarget | null {
  const short = /^line_([a-f0-9]{9})_(A?)(\d+)$/i.exec(anchor);
  if (short)
    return {
      kind: "diff",
      digest: short[1]!.toLowerCase(),
      range: oneLine(Number(short[3]), short[2] ? "right" : "left"),
    };
  const code = /^(?:diff-content-)?([a-f0-9]{40})(?:_(\d+)_(\d+))?$/i.exec(anchor);
  const digest = code?.[1] ?? (!anchor && file && /^[a-f0-9]{40}$/i.test(file) ? file : null);
  if (!digest) return null;
  const [before, after] = [Number(code?.[2]), Number(code?.[3])];
  const range =
    code?.[2] === undefined
      ? null
      : // A deleted file has no new side, so its new number is 0.
        after === 0
        ? oneLine(before, "left")
        : oneLine(after, "right", before);
  return { kind: "diff", digest: digest.toLowerCase(), range };
}

const plain = (anchor: string) =>
  anchor
    .toLowerCase()
    .replace(/^(?:r|discussion-diff-)(\d+)(?:[lr]\d+(?:-[lr]\d+)?)?$/, "discussion_r$1");

/**
 * The part of a pull request that a link names. Null when it names only the pull request.
 *
 * Args:
 *   artifacts: False when the pull request has no Artifacts tab.
 */
export function pullTarget(link: string, artifacts = true): PullTarget | null {
  const url = parse(link);
  if (!url) return null;
  const tab = tabOf(url, artifacts);
  const anchor = hashOf(link);
  const gitLab = /\/-\/merge_requests\/\d+(?:\/|$)/i.test(url.pathname);
  if (gitLab) {
    const inDiffs = /\/diffs\/?$/i.test(url.pathname);
    const found = gitLabTarget(anchor, inDiffs ? url.searchParams.get("file") : null);
    if (found) return found;
  }
  if (!anchor) return tab;
  const diff =
    /^diff-([a-f0-9]{9}|[a-f0-9]{32}|[a-f0-9]{40}|[a-f0-9]{64})(?:([LR])(\d+)(?:-([LR])(\d+))?)?$/i.exec(
      anchor,
    );
  if (diff) {
    const [, digest, from, first, to = from, last = first] = diff;
    if (!from) return { kind: "diff", digest: digest!.toLowerCase(), range: null };
    const [start, end] = [Number(first), Number(last)];
    if (!isLine(start) || !isLine(end)) return tab;
    const side = (letter?: string): Side => (letter?.toUpperCase() === "L" ? "left" : "right");
    return {
      kind: "diff",
      digest: digest!.toLowerCase(),
      range: { start, side: side(from), end, endSide: side(to) },
    };
  }
  if (
    (gitLab && /^note_\d+$/i.test(anchor)) ||
    /^(?:(?:issuecomment-|pullrequestreview-|discussion_r|r|commitcomment-|event-|comment-)\d+|discussion-diff-\d+(?:[LR]\d+(?:-[LR]\d+)?)?)$/i.test(
      anchor,
    )
  )
    return { kind: "timeline", anchor: plain(anchor) };
  return tab ?? { kind: "summary", anchor };
}

interface Remark {
  id: string;
  createdAt: string;
  url?: string | null;
  /** The review that a line comment came with. */
  reviewUrl?: string | null;
}

/** The id of the comment that an anchor names. A review with no text of its own is its first line comment. */
export function linkedRemark(
  anchor: string,
  remarks: readonly Remark[],
  lineRemarks: readonly Remark[],
): string | null {
  const isIt = (link: string | null | undefined) => plain(hashOf(link)) === plain(anchor);
  const own = [...remarks, ...lineRemarks].find(({ url }) => isIt(url));
  if (own) return own.id;
  if (!anchor.startsWith("pullrequestreview-")) return null;
  const [first] = lineRemarks
    .filter(({ reviewUrl }) => isIt(reviewUrl))
    .sort((a, b) => Date.parse(a.createdAt) - Date.parse(b.createdAt));
  return first?.id ?? null;
}

const hex = (bytes: Uint8Array) =>
  [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");

/** The browser has no MD5, and old GitHub links name a file by it. */
function md5(input: Uint8Array): string {
  const size = (((input.length + 8) >> 6) + 1) * 64;
  const bytes = new Uint8Array(size);
  bytes.set(input);
  bytes[input.length] = 0x80;
  const view = new DataView(bytes.buffer);
  view.setUint32(size - 8, input.length * 8, true);
  const shifts = [7, 12, 17, 22, 5, 9, 14, 20, 4, 11, 16, 23, 6, 10, 15, 21];
  const state = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476];
  for (let at = 0; at < size; at += 64) {
    let [a, b, c, d] = state as [number, number, number, number];
    for (let n = 0; n < 64; n += 1) {
      const round = n >> 4;
      const mix = [(b & c) | (~b & d), (d & b) | (~d & c), b ^ c ^ d, c ^ (b | ~d)][round]!;
      const word = [n, 5 * n + 1, 3 * n + 5, 7 * n][round]! % 16;
      const add = Math.floor(Math.abs(Math.sin(n + 1)) * 2 ** 32);
      const sum = (a + mix + add + view.getUint32(at + word * 4, true)) | 0;
      const shift = shifts[round * 4 + (n % 4)]!;
      [a, d, c, b] = [d, c, b, (b + ((sum << shift) | (sum >>> (32 - shift)))) | 0];
    }
    [a, b, c, d].forEach((value, n) => {
      state[n] = (state[n]! + value) | 0;
    });
  }
  const out = new DataView(new ArrayBuffer(16));
  state.forEach((value, n) => out.setUint32(n * 4, value, true));
  return hex(new Uint8Array(out.buffer));
}

/** The path that a link's digest names. The length of the digest tells its hash. */
export async function linkedPath(digest: string, paths: readonly string[]): Promise<string | null> {
  const hash = async (path: string) => {
    const bytes = new TextEncoder().encode(path);
    if (digest.length === 32) return md5(bytes);
    const name = digest.length === 64 ? "SHA-256" : "SHA-1";
    return hex(new Uint8Array(await crypto.subtle.digest(name, bytes)));
  };
  const hashes = await Promise.all(paths.map(hash));
  return paths[hashes.findIndex((each) => each.startsWith(digest))] ?? null;
}

interface Line {
  kind: "same" | "add" | "del";
  oldNo?: number;
  newNo?: number;
}

/** The lines of a file's change that a link names; empty when the change does not show them. */
export function linkedLines<Of extends Line>(lines: readonly Of[], range: LinkedLines): Set<Of> {
  const removed = lines.find(({ kind, oldNo }) => kind === "del" && oldNo === range.oldLine);
  if (range.oldLine !== undefined && removed) return new Set([removed]);
  const find = (side: Side, no: number) =>
    lines.findIndex((line) =>
      side === "left"
        ? line.kind !== "add" && line.oldNo === no
        : line.kind !== "del" && line.newNo === no,
    );
  const ends = [find(range.side, range.start), find(range.endSide, range.end)].filter(
    (n) => n >= 0,
  );
  return ends.length ? new Set(lines.slice(Math.min(...ends), Math.max(...ends) + 1)) : new Set();
}
