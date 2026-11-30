// Client for the artifact routes (SKY-1046). Every artifact call and type of
// the frontend goes through this module.

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";

import type { Artifact, ArtifactVersion } from "./types";

/** A failed artifact request; `status` is the HTTP status, 0 for a network failure. */
export class ArtifactApiError extends Error {
  constructor(readonly status: number) {
    super(`artifact request failed (${status})`);
  }
}

async function call<T>(path: string): Promise<T> {
  const res = await fetchWithAuthRetry(apiUrl(path), {}).catch(() => null);
  if (!res?.ok) throw new ArtifactApiError(res?.status ?? 0);
  return (await res.json()) as T;
}

const one = (id: string) => `/artifacts/${encodeURIComponent(id)}`;

export function getArtifact(id: string): Promise<Artifact> {
  return call(one(id));
}

export function listArtifactVersions(id: string): Promise<ArtifactVersion[]> {
  return call(`${one(id)}/versions`);
}
