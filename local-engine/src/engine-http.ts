/** T3's small HTTP API, which holds what its socket does not: sign-in codes and paired devices. */
import type { T3Connection } from "./connection.ts";
import { LocalChatError } from "./types.ts";

const REQUEST_MS = 15_000;

/** T3 sends text over HTTP and a date object of Effect over the socket. */
export const iso = (value: string | { toJSON(): unknown }): string => new Date(String(typeof value === "string" ? value : value.toJSON())).toISOString();

export const postToEngine = <T>(connection: Pick<T3Connection, "http">, path: string, body: unknown): Promise<T> => ask(connection, path, { method: "POST", body: JSON.stringify(body) });

export const readFromEngine = <T>(connection: Pick<T3Connection, "http">, path: string): Promise<T> => ask(connection, path, { method: "GET" });

async function ask<T>({ http: { baseUrl, authorization } }: Pick<T3Connection, "http">, path: string, init: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(new URL(path, baseUrl), {
      ...init,
      headers: { authorization, "content-type": "application/json" },
      signal: AbortSignal.timeout(REQUEST_MS),
    });
    if (response.ok) return (await response.json()) as T;
  } catch (cause) {
    // The parser's message can quote the answer, which can hold the code of a link.
    const reason = cause instanceof SyntaxError ? undefined : cause;
    throw new LocalChatError("disconnected", "T3 did not answer.", { cause: reason });
  }
  await response.body?.cancel();
  throw new LocalChatError(response.status === 404 ? "not_found" : "refused", `T3 refused the request (${response.status}).`);
}

export interface EngineRequest {
  readonly json?: unknown;
  readonly bytes?: Uint8Array<ArrayBuffer>;
  readonly form?: FormData;
  readonly ms?: number;
  readonly signal?: AbortSignal;
}

/** The parts of T3's refusals that name a cause. Their texts can repeat what was sent, so they stay here. */
const REASON = /^[a-z][a-z_-]{1,40}$/;

/** GET without a body, else POST. The answer is open, for a caller that reads it in parts. */
export async function openFromEngine({ http: { baseUrl, authorization } }: Pick<T3Connection, "http">, path: string, { json, bytes, form, ms = REQUEST_MS, signal }: EngineRequest = {}): Promise<Response> {
  const body = form ?? bytes ?? (json === undefined ? undefined : JSON.stringify(json));
  const limit = AbortSignal.timeout(ms);
  let response: Response;
  try {
    response = await fetch(new URL(path, baseUrl), {
      method: body === undefined ? "GET" : "POST",
      headers: {
        authorization,
        // `fetch` itself names the type of a form, because it chooses the line between the parts.
        ...(body === undefined || form ? {} : { "content-type": bytes ? "application/octet-stream" : "application/json" }),
      },
      body: body ?? null,
      redirect: "error",
      signal: signal ? AbortSignal.any([signal, limit]) : limit,
    });
  } catch {
    throw new LocalChatError("disconnected", "T3 did not answer.");
  }
  if (response.ok) return response;
  const refusal = (await response.json().catch(() => null)) as { reason?: unknown } | null;
  const reason = typeof refusal?.reason === "string" && REASON.test(refusal.reason) ? refusal.reason : undefined;
  throw new LocalChatError(response.status === 404 ? "not_found" : "refused", `T3 refused the request (${response.status}).`, reason ? { reason } : {});
}

export async function askEngine<T>(connection: Pick<T3Connection, "http">, path: string, request?: EngineRequest): Promise<T> {
  const response = await openFromEngine(connection, path, request);
  try {
    // Some answers of T3 without a value come as 200 with no body, not as 204.
    const text = await response.text();
    return (text === "" ? undefined : JSON.parse(text)) as T;
  } catch {
    throw new LocalChatError("disconnected", "T3 did not answer.");
  }
}
