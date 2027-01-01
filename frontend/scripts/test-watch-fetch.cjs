// The page reads all watches of the chat engine on one connection (`local-engine/lib/client.ts`).
// A page test answers each watch at its own path, `/local/engine/v1/<group>/<method>`, as the backend
// also does. This gives the page the one connection and asks the test for each watch.
// `client.test.ts` tests the connection itself, without this file.

const pages = new Map();

function openPage(signal) {
  const id = `page-${pages.size + 1}`;
  const page = { watches: new Map(), send: () => {} };
  pages.set(id, page);
  const body = new ReadableStream({
    start(controller) {
      const encoder = new TextEncoder();
      page.send = (line) => {
        if (!signal?.aborted) controller.enqueue(encoder.encode(`${line}\n`));
      };
      signal?.addEventListener("abort", () => {
        for (const watch of page.watches.values()) watch.abort();
        controller.error(signal.reason);
      });
    },
  });
  page.send(JSON.stringify({ type: "session", id }));
  return new Response(body);
}

async function follow(page, id, response) {
  const send = (line) => page.send(`{"type":"watch","id":${JSON.stringify(id)},"line":${line}}`);
  const decoder = new TextDecoder();
  let pending = "";
  try {
    for await (const chunk of response.body) {
      const lines = (pending + decoder.decode(chunk, { stream: true })).split("\n");
      pending = lines.pop();
      for (const line of lines) send(line);
    }
  } catch {
    // The page sees a lost connection.
  }
  if (page.watches.has(id)) send('{"type":"error","error":{"code":"disconnected"}}');
}

/** Wrap the `fetch` of a test. */
module.exports = (own) =>
  function fetch(input, init) {
    const [, before, pageId, action] =
      /^(.*\/local\/engine\/)watches(?:\/([^/]+)\/(open|close))?$/.exec(String(input?.url ?? input)) ?? [];
    if (before === undefined) return own.call(this, input, init);
    if (!action) return Promise.resolve(openPage(init.signal));
    const page = pages.get(pageId);
    const { id, group, method, args } = JSON.parse(init.body);
    if (action === "close") {
      page.watches.get(id)?.abort();
      page.watches.delete(id);
      return Promise.resolve(Response.json({ result: null }));
    }
    const controller = new AbortController();
    page.watches.set(id, controller);
    return (async () => {
      const request = { ...init, body: JSON.stringify({ args }), signal: controller.signal };
      const response = await own.call(this, `${before}v1/${group}/${method}`, request);
      if (!response.ok) return response;
      void follow(page, id, response);
      return Response.json({ result: null });
    })();
  };
