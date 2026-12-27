import { CONNECTORS_CHANGED_EVENT } from "@/features/connectors";
import {
  addMcpConnection,
  getMcpDirectory,
  listMcpConnections,
  updateMcpConnection,
  type SkillsSyncServer,
} from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";

/**
 * Compare the servers of plugins with the account's connections.
 *
 * Returns:
 *   `servers`, the ones that the account does not have, and `taken`, the ones whose name
 *   another server uses, so they stay out.
 */
export async function compareWithAccount(
  found: SkillsSyncServer[],
): Promise<{ servers: SkillsSyncServer[]; taken: string[] }> {
  if (found.length === 0) return { servers: [], taken: [] };
  const { connections } = await listMcpConnections("hosted");
  const urls = new Set(connections.map((held) => held.server_url));
  const names = new Set(connections.map((held) => held.name));
  const servers: SkillsSyncServer[] = [];
  const taken: string[] = [];
  for (const server of found) {
    if (urls.has(server.url)) continue;
    if (names.has(server.name)) {
      taken.push(server.name);
      continue;
    }
    urls.add(server.url);
    names.add(server.name);
    servers.push(server);
  }
  return { servers, taken };
}

/** Add one server on the terms of "Move to your account": a new connection that asks before each tool. */
async function addServer({ name, url }: SkillsSyncServer, preset: boolean): Promise<string | null> {
  const terms = {
    client: !isLocalMode()
      ? ("web" as const)
      : getRuntimeEnv().appUrlScheme === "skynet-staging"
        ? ("mac-staging" as const)
        : ("mac" as const),
    tool_approvals: { "*": "prompt" as const },
    must_be_new: true,
  };
  const { connection, authorize_url } = await addMcpConnection(
    preset ? { preset: name, ...terms } : { name, url, ...terms },
    "hosted",
  );
  // An account of an older version does not know `must_be_new`; this is then another connection.
  if (connection.server_url !== url) throw new Error(msg("connectors.toast.failed"));
  const modes = connection.tool_approvals ?? {};
  // An account that did not take the modes would run tools without a question. Off is safe.
  if (modes["*"] !== "prompt" || Object.values(modes).some((mode) => mode !== "prompt")) {
    await updateMcpConnection(connection.id, { enabled: false }, "hosted");
    throw new Error(msg("connectors.toast.failed"));
  }
  return authorize_url;
}

/**
 * Add the servers that the user agreed to. A server that fails does not stop the next one;
 * the first error is thrown at the end.
 */
export async function addServersToAccount(servers: SkillsSyncServer[]): Promise<void> {
  if (servers.length === 0) return;
  const errors: unknown[] = [];
  try {
    const { presets } = await getMcpDirectory("hosted");
    for (const server of servers) {
      const preset = presets.some(({ name, url }) => name === server.name && url === server.url);
      try {
        const signIn = await addServer(server, preset);
        // Many sign-in pages at once are no help. The Connect button of each server opens its own.
        if (signIn && servers.length === 1) window.open(signIn, "_blank", "noopener,noreferrer");
      } catch (err) {
        errors.push(err);
      }
    }
  } finally {
    window.dispatchEvent(new Event(CONNECTORS_CHANGED_EVENT));
  }
  if (errors.length > 0) throw errors[0];
}
