import type { McpOverrides, McpServer } from "../types";

/** What a server does when this level says nothing about it. */
export const inherited = (server: McpServer, above?: McpOverrides): boolean =>
  above?.[server.name] ?? server.on;

/** Set one switch. A value equal to the level above is no override, so it follows that level again. */
export function withSwitch(
  overrides: McpOverrides,
  server: McpServer,
  on: boolean,
  above?: McpOverrides,
): McpOverrides {
  const { [server.name]: _, ...rest } = overrides;
  return on === inherited(server, above) ? rest : { ...rest, [server.name]: on };
}

/** The servers of this level that really differ from the level above. */
export const differing = (
  servers: readonly McpServer[],
  overrides: McpOverrides,
  above?: McpOverrides,
): McpServer[] =>
  servers.filter((server) => {
    const own = overrides[server.name];
    return own !== undefined && own !== inherited(server, above);
  });
