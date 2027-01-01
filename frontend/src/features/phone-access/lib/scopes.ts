import type { MessageKey } from "@/shared/lib/messages";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";

interface ScopeOption {
  readonly scope: string;
  readonly title: MessageKey;
  readonly hint: MessageKey;
  readonly warning?: MessageKey;
}

/** What a link can give, in the order of T3 (`packages/shared/src/authScopeOptions.ts`). */
export const SCOPE_OPTIONS: readonly ScopeOption[] = [
  { scope: "orchestration:read", title: "phone_access.scope.environment_read", hint: "phone_access.scope.environment_read.hint" },
  { scope: "orchestration:operate", title: "phone_access.scope.tasks", hint: "phone_access.scope.tasks.hint" },
  { scope: "settings:write", title: "phone_access.scope.settings", hint: "phone_access.scope.settings.hint" },
  { scope: "providers:manage", title: "phone_access.scope.providers", hint: "phone_access.scope.providers.hint" },
  { scope: "environment:maintain", title: "phone_access.scope.maintain", hint: "phone_access.scope.maintain.hint" },
  { scope: "preview:operate", title: "phone_access.scope.previews", hint: "phone_access.scope.previews.hint" },
  { scope: "diagnostics:read", title: "phone_access.scope.diagnostics", hint: "phone_access.scope.diagnostics.hint" },
  { scope: "terminal:read", title: "phone_access.scope.terminals_read", hint: "phone_access.scope.terminals_read.hint" },
  { scope: "terminal:operate", title: "phone_access.scope.terminals", hint: "phone_access.scope.terminals.hint", warning: "phone_access.scope.terminals.warning" },
  { scope: "source-control:write", title: "phone_access.scope.source_control", hint: "phone_access.scope.source_control.hint" },
  { scope: "filesystem:read", title: "phone_access.scope.files_read", hint: "phone_access.scope.files_read.hint" },
  { scope: "filesystem:write", title: "phone_access.scope.files", hint: "phone_access.scope.files.hint" },
  { scope: "access:read", title: "phone_access.scope.access_read", hint: "phone_access.scope.access_read.hint" },
  { scope: "access:write", title: "phone_access.scope.access", hint: "phone_access.scope.access.hint", warning: "phone_access.scope.access.warning" },
  { scope: "relay:read", title: "phone_access.scope.relay_read", hint: "phone_access.scope.relay_read.hint" },
  { scope: "relay:write", title: "phone_access.scope.relay", hint: "phone_access.scope.relay.hint" },
  { scope: "relay:configure", title: "phone_access.scope.relay_configure", hint: "phone_access.scope.relay_configure.hint", warning: "phone_access.scope.relay_configure.warning" },
];

const READ_ONLY = ["orchestration:read", "filesystem:read", "diagnostics:read", "terminal:read"];

/** What this person can give: a paired browser only what it has, the app on the computer all. */
export function ownOptions(): readonly ScopeOption[] {
  const { paired, pairedScopes = "" } = getRuntimeEnv();
  const own = pairedScopes.split(" ");
  return paired ? SCOPE_OPTIONS.filter(({ scope }) => own.includes(scope)) : SCOPE_OPTIONS;
}

/** T3's presets (`pairingScopePreset` in `client-runtime/src/environmentAccess.ts`). */
export function presetScopes(preset: "read-only" | "standard", options: readonly ScopeOption[]): readonly string[] {
  return options
    .map(({ scope }) => scope)
    .filter((scope) => (preset === "read-only" ? READ_ONLY.includes(scope) : scope !== "relay:configure"));
}

/** T3's rule (`togglePairingScopeSelection`): the use of a terminal needs the sight of it. */
export function toggleScope(chosen: readonly string[], scope: string): readonly string[] {
  if (chosen.includes(scope))
    return chosen.filter((item) => item !== scope && !(scope === "terminal:read" && item === "terminal:operate"));
  return [...new Set([...chosen, scope, ...(scope === "terminal:operate" ? ["terminal:read"] : [])])];
}
