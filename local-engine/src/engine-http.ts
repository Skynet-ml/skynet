/** T3's small HTTP API, which holds what its socket does not: sign-in codes and paired devices. */
import type { T3Connection } from "./connection.ts";
import { LocalChatError } from "./types.ts";

const REQUEST_MS = 15_000;

/** T3 sends text over HTTP and a date object of Effect over the socket. */
export const iso = (value: string | { toJSON(): unknown }): string => new Date(String(typeof value === "string" ? value : value.toJSON())).toISOString();

export async function postToEngine<T>({ http: { baseUrl, authorization } }: Pick<T3Connection, "http">, path: string, body: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(new URL(path, baseUrl), {
      method: "POST",
      headers: { authorization, "content-type": "application/json" },
      body: JSON.stringify(body),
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
