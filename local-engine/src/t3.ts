/**
 * The only file that imports T3 Code (and T3's patched copy of Effect).
 * A T3 update shows its breakage here first. Other files import from "./t3.ts".
 */
import { ORCHESTRATION_PROTOCOL_QUERY_PARAM, ORCHESTRATION_PROTOCOL_VERSION } from "@t3tools/contracts/environment";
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

export { ORCHESTRATION_PROTOCOL_QUERY_PARAM, ORCHESTRATION_PROTOCOL_VERSION };
export { ORCHESTRATION_PROTOCOL_HEADER } from "@t3tools/contracts/environment";

/** T3 does not export its own client factory, so the client is built from the public RPC group. */
export const makeRpcClient = RpcClient.make(WsRpcGroup) as unknown as Effect.Effect<
  WsRpcProtocolClient,
  never,
  RpcClient.Protocol | Scope.Scope
>;

// RPC names and types.
export { WS_METHODS } from "@t3tools/contracts/rpc";
export { ORCHESTRATION_V2_WS_METHODS as ORCHESTRATION } from "@t3tools/contracts/orchestrationV2";
export type {
  EnvironmentRpcInput as RpcInput,
  EnvironmentRpcStreamValue as RpcStreamValue,
  EnvironmentRpcSuccess as RpcSuccess,
  EnvironmentStreamRpcTag as StreamTag,
  EnvironmentUnaryRpcTag as UnaryTag,
  WsRpcProtocolClient,
} from "@t3tools/client-runtime/rpc";
export { layerRemoteHttpClient } from "@t3tools/client-runtime/rpc";

// Sign-in to the sidecar.
export {
  bootstrapRemoteBearerSession,
  resolveRemoteWebSocketConnectionUrl,
} from "@t3tools/client-runtime/authorization";
export { AuthStandardClientScopes } from "@t3tools/contracts/auth";

// Thread state: T3's own reducer builds it, the adapter only reads the result.
export {
  applyThreadHistoryPage,
  applyThreadStreamItem,
  initialThreadStreamState,
  type ThreadStreamState,
} from "@t3tools/client-runtime/state/thread-stream";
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
export type { ServerConfig, ServerProvider } from "@t3tools/contracts/server";
export { isProviderTextGenerationCapable } from "@t3tools/contracts/server";

// Usage, context and terminals.
export { fileContentRevision } from "@t3tools/shared/fileContentRevision";
export { AvccDemuxer, avcCodecString, parseSemuPacket, scanAccessUnit } from "@t3tools/client-runtime/device/stream";
export { extractPng } from "@t3tools/shared/png";
export { exhaustedUsageWindow } from "@t3tools/shared/usageLimits";
export { buildWrappedReport, type WrappedReport as T3WrappedReport } from "@t3tools/shared/wrappedReport";
export type { ServerTraceDiagnosticsResult as T3TraceDiagnostics } from "@t3tools/contracts/server";
export { pendingBackgroundTurnItems } from "@t3tools/shared/orchestrationV2PendingBackgroundWork";
export { projectScriptRuntimeEnv } from "@t3tools/shared/projectScripts";
export { withLegacyUltracodeEffort } from "@t3tools/shared/model";
export {
  deriveLatestContextWindowSnapshot,
  keptProviderTurns,
  latestProviderTurnTokenUsage,
} from "@t3tools/client-runtime/state/context-window";
export { DEFAULT_SNOOZE_PRESETS, globalIdleCompaction, IDLE_COMPACTION_MODES, idleCompactionPatch } from "@t3tools/contracts/settings";
export { presentThreadShell } from "@t3tools/client-runtime/state/models";
export { resolveLatestMergeBackRun } from "@t3tools/client-runtime/state/thread-workflows";
export { effectiveSnoozed } from "@t3tools/client-runtime/state/thread-settled";
export { chunkTerminalWrite } from "@t3tools/contracts/terminal";
export { allowedPullRequestMergeMethods, allowedPullRequestUpdateMethods, canPerformPullRequestAction } from "@t3tools/client-runtime/pull-request-actions";

export {
  readWorkflowQuestion,
  workflowAgentSummary,
  workflowAnswer,
  workflowReferenceLabel,
  workflowResultLines,
} from "@t3tools/client-runtime/workflows";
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
export * as Effect from "effect/Effect";
export * as Exit from "effect/Exit";
export * as Fiber from "effect/Fiber";
export * as Layer from "effect/Layer";
export * as Schedule from "effect/Schedule";
export * as Scope from "effect/Scope";
export * as Stream from "effect/Stream";
export * as RpcClient from "effect/rpc/RpcClient";
export * as RpcSerialization from "effect/rpc/RpcSerialization";
export * as Socket from "effect/socket/Socket";

// Pairing of T3's own phone app.
export type { AuthClientSession, AuthPairingLink } from "@t3tools/contracts/auth";
export { buildPairingAppLink, setPairingTokenOnUrl } from "@t3tools/shared/remote";
