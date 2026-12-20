/**
 * Serve the sandbox host page on a local port, with the same headers that
 * CloudFront sends (headers.json). The app's local default sandbox domain is
 * http://localhost:3100, and Chromium resolves every *.localhost name to the
 * loopback address, so each conversation gets its own origin here too.
 *
 * Run: node usercontent/serve.mjs [port]
 */

import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));

const FILES = {
  "/": ["index.html", "text/html; charset=utf-8"],
  "/index.html": ["index.html", "text/html; charset=utf-8"],
  "/host.mjs": ["host.mjs", "text/javascript; charset=utf-8"],
};

/**
 * Build the response headers for one environment.
 *
 * Args:
 *   config: The parsed headers.json.
 *   environment: "production", "staging" or "development".
 *
 * Returns:
 *   The header names and values.
 */
export function responseHeaders(config, environment) {
  const ancestors = config.frameAncestors[environment];
  if (!ancestors) throw new Error(`no frame ancestors for ${environment}`);
  return {
    ...config.headers,
    "Content-Security-Policy": `frame-ancestors ${ancestors.join(" ")}; ${config.contentSecurityPolicy}`,
  };
}

/**
 * Start the server.
 *
 * Args:
 *   port: The port.
 *   environment: The headers.json environment.
 *
 * Returns:
 *   The node HTTP server.
 */
export function serve(port, environment = "development") {
  const headers = responseHeaders(
    JSON.parse(readFileSync(join(here, "headers.json"), "utf8")),
    environment,
  );
  const server = createServer((request, response) => {
    const file = FILES[new URL(request.url ?? "/", "http://x").pathname];
    if (request.method !== "GET" || !file) {
      response.writeHead(404).end();
      return;
    }
    response.writeHead(200, { ...headers, "Content-Type": file[1] });
    response.end(readFileSync(join(here, file[0])));
  });
  return server.listen(port);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const port = Number(process.argv[2] ?? process.env.PORT ?? 3100);
  serve(port, process.env.USERCONTENT_ENV ?? "development");
  console.log(`usercontent host page on http://localhost:${port}`);
}
