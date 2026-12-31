/** A fake HTTP usage address and a fake CLIProxyAPI hub on one local server. It makes no call to a provider. */
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";

export async function startUsageSource(key: string) {
  let refused = 0;
  let used = 78;
  const paths: string[] = [];
  const server = createServer(async (request, response) => {
    let body = "";
    for await (const chunk of request) body += chunk;
    const answer = (status: number, value: unknown) => response.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(value));
    const path = new URL(request.url ?? "/", "http://127.0.0.1").pathname;
    if (request.headers.authorization !== `Bearer ${key}`) {
      refused++;
      return answer(401, { error: "wrong key" });
    }
    paths.push(path);
    if (path === "/quota") {
      return answer(200, { version: 1, accounts: [{ id: "team", label: "Team pool", windows: [{ id: "w", kind: "weekly", label: "Weekly", usedPercent: 33, resetsAt: "2099-01-01T00:00:00Z" }] }] });
    }
    if (path.endsWith("/auth-files/models")) return answer(404, {});
    if (path.endsWith("/auth-files")) {
      return answer(200, { files: [
        { id: "first.json", auth_index: "a", provider: "codex", email: "first@example.invalid", id_token: { chatgpt_account_id: "account-a" } },
        { id: "other.json", auth_index: "b", provider: "unheard-of" },
      ] });
    }
    if (path.endsWith("/api-call")) {
      const { url } = JSON.parse(body) as { url: string };
      const credits = used === 0 ? [] : [{ id: "first", expires_at: "2099-01-01T00:00:00Z", status: "available", reset_type: "codex_rate_limits" }];
      const upstream = url.endsWith("/consume")
        ? ((used = 0), { code: "reset" })
        : url.endsWith("/rate-limit-reset-credits")
          ? { credits }
          : { plan_type: "pro", rate_limit: { secondary_window: { used_percent: used, reset_at: 4070908800, reset_after_seconds: 60, limit_window_seconds: 604800 } } };
      return answer(200, { status_code: 200, body: JSON.stringify(upstream) });
    }
    answer(path.endsWith("/reset-quota") ? 200 : 404, {});
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`,
    refused: () => refused,
    paths,
    stop: () => new Promise<void>((resolve) => (server.closeAllConnections(), server.close(() => resolve()))),
  };
}
