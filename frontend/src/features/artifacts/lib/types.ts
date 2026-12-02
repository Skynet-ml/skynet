/** The artifact types, as the `/artifacts` routes return them (SKY-1046). */

export type ArtifactKind =
  | "markdown"
  | "code"
  | "html"
  | "svg"
  | "diagram"
  | "react"
  | "component_view"
  | "app";

export interface Artifact {
  id: string;
  /** The chat that made it; null after that chat is deleted. */
  conversation_id: string | null;
  kind: ArtifactKind;
  title: string;
  dataset_id: string | null;
  budget_cap_cents: number | null;
  latest_version: number;
  /** The latest version's content. */
  content: string;
  created_at: string;
  updated_at: string;
}

/** One row of the workspace list: an artifact from any chat, without its content. */
export interface ArtifactSummary {
  id: string;
  /** The chat that made it; null after that chat is deleted. */
  conversation_id: string | null;
  conversation_title: string | null;
  kind: ArtifactKind;
  title: string;
  latest_version: number;
  created_at: string;
  updated_at: string;
}

export interface ArtifactVersion {
  artifact_id: string;
  number: number;
  content: string;
  /** The chat message that made this version, or null. */
  message_id: string | null;
  created_at: string;
}

/** One page of the artifact's dataset, from the bridge's `data.read` (SKY-1049). */
export interface BridgeDataPage {
  dataset_id: string;
  columns: string[];
  /** `rev` is the row's revision; a write sends it back. */
  rows: Array<{ id: number; rev: string; values: Record<string, unknown> }>;
  total: number;
  offset: number;
  limit: number;
}

export interface BridgeWriteResult {
  written: number;
  columns: string[];
  created_columns: string[];
  /** The new revision of each written row, by row id. */
  revs: Record<string, string>;
}

/** The answer of the bridge's `model.call` and the budget after it (SKY-1050). */
export interface BridgeModelCallResult {
  text: string;
  spent_cents: number;
  cap_cents: number;
}

export interface BridgeStorageValue {
  key: string;
  found: boolean;
  value: unknown;
}

export interface BridgeStorageWrite {
  key: string;
  bytes_used: number;
}

const KINDS: ReadonlySet<string> = new Set<ArtifactKind>([
  "markdown",
  "code",
  "html",
  "svg",
  "diagram",
  "react",
  "component_view",
  "app",
]);

/** Whether a string is an artifact kind. */
export function isArtifactKind(value: unknown): value is ArtifactKind {
  return typeof value === "string" && KINDS.has(value);
}

/** The kinds that a user can share; hardening views and static kinds cannot (SKY-1057). */
const SHAREABLE: ReadonlySet<string> = new Set<ArtifactKind>(["component_view", "html", "react", "app"]);

/** Whether an artifact of this kind can be shared. */
export function isShareable(kind: string): boolean {
  return SHAREABLE.has(kind);
}

/** One saved UI of the caller's library (SKY-1057). `shared_by` is null for the caller's own UI. */
export interface LibraryEntry {
  id: string;
  kind: ArtifactKind;
  title: string;
  latest_version: number;
  shared_by: string | null;
  columns: string[];
  created_at: string;
  updated_at: string;
}

export interface LibrarySaveResult {
  result: "saved" | "library_full";
  entry: LibraryEntry | null;
  limit: number;
}

/** What the code of a shared UI does, for its setup stage. */
export interface SetupReport {
  reads_data: boolean;
  writes_data: boolean;
  columns: string[];
  storage: boolean;
  model_calls: boolean;
  jobs: boolean;
  network: boolean;
  connectors: string[];
  /** The code builds calls at run time, so it may use any capability. */
  dynamic: boolean;
}

/** The setup stage of an artifact. `state` is null when the artifact did not come from a share. */
export interface ArtifactSetup {
  artifact_id: string;
  state: "pending" | "confirmed" | null;
  network_enabled: boolean;
  report: SetupReport;
}

export interface LibraryOpenResult {
  result: "opened" | "columns_do_not_fit";
  missing_columns: string[];
  artifact: {
    id: string;
    conversation_id: string | null;
    kind: ArtifactKind;
    title: string;
    dataset_id: string | null;
    latest_version: number;
  } | null;
  setup: ArtifactSetup | null;
}

/** A share the caller sent, as its owner sees it. */
export interface SentShare {
  id: string;
  recipient_email: string;
  version_number: number;
  status: string;
  created_at: string;
  responded_at: string | null;
}

/** A pending share the caller received. `update` means the caller already has this UI. */
export interface ReceivedShare {
  id: string;
  shared_by: string;
  kind: ArtifactKind;
  title: string;
  version_number: number;
  update: boolean;
  created_at: string;
}

/** The state of one version of an app artifact, from the runtime routes (SKY-1055). */
export interface ArtifactRuntimeState {
  state: "building" | "built" | "build_failed" | "stopped";
  version: number;
  network: boolean;
  error_code: string | null;
  /** The end of the build log after a failure. */
  log_tail: string | null;
  /** The API path of the built bundle's files, with a short ticket. The frame's relative URLs resolve against it. */
  frame_path: string | null;
  /** The built bundle's `index.html`, which the pane shows in its sandboxed frame. */
  entry_html: string | null;
}

/** Whether an app artifact's manifest turns on its network. Content that does not parse has none. */
export function appNetworkOn(content: string): boolean {
  try {
    const data: unknown = JSON.parse(content);
    const manifest = (data as { manifest?: { network?: unknown } } | null)?.manifest;
    return manifest?.network === true;
  } catch {
    return false;
  }
}
