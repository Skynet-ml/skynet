// Client for the artifact routes (SKY-1046), the bridge routes (SKY-1049),
// the Model block's budget route (SKY-1050), the Connectors block's grant route (SKY-1052)
// the job routes (SKY-1053) and the UI library and share routes (SKY-1057).
// Every artifact call and type of the frontend goes through this module.

import {
  apiUrl,
  fetchWithAuthRetry,
  type GeneralAccess,
  type LinkRole,
  type MemberRole,
  type ShareRole,
} from "@/shared/lib/api";
import type { ApiSource } from "@/shared/lib/api-route";
import type { ObjectSharingState } from "@/shared/ui/share-dialog";

import type { BridgeApi } from "./bridge-host";
import type { BridgeRowWrite, ModelEstimate } from "./bridge-protocol";
import type {
  Artifact,
  ArtifactRuntimeState,
  ArtifactSummary,
  ArtifactSetup,
  ArtifactVersion,
  BridgeDataPage,
  BridgeStorageValue,
  BridgeStorageWrite,
  BridgeWriteResult,
  LibraryEntry,
  LibraryOpenResult,
  LibrarySaveResult,
  ReceivedShare,
} from "./types";

/**
 * A failed artifact request. `status` is the HTTP status, 0 for a network
 * failure; `code` and `params` come from the route's error envelope.
 */
export class ArtifactApiError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly params?: Record<string, unknown>;

  constructor(status: number, code?: string, params?: Record<string, unknown>) {
    super(`artifact request failed (${status})`);
    this.status = status;
    this.code = code;
    this.params = params;
  }
}

async function call<T>(path: string, init: RequestInit = {}, source?: ApiSource): Promise<T> {
  const res = await fetchWithAuthRetry(apiUrl(path, source), init).catch(() => null);
  if (!res) throw new ArtifactApiError(0);
  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { code?: unknown; params?: unknown } | null;
    const params = body?.params && typeof body.params === "object" ? (body.params as Record<string, unknown>) : undefined;
    throw new ArtifactApiError(res.status, typeof body?.code === "string" ? body.code : undefined, params);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

function send(method: "POST" | "PUT" | "PATCH", body: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

const one = (id: string) => `/artifacts/${encodeURIComponent(id)}`;
const bridge = (id: string) => `${one(id)}/bridge`;

/** Rename an artifact; its versions and storage stay. */
export function renameArtifact(id: string, title: string): Promise<Artifact> {
  return call(one(id), send("PATCH", { title }));
}

/** Delete an artifact and all its versions. A saved library copy stays. */
export function deleteArtifact(id: string): Promise<void> {
  return call(one(id), { method: "DELETE" });
}

export function getArtifact(id: string): Promise<Artifact> {
  return call(one(id));
}

/** List the newest artifacts of the whole workspace, from every chat, the newest change first. */
export function listWorkspaceArtifacts(): Promise<ArtifactSummary[]> {
  return call("/artifacts");
}

/** Read one version of an artifact, numbered from 1. */
export function getArtifactVersion(id: string, number: number): Promise<ArtifactVersion> {
  return call(`${one(id)}/versions/${number}`);
}

/** Bind one of the caller's own datasets to an artifact, for its Data block. */
export function bindArtifactDataset(id: string, datasetId: string): Promise<{ dataset_id: string }> {
  return call(`${bridge(id)}/dataset`, send("PUT", { dataset_id: datasetId }));
}

/**
 * Set or raise the budget cap of an artifact. Only the chat's budget card
 * calls this; the frame's bridge has no method for it.
 */
export function setArtifactBudget(id: string, capCents: number): Promise<{ cap_cents: number; spent_cents: number }> {
  return call(`${bridge(id)}/budget`, send("PUT", { cap_cents: capCents }));
}

/**
 * Allow an artifact to use one of the user's connectors (SKY-1052). Only the
 * chat card calls this; the frame's bridge has no method for it.
 */
export function grantArtifactConnector(id: string, connector: string): Promise<{ connector: string }> {
  return call(`${bridge(id)}/connectors/grant`, send("PUT", { connector }));
}

/** The bridge routes, as the frame's host calls them. */
export const bridgeApi: BridgeApi = {
  dataRead: (id, params): Promise<BridgeDataPage> => call(`${bridge(id)}/data/read`, send("POST", params)),
  writeColumns: (id, rows: BridgeRowWrite[]): Promise<BridgeWriteResult> =>
    call(`${bridge(id)}/data/write_columns`, send("POST", { rows })),
  storageGet: (id, key): Promise<BridgeStorageValue> =>
    call(`${bridge(id)}/storage?key=${encodeURIComponent(key)}`),
  storageSet: (id, key, value): Promise<BridgeStorageWrite> =>
    call(`${bridge(id)}/storage`, send("PUT", { key, value })),
  modelCall: (id, params): Promise<{ text: string; spent_cents: number; cap_cents: number }> =>
    call(`${bridge(id)}/model/call`, send("POST", params)),
  modelEstimate: (id, params): Promise<ModelEstimate> => call(`${bridge(id)}/model/estimate`, send("POST", params)),
  connectorCall: (id, params): Promise<unknown> =>
    call(`${bridge(id)}/connectors/call`, send("POST", params)).then((body) => (body as { result: unknown }).result),
  jobStart: (id, spec): Promise<ArtifactJob> => call(`${bridge(id)}/jobs`, send("POST", spec)),
  jobStop: (id, jobId): Promise<ArtifactJob> =>
    call(`${bridge(id)}/jobs/${encodeURIComponent(jobId)}/stop`, { method: "POST" }),
  jobList: (id): Promise<ArtifactJob[]> => call(`${bridge(id)}/jobs`),
};

/** A background job of an artifact, as the job routes return it (SKY-1053). */
export interface ArtifactJob {
  id: string;
  artifact_id: string;
  kind: string;
  title: string;
  status: "queued" | "running" | "completed" | "failed" | "stopped";
  reason: string | null;
  network: boolean;
  max_seconds: number;
  progress: { text: string; done?: number | null; total?: number | null } | null;
  summary: string | null;
  cost_cents: number | null;
  cost_final: boolean;
  created_at: string;
  updated_at: string;
}

const jobPath = (jobId: string) => `/artifact-jobs/${encodeURIComponent(jobId)}`;

/** Read one of the user's jobs, for the chat's job card. */
export function getArtifactJob(jobId: string): Promise<ArtifactJob> {
  return call(jobPath(jobId));
}

/** Stop one of the user's jobs from the chat's job card. */
export function stopArtifactJob(jobId: string): Promise<ArtifactJob> {
  return call(`${jobPath(jobId)}/stop`, { method: "POST" });
}

/** One optimization run that a chat started, for the pane's Background tab (SKY-1069). */
export interface ChatRun {
  id: string;
  name: string;
  status: string;
  message: string | null;
  created_at: string;
}

/** A piece of a job's output. `offset` is later than asked when the kept tail dropped that part. */
export interface ArtifactJobOutput {
  job_id: string;
  status: string;
  text: string;
  offset: number;
  next_offset: number;
  total: number;
}

const chatQuery = (conversationId: string) => `conversation_id=${encodeURIComponent(conversationId)}`;

/** List the caller's jobs of one chat, newest first. Ended jobs stay in the list. */
export function listChatJobs(conversationId: string): Promise<ArtifactJob[]> {
  return call(`/artifact-jobs?${chatQuery(conversationId)}`);
}

/** List the caller's optimization runs that one chat started, newest first; `hosted` reads a hosted chat's runs. */
export function listChatRuns(conversationId: string, source?: ApiSource): Promise<ChatRun[]> {
  return call(`/artifact-jobs/runs?${chatQuery(conversationId)}`, {}, source);
}

/** Read a job's output from `offset`. */
export function readArtifactJobOutput(jobId: string, offset: number, limit = 16 * 1024): Promise<ArtifactJobOutput> {
  return call(`${jobPath(jobId)}/output?offset=${offset}&limit=${limit}`);
}

/** Send a message to a running agent job; a 409 `artifacts.jobs.not_messageable` refuses it. */
export function messageArtifactJob(jobId: string, text: string): Promise<ArtifactJob> {
  return call(`${jobPath(jobId)}/messages`, send("POST", { text }));
}

const libraryPath = (entryId: string) => `/artifact-library/${encodeURIComponent(entryId)}`;
const sharePath = (shareId: string) => `/artifact-library/shares/${encodeURIComponent(shareId)}`;

/** List the caller's UI library, the newest change first. */
export function listLibrary(): Promise<LibraryEntry[]> {
  return call("/artifact-library");
}

/**
 * Save an artifact's newest version; a later save of the same artifact adds a version.
 * A title names the entry; without one, an existing entry keeps its name.
 */
export function saveToLibrary(artifactId: string, title?: string): Promise<LibrarySaveResult> {
  return call("/artifact-library", send("POST", { artifact_id: artifactId, title }));
}

export function renameLibraryEntry(entryId: string, title: string): Promise<LibraryEntry> {
  return call(libraryPath(entryId), send("PATCH", { title }));
}

export function deleteLibraryEntry(entryId: string): Promise<void> {
  return call(libraryPath(entryId), { method: "DELETE" });
}

/** Open a saved UI as a new artifact of one chat, with empty storage and no budget. */
export function openLibraryEntry(entryId: string, conversationId: string): Promise<LibraryOpenResult> {
  return call(`${libraryPath(entryId)}/open`, send("POST", { conversation_id: conversationId }));
}

export function listReceivedShares(): Promise<ReceivedShare[]> {
  return call("/artifact-library/shares/received");
}

/** Accept a share: it becomes a library entry, or the next version of one. It makes no chat. */
export function acceptShare(shareId: string): Promise<LibrarySaveResult> {
  return call(`${sharePath(shareId)}/accept`, { method: "POST" });
}

export function declineShare(shareId: string): Promise<void> {
  return call(`${sharePath(shareId)}/decline`, { method: "POST" });
}

/** The sharing state of a library entry: the same model as runs and datasets. */
export type ArtifactSharingState = ObjectSharingState & { share_path: string | null };

const sharingPath = (entryId: string) => `${libraryPath(entryId)}/sharing`;
const memberPath = (entryId: string, username: string) =>
  `${sharingPath(entryId)}/members/${encodeURIComponent(username)}`;

export function getArtifactSharing(entryId: string): Promise<ArtifactSharingState> {
  return call(sharingPath(entryId));
}

/** Set the entry's link policy (general access and the link's tier). */
export function putArtifactSharing(
  entryId: string,
  body: { general_access: GeneralAccess; general_role?: LinkRole },
): Promise<ArtifactSharingState> {
  return call(sharingPath(entryId), send("PUT", body));
}

/** Invite a user to an entry, or replace their tier. */
export function addArtifactShareMember(
  entryId: string,
  body: { username: string; role: MemberRole },
): Promise<ArtifactSharingState> {
  return call(`${sharingPath(entryId)}/members`, send("POST", body));
}

export function updateArtifactShareMember(
  entryId: string,
  username: string,
  body: { role: MemberRole },
): Promise<ArtifactSharingState> {
  return call(memberPath(entryId, username), send("PATCH", body));
}

export function removeArtifactShareMember(entryId: string, username: string): Promise<ArtifactSharingState> {
  return call(memberPath(entryId, username), { method: "DELETE" });
}

/** Make an existing member the owner of the entry (owner only). */
export function transferArtifactOwnership(entryId: string, username: string): Promise<ArtifactSharingState> {
  return call(`${sharingPath(entryId)}/transfer`, send("POST", { username }));
}

/** Redeem an entry's share link: the entry joins the caller's library with the link's tier. */
export function claimSharedArtifact(token: string): Promise<{ entry_id: string; role: ShareRole }> {
  return call(`/artifact-library/share/${encodeURIComponent(token)}/claim`, { method: "POST" });
}

/** Read an artifact's setup stage. A `null` state means the artifact did not come from a share. */
export function getArtifactSetup(artifactId: string): Promise<ArtifactSetup> {
  return call(`${one(artifactId)}/setup`);
}

/** Confirm a shared UI's setup stage with the receiver's network choice. */
export function confirmArtifactSetup(artifactId: string, network: boolean): Promise<ArtifactSetup> {
  return call(`${one(artifactId)}/setup/confirm`, send("POST", { network }));
}

/**
 * Build or start the version of an app artifact that the pane shows (SKY-1055).
 * `sha256` is the hex SHA-256 of that version's content.
 */
export function openArtifactRuntime(id: string, sha256: string): Promise<ArtifactRuntimeState> {
  return call(`${one(id)}/runtime/open`, send("POST", { sha256 }));
}

/** Read the runtime state of the version of an app artifact that the pane shows. */
export function artifactRuntimeStatus(id: string, sha256: string): Promise<ArtifactRuntimeState> {
  return call(`${one(id)}/runtime/status?sha256=${sha256}`);
}
