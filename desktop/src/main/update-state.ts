/** How much of the update zip has arrived. `total` is null when the server sends no size. */
export type UpdateProgress = { received: number; total: number | null; secondsLeft: number | null };

/** As in T3, the user chooses tested versions or early ones. */
export type UpdateChannel = "stable" | "preview";

/** Why the build of the other channel cannot replace this one: it does not know a change of the database, or it does not say. */
export type SwitchBlock = { version: string; reason: "database" | "unknown" };

export type UpdateState =
  | { kind: "current" }
  | { kind: "checking" }
  | { kind: "available"; version: string }
  | { kind: "downloading"; version: string; progress: UpdateProgress | null }
  | { kind: "ready"; version: string }
  | { kind: "installing"; version: string }
  | { kind: "failed"; version: string | null; step: "check" | "download" | "install" };

/** Everything the page shows about the update of this app. */
export type UpdateSnapshot = {
  state: UpdateState;
  /** The version that runs now. */
  version: string;
  /** When the last successful check ended, or null before the first one. */
  checkedAt: number | null;
  /** The versions that the app looks for, or null when there is no choice. */
  channel: UpdateChannel | null;
  /** What the found version changes, one line each. */
  notes: string[];
  /** The organization whose policy turns the updates off. */
  managedBy?: string;
  /** The organization whose policy turns only the preview versions off. */
  previewOffBy?: string;
  /** The build of the chosen channel that cannot open the databases of this one. */
  switchBlock?: SwitchBlock;
};

export type UpdateEvent =
  | { type: "check" }
  | { type: "none"; at: number; switchBlock?: SwitchBlock }
  | { type: "found"; at: number; version: string; notes: string[] }
  | { type: "download" }
  | { type: "progress"; progress: UpdateProgress }
  | { type: "downloaded" }
  | { type: "install" }
  | { type: "channel"; channel: UpdateChannel; dropsReady?: boolean }
  | { type: "error" };

/** The channel of a version, the same rule as in T3 (`desktopUpdateChannelOf`). */
export function channelOf(version: string): UpdateChannel {
  return /^[^-+]+-preview\.\d{8}\.\d+$/.test(version) ? "preview" : "stable";
}

/** The first snapshot of an app that can update. */
export function firstSnapshot(version: string): UpdateSnapshot {
  return { state: { kind: "current" }, version, checkedAt: null, channel: null, notes: [] };
}

/** True when the found version can download now, also after a failed download. */
export function canDownload(state: UpdateState): state is UpdateState & { version: string } {
  return state.kind === "available" || (state.kind === "failed" && state.step === "download");
}

/** True when the downloaded version can install now, also after a failed install. */
export function canInstall(state: UpdateState): state is UpdateState & { version: string } {
  return state.kind === "ready" || (state.kind === "failed" && state.step === "install");
}

/**
 * The snapshot after one updater event. An event that does not fit the
 * current state changes nothing, and returns the same object.
 */
export function nextSnapshot(now: UpdateSnapshot, event: UpdateEvent): UpdateSnapshot {
  const { state } = now;
  const to = (next: UpdateState): UpdateSnapshot => ({ ...now, state: next });
  switch (event.type) {
    case "check":
      // A found or downloaded update stays: a check must not take the download or the restart away.
      if (state.kind === "available" || state.kind === "downloading" || state.kind === "installing" || canInstall(state)) return now;
      return { ...to({ kind: "checking" }), notes: [] };
    case "none":
      if (state.kind !== "checking" && state.kind !== "available" && state.kind !== "downloading") return now;
      return { ...to({ kind: "current" }), checkedAt: event.at, notes: [], switchBlock: event.switchBlock };
    case "found":
      // The app asks for the newest build again when a download starts.
      if (state.kind === "downloading") return { ...to({ ...state, version: event.version }), checkedAt: event.at, notes: event.notes };
      if (state.kind !== "checking" && state.kind !== "available") return now;
      return { ...to({ kind: "available", version: event.version }), checkedAt: event.at, notes: event.notes, switchBlock: undefined };
    case "download":
      return canDownload(state) ? to({ kind: "downloading", version: state.version, progress: null }) : now;
    case "progress":
      return state.kind === "downloading" ? to({ ...state, progress: event.progress }) : now;
    case "downloaded":
      return state.kind === "downloading" ? to({ kind: "ready", version: state.version }) : now;
    case "install":
      return canInstall(state) ? to({ kind: "installing", version: state.version }) : now;
    case "channel":
      if (state.kind === "downloading" || state.kind === "installing") return now;
      // A build that Squirrel already has installs on the next quit, so a new channel cannot take it back.
      if (state.kind === "checking" || (canInstall(state) && !event.dropsReady)) return { ...now, channel: event.channel, switchBlock: undefined };
      return { ...to({ kind: "current" }), channel: event.channel, checkedAt: null, notes: [], switchBlock: undefined };
    case "error":
      if (state.kind === "checking") return to({ kind: "failed", version: null, step: "check" });
      if (state.kind === "downloading") return to({ kind: "failed", version: state.version, step: "download" });
      if (state.kind === "installing") return to({ kind: "failed", version: state.version, step: "install" });
      return now;
  }
}

const MAX_NOTES = 8;
const MAX_NOTE_LENGTH = 220;
const ENTITIES: Record<string, string> = { amp: "&", apos: "'", gt: ">", lt: "<", nbsp: " ", quot: '"' };

function decodeEntities(text: string): string {
  return text.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (whole, name: string) => {
    if (!name.startsWith("#")) return ENTITIES[name.toLowerCase()] ?? whole;
    const code = /^#x/i.test(name) ? Number.parseInt(name.slice(2), 16) : Number.parseInt(name.slice(1), 10);
    return code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : whole;
  });
}

/** The lines of the feed's release notes that say what changed, without markup, credits and links. */
export function releaseNotes(raw: string | undefined): string[] {
  if (!raw) return [];
  const text = decodeEntities(
    raw
      .replace(/<br\s*\/?>|<\/(?:p|li|h[1-6]|ul|ol|div)>/gi, "\n")
      .replace(/<li[^>]*>/gi, "- ")
      .replace(/<h[1-6][^>]*>/gi, "# ")
      .replace(/<[^>]+>/g, "")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/\*\*|__/g, ""),
  );
  const notes: string[] = [];
  for (const line of text.split(/\r?\n/)) {
    const note = line.trim().replace(/^(?:[-*•]|\d+\.)\s+/, "").replace(/\s+/g, " ").trim();
    const lower = note.toLowerCase().replace(/^#+\s*/, "");
    if (lower.startsWith("new contributors") || lower.startsWith("full changelog")) break;
    if (!note || note.startsWith("#") || /^what.?s changed/.test(lower)) continue;
    if (lower.startsWith("compare: ") || lower.includes("/compare/")) continue;
    notes.push(note.length > MAX_NOTE_LENGTH ? `${note.slice(0, MAX_NOTE_LENGTH - 3)}...` : note);
    if (notes.length === MAX_NOTES) break;
  }
  return notes;
}
