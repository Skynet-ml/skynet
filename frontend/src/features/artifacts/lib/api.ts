// Client for the artifact routes (SKY-1046), the bridge routes (SKY-1049),
// the Model block's budget route (SKY-1050), the Connectors block's grant route (SKY-1052)
// and the job routes (SKY-1053).
// Every artifact call and type of the frontend goes through this module.

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";

import type { BridgeApi } from "./bridge-host";
import type { BridgeRowWrite, ModelEstimate } from "./bridge-protocol";
import type {
  Artifact,
  ArtifactRuntimeState,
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
