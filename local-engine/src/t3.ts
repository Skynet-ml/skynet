/**
 * The only file that imports T3 Code (and T3's patched copy of Effect).
 * A T3 update shows its breakage here first. Other files import from "./t3.ts".
 */
import { CLIENT_CAPABILITIES_QUERY_PARAM, HTTP_USAGE_LIMIT_SOURCES_CAPABILITY, ORCHESTRATION_PROTOCOL_QUERY_PARAM, ORCHESTRATION_PROTOCOL_VERSION, SETTINGS_SECRET_REFERENCES_CAPABILITY } from "@t3tools/contracts/environment";
import { WsRpcGroup } from "@t3tools/contracts/rpc";
import type { WsRpcProtocolClient } from "@t3tools/client-runtime/rpc";
import { OrchestrationV2ThreadHistoryPage } from "@t3tools/contracts/orchestrationV2";
import type * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import type * as Scope from "effect/Scope";
import * as RpcClient from "effect/rpc/RpcClient";
import { initializeGT } from "gt-i18n";

// T3 words its errors through gt-i18n. Without this, each error becomes "Cannot read I18nConfig".
await initializeGT({ defaultLocale: "en" });

export { CLIENT_CAPABILITIES_QUERY_PARAM, HTTP_USAGE_LIMIT_SOURCES_CAPABILITY, ORCHESTRATION_PROTOCOL_QUERY_PARAM, ORCHESTRATION_PROTOCOL_VERSION, SETTINGS_SECRET_REFERENCES_CAPABILITY };
export { ORCHESTRATION_PROTOCOL_HEADER } from "@t3tools/contracts/environment";

/** T3 does not export its own client factory, so the client is built from the public RPC group. */
export const makeRpcClient = RpcClient.make(WsRpcGroup) as unknown as Effect.Effect<
  WsRpcProtocolClient,
  never,
  RpcClient.Protocol | Scope.Scope
>;

// RPC names and types.
export { WS_METHODS } from "@t3tools/contracts/rpc";
export { latestResultCompletedAt, ORCHESTRATION_V2_WS_METHODS as ORCHESTRATION } from "@t3tools/contracts/orchestrationV2";
export type {
  EnvironmentRpcInput as RpcInput,
  EnvironmentRpcStreamValue as RpcStreamValue,
  EnvironmentRpcSuccess as RpcSuccess,
  EnvironmentStreamRpcTag as StreamTag,
  EnvironmentUnaryRpcTag as UnaryTag,
  WsRpcProtocolClient,
} from "@t3tools/client-runtime/rpc";
export { normalizeProviderAccentColor } from "@t3tools/client-runtime/state/provider-instance-display";
export { layerRemoteHttpClient } from "@t3tools/client-runtime/rpc";

// The editors that T3 can start, with their names, and the link that opens one on another computer.
export { EDITORS, buildRemoteOpenUrl } from "@t3tools/contracts/editor";

// Keyboard shortcuts: T3 owns the defaults and the syntax.
export { DEFAULT_RESOLVED_KEYBINDINGS, parseKeybindingShortcut, parseKeybindingWhenExpression } from "@t3tools/shared/keybindings";

// Sign-in to the sidecar.
export {
  bootstrapRemoteBearerSession,
  resolveRemoteWebSocketConnectionUrl,
} from "@t3tools/client-runtime/authorization";
export { AuthAdministrativeClientScopes, AuthStandardClientScopes } from "@t3tools/contracts/auth";

// Thread state: T3's own reducer builds it, the adapter only reads the result.
export {
  applyThreadHistoryPage,
  applyThreadStreamItem,
  initialThreadStreamState,
  type ThreadStreamState,
} from "@t3tools/client-runtime/state/thread-stream";
export {
  needsWorkspaceBasenameLookup,
  pickCaseInsensitiveLinkMatch,
  pickProjectLinkMatch,
  pickWorkspaceLinkMatch,
  WORKSPACE_BASENAME_LOOKUP_LIMIT,
  workspaceLinkLookupQuery,
} from "@t3tools/client-runtime/workspace-basename-lookup";
export { resolveWorkspaceFilePath } from "@t3tools/shared/path";
export { derivePendingThreadRequests } from "@t3tools/client-runtime/state/thread-requests";
export { turnItemNeedsDetailFetch, turnItemOutputText } from "@t3tools/client-runtime/work-log/item-detail";
export { latestProviderTurnForAttempt } from "@t3tools/contracts/orchestrationV2";

/** Reads the JSON of `GET /api/orchestration/threads/:id/history`. */
export const decodeThreadHistoryPage = Schema.decodeUnknownPromise(Schema.toCodecJson(OrchestrationV2ThreadHistoryPage));

// Contract types.
export type {
  OrchestrationV2Command as T3Command,
  OrchestrationV2ShellStreamItem as T3ShellItem,
  OrchestrationV2ThreadProjection as T3Projection,
  OrchestrationV2ThreadShell as T3ThreadShell,
  OrchestrationV2ThreadStreamItem as T3ThreadItem,
  OrchestrationV2TurnItem as T3TurnItem,
} from "@t3tools/contracts/orchestrationV2";
export type { DesktopBackendBootstrap } from "@t3tools/contracts/desktopBootstrap";
export type { DesktopHostTelemetrySnapshot, HostPressure } from "@t3tools/contracts/resourceTelemetry";
export { hostPressureCulprit, hostPressureRanking, hostPressureWarningKinds } from "@t3tools/contracts/resourceTelemetry";
export type { ServerConfig, ServerProvider } from "@t3tools/contracts/server";
export { isProviderTextGenerationCapable } from "@t3tools/contracts/server";

// Usage, context and terminals.
export { fileContentRevision } from "@t3tools/shared/fileContentRevision";
export { themeColorToHex } from "@t3tools/shared/themeColors";
export { themeCssValueFetches, themeCssWithoutDeclarations } from "@t3tools/shared/themeCss";
export { parseThemeFile } from "@t3tools/shared/themeFile";
export { BUILT_IN_THEMES, getThemeColorsForAppearance, type ThemeColorRole, type ThemeColors, type ThemeDefinition } from "@t3tools/shared/themePalettes";
export type { EnvironmentTheme } from "@t3tools/contracts/server";
export { AvccDemuxer, avcCodecString, parseSemuPacket, scanAccessUnit } from "@t3tools/client-runtime/device/stream";
export { extractPng } from "@t3tools/shared/png";
export { exhaustedUsageWindow, resolveNewThreadModelSelection } from "@t3tools/shared/usageLimits";
export { buildWrappedReport, WRAPPED_MIN_PROMPTS, type WrappedReport as T3WrappedReport } from "@t3tools/shared/wrappedReport";
export { WRAPPED_UNTIL } from "@t3tools/shared/wrappedEveryone";
export { wrappedMachines, wrappedSpendSince } from "@t3tools/shared/wrappedMachines";
export type { ServerTraceDiagnosticsResult as T3TraceDiagnostics } from "@t3tools/contracts/server";
export { pendingBackgroundTurnItems } from "@t3tools/shared/orchestrationV2PendingBackgroundWork";
export { projectScriptRuntimeEnv } from "@t3tools/shared/projectScripts";
export { withLegacyUltracodeEffort } from "@t3tools/shared/model";
export {
  deriveLatestContextWindowSnapshot,
  keptProviderTurns,
  latestProviderTurnTokenUsage,
} from "@t3tools/client-runtime/state/context-window";
export { DEFAULT_SNOOZE_PRESETS, globalIdleCompaction, IDLE_COMPACTION_MODES, idleCompactionPatch, resolveProjectProviderInstanceEnabled } from "@t3tools/contracts/settings";
export { resolveNewThreadEnvMode, resolveProjectSettings } from "@t3tools/shared/projectSettings";
export { parseT3ProjectFile } from "@t3tools/shared/t3ProjectFile";
export { getAddProjectInitialQuery, getCloneDestinationPath, getCloneDirectoryPath, projectSubdirectory } from "@t3tools/client-runtime/operations/projects";
export { cloneUrlForProtocol, cloneUrlProtocol, withoutRemoteUrlCredentials } from "@t3tools/shared/cloneUrl";
export { resolveWorktreeCleanup } from "@t3tools/shared/projectSettings";
export { resolveServerBackgroundActivitySettings } from "@t3tools/shared/backgroundActivitySettings";
export { nextTextGeneratorId } from "@t3tools/client-runtime/text-generators";
export { draftOf, draftProblem, initialDraft, saveServerDraft, siblingServers, takenServerNames, type McpServerDraft, type McpServerFormMode } from "@t3tools/client-runtime/mcp-server-form";
export { canSetMcpStartup, isAgentMcpServerInT3 } from "@t3tools/client-runtime/tools-settings";
export { isAgentMcpServerOff, isT3McpServer } from "@t3tools/shared/agentTools";
export { suggestMcpServerName } from "@t3tools/contracts/agentTools";
export { isSecretReference } from "@t3tools/contracts/settingsSecretValue";
export { secretForUrlOrSaved } from "@t3tools/client-runtime/secret-request";
export { usageSourceId, usageSourceKeyProblem, usageSourceName, usageSourceUrlProblem, usageSourceWithUrl } from "@t3tools/client-runtime/usage-sources";
export { presentThreadShell, resolveThreadProviderStack } from "@t3tools/client-runtime/state/models";
export { canDetachThreadProviderSession, resolveLatestMergeBackRun } from "@t3tools/client-runtime/state/thread-workflows";
export { canResumeThread, deriveResumableRunId, deriveThreadRuntime } from "@t3tools/client-runtime/state/thread-execution";
export { workspacePreparationRetryRunIds } from "@t3tools/client-runtime/state/turn-item-presentation";
export {
  deriveThreadRelationshipGraph,
  immediateThreadRelationships,
  isParentThreadRelationship,
  orderWebThreadLineageRows,
  resolveMergeBackTargetThreadId,
  selectLatestSubagentsByChildThread,
  threadRelationshipRowStatus,
} from "@t3tools/client-runtime/state/thread-relationships";
export { canStopNativeSubagent } from "@t3tools/contracts/orchestrationV2";
export { effectiveSnoozed } from "@t3tools/client-runtime/state/thread-settled";
export { activeOrderKeyAt, activeThreadSortKey, planPinnedReorder } from "@t3tools/client-runtime/state/thread-sort";
export { hasUnseenCompletion } from "@t3tools/client-runtime/state/thread-status";
export { topOfPinnedRunOrderKey } from "@t3tools/shared/pinOrderKey";
export { chunkTerminalWrite } from "@t3tools/contracts/terminal";
export { allowedPullRequestMergeMethods, allowedPullRequestUpdateMethods, canPerformPullRequestAction } from "@t3tools/client-runtime/pull-request-actions";
export { canEditPullRequestChangeRequest, canEditPullRequestComment } from "@t3tools/client-runtime/pull-request-editing";
export { canReactPullRequestComment, canReactPullRequestDescription } from "@t3tools/client-runtime/pull-request-reactions";
export { pullRequestStackMergeScope } from "@t3tools/client-runtime/pull-request-stack";
export {
  pullRequestAuthorPriority,
  pullRequestListLines,
  pullRequestMergeReadinessTier,
  resolveThreadCurrentPullRequestLink,
  resolveThreadPullRequestBadge,
  resolveThreadPullRequestChains,
} from "@t3tools/client-runtime/thread-pull-requests";
export { accountRuleChange, hostAccountSettings, hostAccountsUpdate, newOverrideAccount } from "@t3tools/client-runtime/source-control-accounts";
export { readHostCredentialSettings, sourceControlClients } from "@t3tools/client-runtime/source-control-clients";
export { hostTokenCredential, isCredentialSet, sourceControlCredentials, type SourceControlCredential } from "@t3tools/client-runtime/source-control-credentials";
export { pullRequestArtifactDocument } from "@t3tools/shared/pullRequestArtifact";

export {
  readWorkflowQuestion,
  workflowAgentSummary,
  workflowAnswer,
  workflowReferenceLabel,
  workflowResultLines,
} from "@t3tools/client-runtime/workflows";
export { deriveWorkflowGroups, projectedSubagentsToRuntime, type RuntimeSubagent as T3Subagent } from "@t3tools/client-runtime/state/subagentRuntime";
export { reportedScheduledRunStatus, scheduledTaskEffectiveSendMode, scheduledTaskThreadMode } from "@t3tools/contracts/scheduledTask";
export type {
  ScheduledTask as T3ScheduledTask,
  ScheduledTaskUpsertInput as T3ScheduledTaskUpsert,
  ScheduledTaskWebhookDelivery as T3WebhookDelivery,
} from "@t3tools/contracts/scheduledTask";
export { applyWorkflowRunsUpdate } from "@t3tools/contracts/workflow";
export type {
  WorkflowQuestion as T3WorkflowQuestion,
  WorkflowRun as T3WorkflowRun,
  WorkflowRunsSnapshot as T3WorkflowRunsSnapshot,
  WorkflowStep as T3WorkflowStep,
} from "@t3tools/contracts/workflow";

/** T3 ids are branded strings. This gives a plain string the id type that the call expects. */
export const id = <T extends string>(value: string): T => value as T;

// T3's patched Effect. Always use this copy.
export * as Cause from "effect/Cause";
export * as DateTime from "effect/DateTime";
export * as Duration from "effect/Duration";
export * as Effect from "effect/Effect";
export * as Exit from "effect/Exit";
export * as Fiber from "effect/Fiber";
export * as Layer from "effect/Layer";
export * as Option from "effect/Option";
export * as Schedule from "effect/Schedule";
export * as Scope from "effect/Scope";
export * as Stream from "effect/Stream";
export * as RpcClient from "effect/rpc/RpcClient";
export * as RpcSerialization from "effect/rpc/RpcSerialization";
export * as Socket from "effect/socket/Socket";
// Node's own WebSocket does not tell the headers of a refusal.
export { WebSocket, WebSocketServer, createWebSocketStream } from "@effect/platform-node/NodeWS";

// A chat that came from another computer.
export { isMovedThreadId, linkOriginIsFenced } from "@t3tools/contracts/orchestrationV2";

// Pairing of T3's own phone app.
export type { AuthClientSession, AuthPairingLink } from "@t3tools/contracts/auth";
export { buildPairingAppLink, setPairingTokenOnUrl } from "@t3tools/shared/remote";

// The pages and the MCP apps that tools draw in a chat.
export { htmlRenderFromToolItem, mcpAppFromToolItem } from "@t3tools/shared/toolOutput";
export { injectMcpAppCookieBootstrap, injectMcpAppCsp, injectMcpAppDocumentBootstrap, injectMcpAppThemeBootstrap } from "@t3tools/shared/mcpApp";

// T3's own rules for a search in the messages.
export { messageMatcher } from "@t3tools/shared/paletteSearch";
export { plainSearchText } from "@t3tools/server/src/orchestration-v2/messageSearchIndex.ts";
export { buildSearchSnippet } from "@t3tools/server/src/orchestration-v2/ThreadSearch.ts";
// The link of T3's server to its own package. The adapter's links do not have it.
export * as SecretResolver from "@t3tools/server/node_modules/@t3tools/secret-provider-core/src/server/SecretResolver.ts";
export { BUILT_IN_SECRET_PROVIDER_DRIVER_LIST } from "@t3tools/server/src/secrets/secretProviderDefinitions.ts";
export { withoutWebhookUrlToken } from "@t3tools/server/src/scheduledTasks/webhookUrlToken.ts";
// Dictation and reading aloud.
export { SPEECH_STREAM_MAX_CHUNK_BYTES, SPEECH_STREAM_PATH } from "@t3tools/contracts/speech";
export { encodeSpeechPcmRequest } from "@t3tools/shared/speech";
// T3 Connect.
export { connectDeviceVerificationCode, type AuthConnectDevice } from "@t3tools/contracts/auth";
export type { EnvironmentCloudLinkStateResult as T3LinkState } from "@t3tools/contracts/environmentHttp";
export { cloudChangeReplacesLink, isManagedTunnelActive, t3ConnectMcpUrl } from "@t3tools/client-runtime/t3-connect-state";
export { hostRequestObservedLabel, verifiedHostRequestCode } from "@t3tools/client-runtime/relay";
export type { RelayClientEnvironmentRecord, RelayHostRequest } from "@t3tools/contracts/relay";
// Computers that the user reaches by SSH: T3's own launcher, tunnel and password prompt.
export { isSshAuthFailure, SshPasswordPrompt } from "@t3tools/ssh/auth";
export { discoverSshHosts } from "@t3tools/ssh/config";
export { SshPasswordPromptError } from "@t3tools/ssh/errors";
export { buildRemoteLaunchScript, SshEnvironmentManager } from "@t3tools/ssh/tunnel";
export { extractDistroFromUncPath, isValidDistroName, parseWslDistroList, wslUncPathToLinuxPath } from "@t3tools/desktop/src/wsl/wslPathParsing.ts";
export { layer as netLayer } from "@t3tools/shared/Net";
export { manageTailscaleServe, readTailscaleServeRootHolder } from "@t3tools/tailscale";
export type { DesktopSshEnvironmentTarget as SshTarget } from "@t3tools/contracts/ipc";
export { layer as nodeCryptoLayer } from "@effect/platform-node/NodeCrypto";
export { layer as nodeServicesLayer } from "@effect/platform-node/NodeServices";
export * as ChildProcess from "effect/process/ChildProcess";
export * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";
export { layer as fetchHttpLayer } from "effect/http/FetchHttpClient";
export * as Logger from "effect/Logger";
export * as ManagedRuntime from "effect/ManagedRuntime";
