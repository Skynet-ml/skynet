// Client for the artifact routes (SKY-1046) and the bridge routes (SKY-1049).
// Every artifact call and type of the frontend goes through this module.

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";

import type { BridgeApi } from "./bridge-host";
import type { BridgeRowWrite } from "./bridge-protocol";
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

/** The bridge routes, as the frame's host calls them. */
export const bridgeApi: BridgeApi = {
  dataRead: (id, params): Promise<BridgeDataPage> => call(`${bridge(id)}/data/read`, send("POST", params)),
  writeColumns: (id, rows: BridgeRowWrite[]): Promise<BridgeWriteResult> =>
    call(`${bridge(id)}/data/write_columns`, send("POST", { rows })),
  storageGet: (id, key): Promise<BridgeStorageValue> =>
    call(`${bridge(id)}/storage?key=${encodeURIComponent(key)}`),
  storageSet: (id, key, value): Promise<BridgeStorageWrite> =>
    call(`${bridge(id)}/storage`, send("PUT", { key, value })),
};
