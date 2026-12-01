// Client for the artifact routes (SKY-1046), the bridge routes (SKY-1049),
// the Model block's budget route (SKY-1050), the Connectors block's grant route (SKY-1052)
// and the job routes (SKY-1053).
// Every artifact call and type of the frontend goes through this module.

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";

import type { BridgeApi } from "./bridge-host";
import type { BridgeRowWrite, ModelEstimate } from "./bridge-protocol";
import type {
  Artifact,
  ArtifactVersion,
  BridgeDataPage,
  BridgeStorageValue,
  BridgeStorageWrite,
  BridgeWriteResult,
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

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetchWithAuthRetry(apiUrl(path), init).catch(() => null);
  if (!res) throw new ArtifactApiError(0);
  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { code?: unknown; params?: unknown } | null;
    const params = body?.params && typeof body.params === "object" ? (body.params as Record<string, unknown>) : undefined;
    throw new ArtifactApiError(res.status, typeof body?.code === "string" ? body.code : undefined, params);
  }
  return (await res.json()) as T;
}

function send(method: "POST" | "PUT", body: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

const one = (id: string) => `/artifacts/${encodeURIComponent(id)}`;
const bridge = (id: string) => `${one(id)}/bridge`;

export function getArtifact(id: string): Promise<Artifact> {
  return call(one(id));
}

export function listArtifactVersions(id: string): Promise<ArtifactVersion[]> {
  return call(`${one(id)}/versions`);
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

/** List the caller's optimization runs that one chat started, newest first. */
export function listChatRuns(conversationId: string): Promise<ChatRun[]> {
  return call(`/artifact-jobs/runs?${chatQuery(conversationId)}`);
}

/** Read a job's output from `offset`. */
export function readArtifactJobOutput(jobId: string, offset: number, limit = 16 * 1024): Promise<ArtifactJobOutput> {
  return call(`${jobPath(jobId)}/output?offset=${offset}&limit=${limit}`);
}

/** Send a message to a running agent job; a 409 `artifacts.jobs.not_messageable` refuses it. */
export function messageArtifactJob(jobId: string, text: string): Promise<ArtifactJob> {
  return call(`${jobPath(jobId)}/messages`, send("POST", { text }));
}
