/** A fake model API in the OpenAI form. It gives two models, writes one title, and keeps what it was asked. */
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";

export async function startTextApi(key: string) {
  const asked: { readonly path: string; readonly body: string }[] = [];
  let refused = 0;
  const server = createServer(async (request, response) => {
    let body = "";
    for await (const chunk of request) body += chunk;
    const answer = (status: number, value: unknown) => response.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(value));
    if (request.headers.authorization !== `Bearer ${key}`) {
      refused++;
      return answer(401, { error: { message: "wrong key" } });
    }
    asked.push({ path: request.url ?? "", body });
    if (request.url?.endsWith("/models")) return answer(200, { data: [{ id: "tiny-writer" }, { id: "big-writer" }] });
    const content = JSON.stringify({ title: "Title by my own API" });
    answer(200, { id: "1", object: "chat.completion", model: "tiny-writer", choices: [{ index: 0, message: { role: "assistant", content }, finish_reason: "stop" }] });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${(server.address() as AddressInfo).port}/v1`,
    asked,
    refused: () => refused,
    stop: () => new Promise<void>((resolve) => (server.closeAllConnections(), server.close(() => resolve()))),
  };
}
