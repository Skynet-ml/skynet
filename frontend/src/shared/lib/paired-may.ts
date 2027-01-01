import pairedCalls from "@/shared/lib/paired-calls.json";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";

/** Each call with the T3 scopes that it needs. `test_paired_screens.py` keeps it equal to the table of the backend. */
const SCOPES = new Map(pairedCalls.map(([method, path, scopes]) => [`${method} ${path}`, scopes!.split(" ").filter(Boolean)]));

/**
 * Whether this browser may make a call, for example `POST /local/engine/turns`. The app on the computer may make all.
 *
 * It only decides what the page shows. The backend checks each call itself.
 */
export function pairedMay(call: string): boolean {
  const { paired, pairedScopes = "" } = getRuntimeEnv();
  if (!paired) return true;
  const granted = pairedScopes.split(" ");
  return SCOPES.get(call)?.every((scope) => granted.includes(scope)) ?? false;
}
