import { readFileSync } from "node:fs";

/**
 * The calls that the backend opens to a paired browser. `test_paired_screens.py` checks each one against the
 * table of the backend, so a screen that passes here with a call is not refused on a real phone.
 */
const OPEN = new Set(
  (JSON.parse(readFileSync(new URL("../paired-calls.json", import.meta.url), "utf8")) as Array<[string, string]>).map(
    ([method, path]) => `${method} ${path}`,
  ),
);

/** What the page has in a browser that used a pairing link. */
export const PAIRED_ENV = { localMode: true, paired: true, apiUrl: "/_api" };

/**
 * A backend for a paired browser. A call that is not in the list gets a 403 and is kept in `refused`.
 *
 * Args:
 *   answer: The JSON answer to an open call, or the `Response` itself for a stream.
 */
export function pairedFetch(answer: (call: string, body: unknown, url: URL) => unknown) {
  const sent: string[] = [];
  const refused: string[] = [];
  const fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input));
    const call = `${init?.method ?? "GET"} ${url.pathname.replace(/^\/_api/, "")}`;
    sent.push(call);
    if (!OPEN.has(call)) {
      refused.push(call);
      return Response.json({ code: "local.not_available" }, { status: 403 });
    }
    const answered = answer(call, init?.body ? JSON.parse(String(init.body)) : null, url) ?? {};
    return answered instanceof Response ? answered : Response.json(answered);
  }) as typeof globalThis.fetch;
  return { fetch, sent, refused };
}
