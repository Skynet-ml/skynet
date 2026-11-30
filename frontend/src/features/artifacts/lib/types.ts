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
  conversation_id: string;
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

export interface ArtifactVersion {
  artifact_id: string;
  number: number;
  content: string;
  /** The chat message that made this version, or null. */
  message_id: string | number | null;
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

export interface BridgeStorageValue {
  key: string;
  found: boolean;
  value: unknown;
}

export interface BridgeStorageWrite {
  key: string;
  bytes_used: number;
}

/** The kinds this viewer draws; the others show their code only (SKY-1048). */
const STATIC_KINDS: ReadonlySet<ArtifactKind> = new Set([
  "markdown",
  "code",
  "html",
  "svg",
  "diagram",
  "react",
]);

/** Whether a string is an artifact kind. */
export function isArtifactKind(value: unknown): value is ArtifactKind {
  return (
    typeof value === "string" &&
    (STATIC_KINDS.has(value as ArtifactKind) || value === "component_view" || value === "app")
  );
}
