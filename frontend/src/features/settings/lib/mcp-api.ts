/** Calls for the Mac app's MCP settings: the CLI-control server, its public address and the connected apps. */
import { ApiError, fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import type { McpServer } from "./mcp-apps";

export interface CliMcpTunnel {
  /** False while the hosted server has no relay, or the Mac has no Skynet account. */
  available: boolean;
  enabled: boolean;
  state: "off" | "connecting" | "connected" | "error";
  message: string | null;
}

export interface CliMcpStatus {
  enabled: boolean;
  url: string;
  optimization_url: string;
  /** The https address that cloud apps can reach, while the tunnel is connected. */
  public_url: string | null;
  tunnel?: CliMcpTunnel;
}

export interface McpClientInfo {
  id: string;
  name: string;
  server: McpServer;
  scopes: string[];
  permission_mode: string | null;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
}

async function call(path: string, method = "GET", body?: unknown): Promise<Response> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-mcp${path}`, {
    method,
    ...(body !== undefined && {
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  });
  if (!res.ok) throw new ApiError(`HTTP ${res.status}`, { status: res.status });
  return res;
}

/** The CLI-control server's state, or null when this backend has none. */
export async function getCliMcp(): Promise<CliMcpStatus | null> {
  try {
    return (await (await call("")).json()) as CliMcpStatus;
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return null;
    throw err;
  }
}

/** Turn the CLI-control server on or off. */
export async function setCliMcpEnabled(enabled: boolean): Promise<CliMcpStatus> {
  return (await (await call("", "PUT", { enabled })).json()) as CliMcpStatus;
}

/** Turn the public address of this Mac on or off. */
export async function setCliMcpTunnel(enabled: boolean): Promise<CliMcpStatus> {
  return (await (await call("/tunnel", "PUT", { enabled })).json()) as CliMcpStatus;
}

/** The apps that signed in to either MCP server on this Mac. */
export async function listMcpClients(): Promise<McpClientInfo[]> {
  return ((await (await call("/clients")).json()) as { clients: McpClientInfo[] }).clients;
}

/** End an app's sign-in. */
export async function revokeMcpClient(id: string): Promise<void> {
  await call(`/clients/${encodeURIComponent(id)}`, "DELETE");
}
