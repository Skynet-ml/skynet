/** A fake Linear on a loopback port. It knows two keys, one for each person, and it keeps no request. */
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";

export const LINEAR_KEYS = { ada: "fake-linear-key-ada", ben: "fake-linear-key-ben" } as const;

export async function startFakeLinear() {
  const server = createServer((request, response) => {
    let text = "";
    request.on("data", (part) => (text += part));
    request.on("end", () => {
      const person = Object.entries(LINEAR_KEYS).find(([, key]) => request.headers.authorization === key)?.[0];
      const { operationName, query } = JSON.parse(text) as { operationName?: string; query: string };
      const answer = (body: object) => response.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify(body));
      if (!person) return answer({ errors: [{ message: "Authentication required", extensions: { code: "AUTHENTICATION_ERROR" } }] });
      if ((operationName ?? query).includes("T3Viewer")) {
        const viewer = { id: `user-${person}`, name: person, displayName: person, email: `${person}@example.com`, avatarUrl: null };
        const teams = [{ id: "team-1", key: "APP", name: "App" }, { id: "team-2", key: "WEB", name: "Web" }];
        return answer({ data: { viewer, organization: { urlKey: `${person}-space` }, teams: { nodes: teams } } });
      }
      return answer({ errors: [{ message: "The fake does not know this question." }] });
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${(server.address() as AddressInfo).port}/graphql`,
    stop: () => void server.close(),
  };
}
