/**
 * Facts that `src` copies from T3 code, because T3 does not send them. Each fact names the T3 code that it
 * was read from. The check fails when that code changes, or when T3 has a CLI that a table does not have.
 */
export type Part =
  /** The declaration, property or function with this name. */
  | { readonly file: string; readonly symbol: string }
  /** The statement around the first use of this text. */
  | { readonly file: string; readonly around: string }
  /** The files that use this name. A CLI that starts to use it changes the list. */
  | { readonly usersOf: string };

export interface FixedTable {
  readonly file: string;
  readonly name: string;
  /** Row, or `row.column`, to the T3 code behind it. */
  readonly from: Readonly<Record<string, ReadonlyArray<Part>>>;
  /** For a table with one row for each CLI: the CLIs that have no row on purpose. */
  readonly clisWithoutRow?: Readonly<Record<string, string>>;
}

const otel = "packages/shared/src/otelEnvironment.ts";
const steer = (file: string): Part => ({ file, symbol: "supportsActiveSteering" });
const acp = "packages/provider-acp/src/server";
const adapters = "apps/server/src/orchestration-v2/Adapters";
const acpSteer = [steer(`${acp}/capabilities.ts`), { file: `${acp}/adapter.ts`, symbol: "supportsActiveSteering" }] as const;
const acpImages = { file: `${acp}/adapter.ts`, symbol: "acpSupportsImagePrompts" } as const;

export const FIXED_TABLES: ReadonlyArray<FixedTable> = [
  {
    file: "src/models.ts",
    name: "CAPABILITIES",
    clisWithoutRow: {},
    from: {
      "codex.steer": [steer(`${adapters}/CodexAdapterSupport.ts`)],
      "codex.images": [{ file: `${adapters}/CodexAdapter.ts`, around: 'type: "image" as const' }],
      "claudeAgent.steer": [steer(`${adapters}/ClaudeAdapterSupport.ts`)],
      "claudeAgent.images": [{ file: `${adapters}/ClaudeAdapter.ts`, symbol: "SUPPORTED_CLAUDE_IMAGE_MIME_TYPES" }],
      "githubCopilot.steer": [steer("packages/provider-copilot/src/server/capabilities.ts")],
      "githubCopilot.images": [{ file: "packages/provider-copilot/src/server/images.ts", symbol: "copilotImages" }],
      "opencode.steer": [steer("packages/provider-opencode/src/server/capabilities.ts")],
      "opencode.images": [{ file: "packages/provider-opencode/src/server/OpenCodeRuntime.ts", symbol: "OPENCODE_NATIVE_IMAGE_MIMES" }],
      "cursor.steer": [steer("packages/provider-cursor/src/server/capabilities.ts")],
      "cursor.images": [{ file: "packages/provider-cursor/src/server/adapter.ts", around: "imageMimeTypeFromBytes(bytes)" }],
      "muse.steer": [steer("packages/provider-muse/src/server/capabilities.ts")],
      "muse.images": [{ file: "packages/provider-muse/src/server/adapter.ts", around: "imageMimeTypeFromBytes(bytes)" }],
      "pi.steer": [steer("packages/provider-pi/src/server/capabilities.ts")],
      "pi.images": [{ file: "packages/provider-pi/src/server/adapter.ts", around: "imageMimeTypeFromBytes(bytes)" }],
      "kiro.steer": [steer("packages/provider-kiro/src/server/constants.ts")],
      "kiro.images": [acpImages, { usersOf: "supportsImagePrompts" }],
      "antigravity.steer": [...acpSteer, { usersOf: "steersWithPrompt" }],
      "antigravity.images": [acpImages, { usersOf: "supportsImagePrompts" }],
      "fx.steer": [...acpSteer, { usersOf: "steersWithPrompt" }],
      "fx.images": [acpImages, { usersOf: "supportsImagePrompts" }],
      "acpRegistry.steer": [...acpSteer, { usersOf: "steersWithPrompt" }],
      "acpRegistry.images": [acpImages, { usersOf: "supportsImagePrompts" }],
      "*.replySuggestions": [{ usersOf: "offerablePromptSuggestion" }],
    },
  },
  {
    file: "src/providers.ts",
    name: "LOGINS",
    clisWithoutRow: {
      cursor: "T3 has no terminal sign-in for it: only its own browser sign-in or a key",
      acpRegistry: "providers.ts signs ACP agents in through T3's provider.auth calls",
    },
    from: {
      claudeAgent: [{ file: "apps/server/src/provider/ClaudeAuth.ts", around: 'spawnClaude(["auth", "login"' }],
      "*": [{ usersOf: "ProviderAuthFlow" }],
    },
  },
  {
    file: "src/providers.ts",
    name: "NEEDS_VENDOR_NAME",
    from: { "*": [{ usersOf: "removeMethod" }] },
  },
  {
    file: "src/providers.ts",
    name: "antigravity",
    from: {
      profile: [{ file: "apps/server/src/provider/antigravityAuthSupport.ts", symbol: "resolveAntigravityInstanceDirectories" }],
      env: [{ file: "apps/server/src/provider/antigravityAuthSupport.ts", symbol: "antigravityEnvironment" }],
    },
  },
  {
    file: "src/ids.ts",
    name: "PERMISSION_MODES",
    from: { "*": [{ file: "packages/contracts/src/providerPolicy.ts", symbol: "RuntimeMode" }] },
  },
  {
    file: "src/threads.ts",
    name: "UNLISTED_DRIVERS",
    from: { "*": [{ usersOf: "nativeSessions" }] },
  },
  {
    file: "src/approvals.ts",
    name: "ACP_DRIVERS",
    from: { "*": [{ file: `${acp}/adapter.ts`, symbol: "selectPermissionOptionId" }, { usersOf: "makeAcpAdapter" }] },
  },
  {
    file: "src/plan-mode.ts",
    name: "hasPlanMode",
    from: {
      "plan, architect": [{ file: `${acp}/adapter.ts`, symbol: "isAcpPlanModeId" }],
      'role: "mode"': [{ file: `${acp}/sessionConfig.ts`, around: 'option.category === "mode"' }, { file: `${acp}/sessionConfig.ts`, around: 'role: "mode",' }, { usersOf: 'role: "mode"' }],
    },
  },
  {
    file: "src/approvals.ts",
    name: "dismissQuestion",
    from: {
      codex: [{ file: `${adapters}/CodexAdapter.ts`, symbol: "respondToRuntimeRequest" }],
      opencode: [{ file: "packages/provider-opencode/src/server/adapter.ts", symbol: "respondToRuntimeRequest" }],
      muse: [{ file: "packages/provider-muse/src/server/adapter.ts", symbol: "respondToRuntimeRequest" }],
    },
  },
  {
    file: "src/sidecar.ts",
    name: "FATAL_EXIT_CODES",
    from: {
      "76": [{ file: "packages/contracts/src/desktopBootstrap.ts", symbol: "SERVER_EXIT_CODE_INCOMPATIBLE_DATABASE" }],
      "77": [{ file: "packages/contracts/src/desktopBootstrap.ts", symbol: "SERVER_EXIT_CODE_MANAGED_POLICY" }],
      "78": [{ file: "packages/contracts/src/desktopBootstrap.ts", symbol: "SERVER_EXIT_CODE_STATE_DIR_OWNED" }],
    },
  },
  {
    file: "src/sidecar.ts",
    name: "QUIET_ENV",
    from: {
      T3CODE_TELEMETRY_ENABLED: [{ file: otel, symbol: "resolveTelemetryStatus" }],
      T3CODE_TELEMETRY_TIER: [{ file: otel, symbol: "resolveTelemetryStatus" }],
      DO_NOT_TRACK: [{ file: otel, symbol: "resolveTelemetryStatus" }],
      T3CODE_OTEL_SDK_DISABLED: [{ file: otel, around: '"T3CODE_OTEL_SDK_DISABLED"' }],
    },
  },
  {
    file: "src/attachments.ts",
    name: "IMAGE_TYPES",
    from: {
      "*": [{ file: "packages/contracts/src/chatAttachment.ts", symbol: "PROVIDER_SEND_TURN_SUPPORTED_IMAGE_MIME_TYPES" }],
      MAX_IMAGE_BYTES: [{ file: "packages/contracts/src/chatAttachment.ts", symbol: "PROVIDER_SEND_TURN_MAX_IMAGE_BYTES" }],
    },
  },
];


/** T3 code that no table holds, but that a person must read again when it changes. */
export const WATCHED: ReadonlyArray<{ readonly why: string; readonly parts: ReadonlyArray<Part> }> = [
  {
    why: "a CLI could now restore files itself: at the pinned commit T3 rewinds only the conversation, and its checkpoints restore the files",
    parts: [
      { file: "packages/provider-core/src/server/ProviderAdapter.ts", symbol: "ProviderAdapterRollbackThreadInput" },
      { file: "apps/server/src/orchestration-v2/Adapters/ClaudeAdapter.ts", symbol: "rollbackThread" },
      { file: "packages/provider-opencode/src/server/v2/adapter.ts", symbol: "rollBackTo" },
      { usersOf: "rewindFiles" },
      { usersOf: "rollbackThread" },
    ],
  },
  {
    why: "Cursor's sign-in: the adapter refuses it because T3 has only a browser flow",
    parts: [{ file: "packages/provider-cursor/src/server/auth.ts", symbol: "makeCursorAuth" }],
  },
  {
    why: "the package list in docs/PACKAGING.md",
    parts: [
      { file: "scripts/build-cli-archive.ts", symbol: "stageRuntimeExternals" },
      { file: "scripts/lib/cli-external-packages.ts", symbol: "CLI_RUNTIME_EXTERNAL_PREFIXES" },
      { file: "scripts/lib/cli-external-packages.ts", symbol: "CURSOR_RUNTIME_DEPENDENCIES" },
      { file: "scripts/build-desktop-artifact.ts", symbol: "pruneOnnxBindings" },
      { file: "scripts/build-desktop-artifact.ts", symbol: "pruneCursorSdkBuilds" },
      { file: "apps/server/package.json", symbol: "dependencies" },
    ],
  },
  { why: "the Node version that Skynet ships, see docs/PACKAGING.md", parts: [{ file: "apps/server/package.json", symbol: "engines" }] },
];
export const partId = (part: Part): string =>
  "usersOf" in part ? `part:users of ${part.usersOf}` : `part:${part.file}#${"symbol" in part ? part.symbol : part.around}`;
export const allParts = (): ReadonlyArray<Part> => FIXED_TABLES.flatMap((table) => Object.values(table.from).flat()).concat(WATCHED.flatMap(({ parts }) => parts));
