/**
 * An address on this computer's loopback whose requests the caller of this API answers.
 *
 * In WSL the CLIs cannot reach the loopback of Windows, where Skynet's own tools are. They call this address, and the
 * requests go to Skynet over the channel that it already has to the engine. Skynet checks each chat's token.
 */
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import type { ToolRelayApi, ToolRelayEvent } from "./types.ts";

const LOOPBACK = "127.0.0.1";
const BODY_LIMIT = 16 * 1024 * 1024;

export function createToolRelay(): ToolRelayApi {
  return {
    async open({ port = 0 }, onEvent) {
      const waiting = new Map<string, ServerResponse>();
      const server = createServer((request, response) => {
        response.on("error", () => {});
        take(request, response, waiting, onEvent).catch(() => response.destroy());
      });
      await listen(server, port).catch((error: NodeJS.ErrnoException) => {
        // Another program took the port of the last time.
        if (port === 0 || (error.code !== "EADDRINUSE" && error.code !== "EACCES")) throw error;
        return listen(server, 0);
      });
      onEvent({ type: "listening", port: (server.address() as AddressInfo).port });
      return {
        async answer({ id, status, headers, data, end }) {
          const response = waiting.get(id);
          // The CLI went away.
          if (!response) return;
          if (status !== undefined) {
            response.writeHead(status, (headers ?? []).flat());
            response.flushHeaders();
          }
          if (data && !response.write(Buffer.from(data, "base64"))) await Promise.race([once(response, "drain"), once(response, "close")]);
          if (end) {
            waiting.delete(id);
            response.end();
          }
        },
        detach() {
          server.close();
          server.closeAllConnections();
        },
      };
    },
  };
}

function listen(server: Server, port: number): Promise<void> {
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, LOOPBACK, () => {
      server.off("error", reject);
      resolve();
    });
  });
}

async function take(request: IncomingMessage, response: ServerResponse, waiting: Map<string, ServerResponse>, onEvent: (event: ToolRelayEvent) => void): Promise<void> {
  const parts: Buffer[] = [];
  let size = 0;
  for await (const part of request as AsyncIterable<Buffer>) {
    size += part.length;
    if (size > BODY_LIMIT) return void response.writeHead(413, { connection: "close" }).end();
    parts.push(part);
  }
  if (response.destroyed) return;
  const id = randomUUID();
  waiting.set(id, response);
  response.once("close", () => {
    if (waiting.delete(id)) onEvent({ type: "gone", id });
  });
  const headers = request.rawHeaders.flatMap((name, place, all) => (place % 2 ? [] : [[name.toLowerCase(), all[place + 1]!] as const]));
  onEvent({ type: "request", id, method: request.method ?? "", path: request.url ?? "", headers, body: Buffer.concat(parts).toString("base64") });
}
