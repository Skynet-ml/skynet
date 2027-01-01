import { T3Connection } from "../src/connection.ts";
import { ORCHESTRATION, WS_METHODS } from "../src/t3.ts";
import { startTestSidecar } from "./harness.ts";
const t0 = Date.now();
const { sidecar, baseDir } = await startTestSidecar();
console.log("ready ms", Date.now() - t0, "pid", sidecar.pid, baseDir);
try {
  const c = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  console.log("connected ms", Date.now() - t0);
  const first = await new Promise((ok, no) => c.subscribe(ORCHESTRATION.subscribeShell, () => ({}), ok, no));
  console.log("shell", JSON.stringify(first).slice(0, 300));
  await new Promise((r) => setTimeout(r, 3000));
  const config = await c.call(WS_METHODS.serverGetConfig, {});
  for (const p of (config as any).providers) console.log("provider", JSON.stringify({ i: p.instanceId, d: p.driver, e: p.enabled, in: p.installed, s: p.status, m: p.message, models: p.models?.length }));
  await c.close();
} catch (e) { console.log("ERR", e); }
finally { await sidecar.stop(); console.log("exit", await sidecar.exited); }
