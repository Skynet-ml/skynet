// Client for the artifact routes (SKY-1046). Every artifact call and type of
// the frontend goes through this module.

import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";

import type { Artifact, ArtifactKind, ArtifactVersion } from "./types";

/** A failed artifact request; `status` is the HTTP status, 0 for a network failure. */
export class ArtifactApiError extends Error {
  constructor(readonly status: number) {
    super(`artifact request failed (${status})`);
  }
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetchWithAuthRetry(apiUrl(path), init).catch(() => null);
  if (!res?.ok) throw new ArtifactApiError(res?.status ?? 0);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

function post<T>(path: string, body: unknown): Promise<T> {
  return call<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

const one = (id: string) => `/artifacts/${encodeURIComponent(id)}`;

export function createArtifact(body: {
  conversation_id: string;
  kind: ArtifactKind;
  title: string;
  content: string;
  dataset_id?: string;
  message_id?: string | number;
}): Promise<Artifact> {
  return post("/artifacts", body);
}

export function rewriteArtifact(
  id: string,
  body: { content: string; message_id?: string | number },
): Promise<Artifact> {
  return post(`${one(id)}/rewrite`, body);
}

export function updateArtifact(
  id: string,
  body: { old_string: string; new_string: string; message_id?: string | number },
): Promise<Artifact> {
  return post(`${one(id)}/update`, body);
}

export function getArtifact(id: string): Promise<Artifact> {
  return call(one(id));
}

export function listArtifacts(conversationId: string): Promise<Artifact[]> {
  return call(`/artifacts?conversation_id=${encodeURIComponent(conversationId)}`);
}

export function listArtifactVersions(id: string): Promise<ArtifactVersion[]> {
  return call(`${one(id)}/versions`);
}

export function getArtifactVersion(id: string, number: number): Promise<ArtifactVersion> {
  return call(`${one(id)}/versions/${number}`);
}

export function deleteArtifact(id: string): Promise<void> {
  return call(one(id), { method: "DELETE" });
}
