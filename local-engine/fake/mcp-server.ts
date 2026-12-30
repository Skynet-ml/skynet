/** A fake Skynet tool server for one chat. The tool `whoami` answers with the chat's own name. */
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import type { ChatToolServer } from "../src/types.ts";

export async function startFakeToolServer(owner: string): Promise<ChatToolServer & { readonly calls: string[]; readonly refused: () => number; stop(): Promise<void> }> {
  const token = crypto.randomUUID();
  const calls: string[] = [];
  let refused = 0;
  const server = createServer(async (request, response) => {
    if (request.headers.authorization !== `Bearer ${token}`) {
      refused++;
      response.writeHead(401).end();
      return;
    }
    if (request.method !== "POST") {
      response.writeHead(405).end();
      return;
    }
    let body = "";
    for await (const chunk of request) body += chunk;
    const message = JSON.parse(body);
    if (message.id === undefined) {
      response.writeHead(202).end();
      return;
    }
    let result: unknown = {};
    if (message.method === "initialize") {
      result = { protocolVersion: message.params.protocolVersion, capabilities: { tools: {} }, serverInfo: { name: "skynet-fake", version: "1" } };
    } else if (message.method === "tools/list") {
      result = { tools: [{ name: "whoami", description: "Names the chat", inputSchema: { type: "object", properties: {} } }] };
    } else if (message.method === "tools/call") {
      calls.push(message.params.name);
      result = { content: [{ type: "text", text: `owner=${owner}` }] };
    }
    response.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify({ jsonrpc: "2.0", id: message.id, result }));
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${(server.address() as AddressInfo).port}/mcp`,
    token,
    calls,
    refused: () => refused,
    stop: () => new Promise((resolve) => (server.closeAllConnections(), server.close(() => resolve()))),
  };
}
