"""Run a Mac app chat on the user's own ``pi`` CLI through ``pi --mode rpc``, as T3 Code does.

Ported from T3 Code: ``packages/provider-pi/src/server/adapter.ts`` (RPC
commands, ``extension_ui_request`` approvals and questions, Stop, steering,
``agent_settled`` turn end, tool items, subagent tasks, usage, compaction,
retries, extension errors, thinking level, service tier, image prompts, and the ``--fork`` /
``fork`` rollback),
``mcpInjection.ts`` (``piLaunch`` arguments and environment), ``status.ts``
(``parseDiscoveredModels``) and ``mcpExtensionSource.ts``
(``PI_T3_MCP_EXTENSION_SOURCE``, cut to the MCP bridge and the permission gate).

Pi leaves permission policy to extensions. The bridge extension below gates
every tool call by the runtime mode and asks through ``ctx.ui.confirm``, which
Pi sends over RPC as an ``extension_ui_request``. It also registers Skynet's
MCP tools: it calls the MCP server over HTTP with the bearer token from its
environment, so the token is never in argv or in a file.

Skynet's own subagent tool, ``skynet_subagent``, runs each subagent as a
separate ``pi`` with the parent chat's config: the same runtime mode, gate,
MCP server and folder. The tool offers the models and efforts that this Pi
reports, checked by the same catalogue rules as a remote chat's ``subagent`` tool.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import html
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from core.api.model_catalog import CatalogModel
from core.async_tasks import log_failure
from core.local import cli_settings, tool_images
from core.local.chat_providers import kept_clis
from core.local.chat_providers.base import (
    ApprovalDecision,
    ApprovalKind,
    ApprovalRequested,
    Attachment,
    BackgroundEnded,
    ChatMode,
    CommandsListed,
    ContextCompacted,
    ContextItem,
    FileChange,
    InputOption,
    InputQuestion,
    Notice,
    ProviderEvent,
    ProviderModel,
    ReasoningDelta,
    RequestWithdrawn,
    SessionConfig,
    SignedOutModels,
    SubagentOutcome,
    TextDelta,
    ToolFinished,
    ToolKind,
    ToolOutputDelta,
    ToolsListed,
    ToolStarted,
    TurnCompleted,
    TurnOptions,
    UsageLimitReached,
    UsageUpdated,
    UserInputRequested,
    mcp_name,
)
from core.local.chat_providers.context_split import Counter, Parts, count_parts, estimated_split, shown_path
from core.local.chat_providers.kept_clis import record_cli, stop_cli
from core.local.claude_code import cli_argv, find_cli, search_path, windows_env
from core.local.cli_accounts import listing_env
from core.local.cli_commands import CliCommand, clean, resolve_command, split_command
from core.local.cli_probe import cli_env
from core.platform_compat import IS_WINDOWS, kill_tree, new_group_kwargs
from core.service_gateway.agents.subagents import (
    STOPPED_REPORT,
    SubagentCatalog,
    SubagentPickError,
    build_catalog,
    resolve_pick,
    subagent_mcp_url,
    tool_parameters,
)

PROVIDER_ID = "pi"
# T3's PI_INHERIT_MODEL_SLUG: keep Pi's configured default model.
DEFAULT_MODEL = "default"
URL_ENV = "SKYNET_MCP_URL"
TOKEN_ENV = "SKYNET_MCP_BEARER_TOKEN"
NAME_ENV = "SKYNET_MCP_NAME"
MODE_ENV = "SKYNET_PI_RUNTIME_MODE"
CODE_MODE_ENV = "SKYNET_PI_CODE_MODE"
EXTENSION_PATH_ENV = "SKYNET_PI_MCP_EXTENSION_PATH"
# The texts for a used-up plan, from Pi's own list of errors that it does not retry. The general texts of that
# list, such as "billing" and "quota exceeded", are not here, because other errors carry them too.
_USAGE_LIMIT = re.compile(
    r"GoUsageLimitError|FreeUsageLimitError|Monthly usage limit reached|insufficient_quota"
    r"|subscription_sharing_(?:usage|workplace_individual_usage)_limit_exceeded"
    r"|\"code\"\s*:\s*\"?1308(?![0-9])|Monthly Google AI Ultra allowance reached"
    r"|reached (?:your monthly|today's) .*?(?:allowance|limit)"
)
# Pi says this for each refusal of the ChatGPT service, also for a short one. Only a used-up plan has a reset time.
_CHATGPT_LIMIT = re.compile(r"You have hit your ChatGPT usage limit.*?Try again in ~(\d+) min")
_EXTENSION_FILE = "skynet-pi-mcp-extension.ts"
_SYSTEM_PROMPT_FILE = "skynet-system-prompt.md"
_REQUEST_TIMEOUT_SECONDS = 60.0
# T3's PI_REQUEST_TIMEOUT_MS is 15 s; the first launch loads extensions and the MCP catalog.
_STATE_TIMEOUT_SECONDS = 15.0
_STOP_GRACE_SECONDS = 3.0
_STDOUT_LIMIT = 16 * 1024 * 1024
_STDERR_TAIL = 4000
# T3's mcpInjection: `auto` maps to approval-required, because Pi has no auto reviewer.
_RUNTIME_MODES = {
    ChatMode.SUPERVISED: "approval-required",
    ChatMode.AUTO_ACCEPT_EDITS: "auto-accept-edits",
    ChatMode.AUTO: "approval-required",
    ChatMode.FULL_ACCESS: "full-access",
}
# T3's PI_SUPPORTED_RUNTIME_MODES: Pi has no auto reviewer, so no Auto.
_MODES = (ChatMode.SUPERVISED, ChatMode.AUTO_ACCEPT_EDITS, ChatMode.FULL_ACCESS)
# The same models as ``ANTHROPIC_FAST_MODE_MODELS`` in the extension.
_ANTHROPIC_FAST_MODELS = frozenset({"claude-fable-5-2", "claude-mythos-5-2", "claude-opus-5-5"})
_CONFIRM_TITLE = re.compile(r"^Allow (\S+)\?$")
_QUESTION_DIALOGS = {"select", "input", "editor"}
_SHELL_TOOLS = {"bash", "powershell"}
_FILE_READ_TOOLS = {"read", "grep", "find", "ls"}
# T3's PI_THINKING_LEVELS; Pi rejects any other `set_thinking_level` value.
_THINKING_LEVELS = {"off", "minimal", "low", "medium", "high", "xhigh", "max"}
SERVICE_TIER_COMMAND = "skynet-service-tier"
# A Skynet-specific name, so the tool does not clash with a user's own Pi `subagent` extension.
SUBAGENT_TOOL = "skynet_subagent"
SUBAGENT_COMMAND = "skynet-subagents"
MCP_COMMAND = "skynet-mcp"
_SUBAGENT_DIALOG = "skynet-subagent:"
# The status key under which the extension sends every tool name of the session.
_TOOLS_STATUS = "skynet-tools"
_CONTEXT_STATUS = "skynet-context"
_SKILL_LIST = re.compile(r"<available_skills>.*?</available_skills>", re.DOTALL)
_SKILL = re.compile(r"<skill>\s*<name>(.*?)</name>.*?</skill>", re.DOTALL)
# A subagent starts no other subagent: neither Skynet's nor one from the user's own Pi extension.
_CHILD_EXCLUDED_TOOLS = f"subagent,{SUBAGENT_TOOL}"
# Pi's thinking levels above `off`, lowest first (pi-ai `getSupportedThinkingLevels`).
_PI_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
_SUBAGENT_DESCRIPTION = (
    "Run a subagent: a separate Pi that does one task and returns its final answer. It has your tools, "
    "except the subagent tools and the tools that ask the user or move the chat, and your permission mode, and each of its tool calls asks for approval as yours do. It sees only "
    "the task. Pick a model from the list, or leave it out for your own. Set an effort only when the user "
    "asked for one; without it, the model's default runs."
)
# T3's fork launch: a short-lived Pi that loads no extension or tool, so nothing runs unattended.
_FORK_ARGS = ["--offline", "--no-extensions", "--no-tools"]
# Pi's package.json needs Node >= 22.19. A GUI app's PATH can find an older node first (for example
# /usr/local/bin before nvm), and Pi's `#!/usr/bin/env node` then dies on a missing `node:module` export.
_PI_MIN_NODE = (22, 19)
# No Volta folder, and no shim (Volta's `volta-shim`, or a `shims` folder of asdf, nodenv or mise): a
# shim's version follows the project's pin, so a probe from the backend's folder can read a different
# Node than Pi then runs in the project.
_NODE_FOLDERS = ("~/.nvm/versions/node/*/bin", "~/.local/share/fnm/node-versions/*/installation/bin")
_EOF = object()
_SETTLED = object()
# Pi began a turn by itself.
_WOKE = object()
_EXIT_POLL_SECONDS = 5.0
# The pi-subagents package lists its background runs in this widget (T3 ``parsePiSubagentAsyncSnapshot``).
_ASYNC_WIDGET = "subagent-async"
_ASYNC_PREFIX = "PI_SUBAGENT_ASYNC_JSON:"
_ASYNC_OUTCOMES: dict[str, SubagentOutcome] = {
    "complete": "completed",
    "completed": "completed",
    "partial": "completed",
    "failed": "failed",
    "rejected": "failed",
    "stopped": "cancelled",
}
# Pi runs this built-in by a request, and ``get_commands`` leaves it out.
_COMPACT = "compact"

EXTENSION_SOURCE = r"""
import { type ExtensionAPI } from "@earendil-works/pi-coding-agent";
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import { Type } from "typebox";

const URL_ENV = "SKYNET_MCP_URL";
const TOKEN_ENV = "SKYNET_MCP_BEARER_TOKEN";
const NAME_ENV = "SKYNET_MCP_NAME";
const RUNTIME_MODE_ENV = "SKYNET_PI_RUNTIME_MODE";
const CODE_MODE_ENV = "SKYNET_PI_CODE_MODE";
const EXTENSION_PATH_ENV = "SKYNET_PI_MCP_EXTENSION_PATH";
const PROTOCOL = "2025-06-18";
const READ_ONLY_TOOLS = new Set(["read", "grep", "find", "ls"]);
const FILE_CHANGE_TOOLS = new Set(["edit", "write"]);
const SERVICE_TIER_COMMAND = "skynet-service-tier";
const SUBAGENT_TOOL = "skynet_subagent";
const SUBAGENT_COMMAND = "skynet-subagents";
const MCP_COMMAND = "skynet-mcp";
const SUBAGENT_DIALOG = "skynet-subagent:";
const TOOLS_STATUS = "skynet-tools";
const CONTEXT_STATUS = "skynet-context";
const CODE_MODE_TOOL = "codemode";
const CODE_MODE_ENTRY = "skynet-code-mode";
const ANTHROPIC_FAST_MODE_MODELS = new Set(["claude-fable-5-2", "claude-mythos-5-2", "claude-opus-5-5"]);

type RuntimeMode = "approval-required" | "auto-accept-edits" | "full-access";

type JsonRpcResponse = {
  readonly id?: number | string;
  readonly result?: unknown;
  readonly error?: { readonly message?: string };
};

type McpTool = {
  readonly name: string;
  readonly description?: string;
  readonly inputSchema?: Record<string, unknown>;
};

function env(name: string): string | undefined {
  const value = process.env[name];
  return value && value.length > 0 ? value : undefined;
}

const SERVER_NAME = env(NAME_ENV) ?? "skynet";

function runtimeMode(): RuntimeMode {
  const value = env(RUNTIME_MODE_ENV);
  return value === "approval-required" || value === "auto-accept-edits" || value === "full-access"
    ? value
    : "full-access";
}

function isInside(root: string, target: string): boolean {
  return target.startsWith(root.endsWith(NodePath.sep) ? root : root + NodePath.sep) && target !== root;
}

// Pi's built-in edit/write normalize these forms before resolving against cwd.
function resolveEditPath(input: string, cwd: string): string | undefined {
  let path = input.replace(/[  -   　]/g, " ");
  if (path.startsWith("@")) path = path.slice(1);
  if (path === "~") path = NodeOS.homedir();
  else if (path.startsWith("~/")) path = NodePath.join(NodeOS.homedir(), path.slice(2));
  if (path.startsWith("file://")) path = NodeURL.fileURLToPath(path);
  if (path.length === 0 || path.includes("\0")) return;
  return NodePath.resolve(cwd, path);
}

async function isWorkspaceEdit(toolName: string, input: unknown, cwd: string): Promise<boolean> {
  if (typeof input !== "object" || input === null || !("path" in input) ||
    typeof input.path !== "string" || typeof cwd !== "string" || !NodePath.isAbsolute(cwd)) return false;
  try {
    const launchCwd = process.cwd();
    const root = await NodeFSP.realpath(launchCwd);
    if (cwd !== launchCwd && await NodeFSP.realpath(cwd) !== root) return false;
    const target = resolveEditPath(input.path, cwd);
    if (target === undefined || (!isInside(cwd, target) && !isInside(root, target))) return false;
    let candidate = target;
    for (;;) {
      const real = await NodeFSP.realpath(candidate).catch((error: NodeJS.ErrnoException) => {
        if (toolName === "write" && error.code === "ENOENT") return undefined;
        throw error;
      });
      if (real !== undefined) {
        if (candidate === target) {
          if (!isInside(root, real)) return false;
          const file = await NodeFSP.stat(real);
          return file.isFile() && file.nlink === 1;
        }
        return (real === root || isInside(root, real)) && (await NodeFSP.stat(real)).isDirectory();
      }
      // A dangling symlink is an existing entry even though realpath returned ENOENT.
      const exists = await NodeFSP.lstat(candidate).then(() => true, (error: NodeJS.ErrnoException) => {
        if (error.code === "ENOENT") return false;
        throw error;
      });
      const parent = NodePath.dirname(candidate);
      if (exists || parent === candidate) return false;
      candidate = parent;
    }
  } catch {
    return false;
  }
}

// Skynet keys "accept for session" on this text, so a cut summary ends with the
// full input's hash: calls that differ only past the cut get separate grants.
function toolInputSummary(input: unknown): string {
  let text: string;
  try {
    text = JSON.stringify(input, null, 2) ?? String(input);
  } catch {
    text = String(input);
  }
  if (text.length <= 4_000) return text;
  const hash = NodeCrypto.createHash("sha256").update(text, "utf16le").digest("hex");
  return text.slice(0, 4_000) + "\n... " + (text.length - 4_000) + " more characters not shown (sha256 " + hash + ")";
}

function parseSseOrJson(body: string, contentType: string): JsonRpcResponse {
  if (contentType.includes("text/event-stream")) {
    for (const line of body.split("\n")) {
      const trimmed = line.startsWith("data:") ? line.slice(5).trim() : "";
      if (trimmed.length === 0) continue;
      const parsed = JSON.parse(trimmed) as JsonRpcResponse;
      if (parsed.id !== undefined || parsed.result !== undefined || parsed.error !== undefined) return parsed;
    }
    throw new Error("MCP SSE response had no JSON-RPC payload.");
  }
  return JSON.parse(body) as JsonRpcResponse;
}

function jsonSchemaToTypebox(schema: Record<string, unknown> | undefined) {
  const unsafe = (Type as { Unsafe?: (value: unknown) => unknown }).Unsafe;
  if (typeof unsafe === "function" && schema !== undefined) {
    // Zero-argument MCP tools may omit "properties", which some OpenAI-compatible servers reject.
    return unsafe({
      ...schema,
      type: schema.type ?? "object",
      ...(schema.properties === undefined ? { properties: {} } : {}),
    });
  }
  return Type.Object({}, { additionalProperties: true });
}

type ModelContent = { type: "text"; text: string } | { type: "image"; data: string; mimeType: string };

function mcpModelContent(result: unknown): ModelContent[] {
  if (result === null || result === undefined) return [];
  if (typeof result !== "object") return [{ type: "text", text: String(result) }];
  const record = result as {
    readonly content?: ReadonlyArray<{ type?: string; text?: string; data?: string; mimeType?: string }>;
    readonly structuredContent?: unknown;
  };
  const content: ModelContent[] = [];
  if (Array.isArray(record.content)) {
    for (const part of record.content) {
      if (part?.type === "text" && typeof part.text === "string") {
        content.push({ type: "text", text: part.text });
      } else if (part?.type === "image" && typeof part.data === "string" && typeof part.mimeType === "string") {
        content.push({ type: "image", data: part.data, mimeType: part.mimeType });
      }
    }
  }
  // Structured output is model text only when the server supplied no model-facing blocks.
  if (content.length === 0) content.push({ type: "text", text: JSON.stringify(record.structuredContent ?? result) });
  return content;
}

function isMcpToolError(result: unknown): boolean {
  return typeof result === "object" && result !== null && "isError" in result && result.isError === true;
}

function createMcpClient(endpoint: string, token: string) {
  let nextId = 1;
  let sessionId: string | undefined;

  const headers = (): Record<string, string> => {
    const next: Record<string, string> = {
      accept: "application/json, text/event-stream",
      authorization: token.startsWith("Bearer ") ? token : `Bearer ${token}`,
      "content-type": "application/json",
      "mcp-protocol-version": PROTOCOL,
    };
    if (sessionId !== undefined) next["mcp-session-id"] = sessionId;
    return next;
  };

  const request = async (method: string, params?: unknown, signal?: AbortSignal) => {
    const id = nextId++;
    const response = await fetch(endpoint, {
      method: "POST",
      headers: headers(),
      body: JSON.stringify({ jsonrpc: "2.0", id, method, params }),
      signal,
    });
    const nextSession = response.headers.get("mcp-session-id");
    if (nextSession) sessionId = nextSession;
    const body = await response.text();
    if (!response.ok) throw new Error(`MCP ${method} failed (${response.status}): ${body.slice(0, 400)}`);
    if (body.length === 0) return undefined;
    const parsed = parseSseOrJson(body, response.headers.get("content-type") ?? "");
    if (parsed.error) throw new Error(parsed.error.message ?? `MCP ${method} returned an error`);
    return parsed.result;
  };

  const notify = async (method: string, params?: unknown, signal?: AbortSignal) => {
    await fetch(endpoint, {
      method: "POST",
      headers: headers(),
      body: JSON.stringify({ jsonrpc: "2.0", method, params }),
      signal,
    });
  };

  return {
    async connect(signal?: AbortSignal) {
      await request(
        "initialize",
        { protocolVersion: PROTOCOL, capabilities: {}, clientInfo: { name: "skynet-pi-mcp", version: "1.0.0" } },
        signal,
      );
      await notify("notifications/initialized", {}, signal).catch(() => undefined);
    },
    async listTools(signal?: AbortSignal) {
      const tools: McpTool[] = [];
      let cursor: string | undefined;
      do {
        const result = (await request("tools/list", cursor === undefined ? {} : { cursor }, signal)) as
          | { tools?: McpTool[]; nextCursor?: string }
          | undefined;
        tools.push(...(result?.tools ?? []));
        cursor = result?.nextCursor;
      } while (cursor);
      return tools;
    },
    async callTool(name: string, args: Record<string, unknown>, signal?: AbortSignal) {
      return request("tools/call", { name, arguments: args }, signal);
    },
  };
}

export default async function skynetMcpExtension(pi: ExtensionAPI) {
  const isBuiltinTool = (name: string) =>
    (pi.getAllTools?.() ?? []).some((tool) => tool.name === name && tool.sourceInfo?.source === "builtin" &&
      (tool.sourceInfo.path === "builtin:" + name || tool.sourceInfo.path === "<builtin:" + name + ">"));

  const bridgeTools = new Set<string>();
  const isOwnTool = (name: string) => {
    const extensionPath = env(EXTENSION_PATH_ENV);
    if (extensionPath === undefined || typeof pi.getAllTools !== "function") return false;
    // A user extension may own the same name; only this bridge's own tool skips the confirm.
    return pi.getAllTools().some((tool) => tool.name === name &&
      typeof tool.sourceInfo?.path === "string" &&
      NodePath.resolve(tool.sourceInfo.path) === NodePath.resolve(extensionPath));
  };
  const isBridgeTool = (name: string) => bridgeTools.has(name) && isOwnTool(name);

  pi.on("tool_call", async (event, ctx) => {
    const mode = runtimeMode();
    if (mode === "full-access") return;
    const { toolName, input } = event;
    if (READ_ONLY_TOOLS.has(toolName) && isBuiltinTool(toolName)) return;
    // Skynet's MCP server gates its own tools with the same mode, so the user is not asked twice.
    if (isBridgeTool(toolName)) return;
    // The subagent's own Pi asks for each of its tool calls with this same mode.
    if (toolName === SUBAGENT_TOOL && isOwnTool(toolName)) return;
    // Each tool call of a script comes through this handler itself. With Skynet's switch off, a script that the
    // user turned on in Pi asks as any other tool does, because its model calls do not come through here.
    if (env(CODE_MODE_ENV) !== undefined && toolName === CODE_MODE_TOOL && isBuiltinTool(toolName)) return;
    if (
      mode === "auto-accept-edits" && FILE_CHANGE_TOOLS.has(toolName) &&
      isBuiltinTool(toolName) && await isWorkspaceEdit(toolName, input, ctx.cwd)
    ) return;
    const approved = await ctx.ui.confirm(`Allow ${toolName}?`, toolInputSummary(input), { signal: ctx.signal });
    if (!approved) return { block: true, reason: `${toolName} was declined in Skynet.` };
  });

  // Pi has no service tier setting, so Skynet sets one through this command before each turn.
  // Only a tier the active model offers is sent; Standard sends none.
  let serviceTier: string | undefined;
  pi.registerCommand(SERVICE_TIER_COMMAND, {
    description: "Set the service tier Skynet sends with provider requests",
    handler: async (args) => {
      serviceTier = args.trim() || undefined;
    },
  });

  // Skynet sends the subagent tool's schema before each turn: the models and efforts of this chat's
  // catalogue. Skynet runs the subagent itself, as a separate Pi, and answers the tool's input dialog.
  pi.registerCommand(SUBAGENT_COMMAND, {
    description: "Offer Skynet's subagent tool with this chat's models",
    handler: async (args) => {
      const offer = JSON.parse(args) as { description: string; parameters: Record<string, unknown> };
      pi.registerTool({
        name: SUBAGENT_TOOL,
        label: "Subagent",
        description: offer.description,
        parameters: jsonSchemaToTypebox(offer.parameters),
        async execute(toolCallId, _params, signal, _onUpdate, ctx) {
          const answer = await ctx.ui.input(SUBAGENT_DIALOG + toolCallId, "", { signal });
          if (answer === undefined) {
            return { content: [{ type: "text", text: "The subagent stopped." }], details: {}, isError: true };
          }
          const result = JSON.parse(answer) as { report: string; isError: boolean };
          return {
            content: [{ type: "text", text: result.report }],
            details: {},
            ...(result.isError ? { isError: true } : {}),
          };
        },
      });
    },
  });

  pi.on("before_provider_request", (event, ctx) => {
    const payload = event.payload;
    if (typeof payload !== "object" || payload === null || Array.isArray(payload)) return;
    const replacement = { ...payload } as Record<string, unknown>;
    const tiers = (ctx.model as { serviceTiers?: unknown } | undefined)?.serviceTiers;
    const advertised =
      serviceTier !== undefined &&
      Array.isArray(tiers) &&
      tiers.some((tier) => tier?.id === serviceTier);
    // Anthropic's fast mode is the `speed` field; its `service_tier` means Priority Tier.
    if (serviceTier === "fast" && ctx.model?.api === "anthropic-messages") {
      if (advertised || (tiers == null && ANTHROPIC_FAST_MODE_MODELS.has(ctx.model.id))) {
        replacement.speed = "fast";
        return replacement;
      }
    } else if (advertised) {
      replacement.service_tier = serviceTier;
      return replacement;
    }
  });

  // Pi 0.99.0 and later have a built-in `codemode` tool that is off by default; without it nothing changes
  // here. Pi restores a session's active tools, so the entry marks a tool that Skynet turned on, and a later
  // turn with Skynet's switch off takes back only that.
  pi.on("session_start", (_event, ctx) => {
    if (typeof pi.setActiveTools !== "function" || !isBuiltinTool(CODE_MODE_TOOL)) return;
    const wanted = env(CODE_MODE_ENV) !== undefined;
    const active = pi.getActiveTools();
    if (wanted) {
      if (active.includes(CODE_MODE_TOOL)) return;
      pi.setActiveTools([...active, CODE_MODE_TOOL]);
      pi.appendEntry(CODE_MODE_ENTRY, { on: true });
      return;
    }
    const mark = ctx.sessionManager.getBranch().findLast(
      (entry) => entry.type === "custom" && entry.customType === CODE_MODE_ENTRY,
    ) as { readonly data?: { readonly on?: boolean } } | undefined;
    if (mark?.data?.on !== true) return;
    pi.appendEntry(CODE_MODE_ENTRY, { on: false });
    const defaults: unknown = (pi as { getSettings?: () => { defaultTools?: unknown } }).getSettings?.().defaultTools;
    // The user turned it on in Pi's own settings since then.
    if (Array.isArray(defaults) && defaults.some((name) => name === CODE_MODE_TOOL || name === "+" + CODE_MODE_TOOL)) return;
    pi.setActiveTools(active.filter((name) => name !== CODE_MODE_TOOL));
  });

  // Every extension has registered its tools by the time a turn starts.
  pi.on("agent_start", (_event, ctx) => {
    if (typeof pi.getAllTools !== "function") return;
    ctx.ui.setStatus(TOOLS_STATUS, JSON.stringify(pi.getAllTools().map((tool) => tool.name)));
  });

  // Pi reports only a total. The prompt parts of the real request let Skynet count the split on this
  // computer. An older Pi without these fields sends nothing, and the chat then shows the total.
  let contextFiles: ReadonlyArray<{ path: string; content: string }> | undefined;
  let sentContext = "";
  pi.on("before_agent_start", (event) => {
    contextFiles = event.systemPromptOptions?.contextFiles;
  });
  pi.on("before_provider_request", (event, ctx) => {
    const declared = (event.payload as { tools?: unknown } | null | undefined)?.tools;
    if (contextFiles === undefined || !Array.isArray(declared) || typeof ctx.getSystemPrompt !== "function") return;
    const tools = declared.flatMap((tool) => tool?.functionDeclarations ?? [tool]).map((tool) => ({
      name: String(tool?.name ?? tool?.function?.name ?? tool?.type ?? "tool"),
      text: JSON.stringify(tool),
    }));
    const files = contextFiles.map(({ path, content }) => ({ path, content }));
    const context = JSON.stringify({ prompt: ctx.getSystemPrompt(), files, tools });
    if (context === sentContext) return;
    sentContext = context;
    ctx.ui.setStatus(CONTEXT_STATUS, context);
  });

  const endpoint = env(URL_ENV);
  const token = env(TOKEN_ENV);
  if (endpoint === undefined || token === undefined) {
    pi.on("session_start", async (_event, ctx) => {
      ctx.ui.notify(`${SERVER_NAME} MCP unavailable: ${URL_ENV} or ${TOKEN_ENV} is missing.`, "warning");
    });
    return;
  }

  let client = createMcpClient(endpoint, token);
  let catalog: ReadonlyArray<McpTool> = [];
  let started: Promise<void> | undefined;

  const registerTools = () => {
    bridgeTools.clear();
    for (const tool of catalog) {
      const name = tool.name;
      const toolName = `mcp__${SERVER_NAME}__${name}`;
      bridgeTools.add(toolName);
      pi.registerTool({
        name: toolName,
        label: name,
        description: tool.description ?? name,
        parameters: jsonSchemaToTypebox(tool.inputSchema),
        async execute(_toolCallId, params, signal) {
          const result = await client.callTool(name, (params ?? {}) as Record<string, unknown>, signal);
          const content = mcpModelContent(result);
          if (isMcpToolError(result) && !content.some((part) => part.type === "text" && part.text.length > 0)) {
            content.push({ type: "text", text: `MCP tool ${SERVER_NAME}/${name} returned an error` });
          }
          return {
            content,
            details: { server: SERVER_NAME, tool: name },
            ...(isMcpToolError(result) ? { isError: true } : {}),
          };
        },
      });
    }
  };

  const ensureStarted = () => {
    if (started !== undefined) return started;
    const attempt = (async () => {
      const signal = AbortSignal.timeout(10_000);
      await client.connect(signal);
      catalog = await client.listTools(signal);
      registerTools();
    })();
    started = attempt;
    void attempt.catch(() => {
      if (started === attempt) started = undefined;
    });
    return attempt;
  };

  // The address and token are new for each turn, and a Pi that stays up read its environment only once.
  pi.registerCommand(MCP_COMMAND, {
    description: "Set the address of Skynet's MCP server for this turn",
    handler: async (args) => {
      const next = JSON.parse(args) as { url: string; token: string };
      client = createMcpClient(next.url, next.token);
      started = undefined;
      await ensureStarted();
    },
  });

  // Pi keeps the first registration of a tool name, so register at load; retry at session_start.
  await ensureStarted().catch(() => undefined);

  pi.on("session_start", async (_event, ctx) => {
    try {
      await ensureStarted();
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      ctx.ui.notify(`${SERVER_NAME} MCP unavailable: ${message}`, "warning");
    }
  });
}
"""


class PiRpcError(RuntimeError):
    """Pi answered a command with an error, or went away."""


class PiResumeError(PiRpcError):
    """Pi could not open, fork or roll back the session file."""


def _env() -> dict[str, str]:
    """Return the allow-listed environment for ``pi``.

    Returns:
        The environment, with the usual CLI install folders on PATH.
    """
    return {**cli_env(), **windows_env(), **cli_settings.user_env(PROVIDER_ID), "PATH": search_path()}


def _node_version(node: str) -> tuple[int, ...] | None:
    """Return a ``node`` binary's version.

    Args:
        node: The binary's path.

    Returns:
        The version numbers, or ``None`` when the binary does not answer.
    """
    try:
        result = subprocess.run(
            [node, "--version"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", result.stdout.strip())
    return tuple(int(part) for part in match.groups()) if match else None


_found_node: dict[str, str] = {}


def _is_shim(node: str) -> bool:
    """Tell whether ``node`` is a version manager's shim, which picks its Node from the working folder.

    Args:
        node: A ``node`` path.

    Returns:
        ``True`` for Volta's ``volta-shim`` and for a ``node`` in a ``shims`` folder (asdf, nodenv, mise).
    """
    return Path(node).parent.name == "shims" or Path(node).resolve().name == "volta-shim"


def _pi_node() -> str | None:
    """Find the newest ``node`` on this host that Pi supports.

    Only a found binary is cached, so a ``node`` that the user installs after a failed start counts
    on the next start. A cached binary that is gone (the user uninstalled that version) is found again.

    Returns:
        The binary's path, or ``None`` when no supported ``node`` is installed.
    """
    if (found := _found_node.get("node")) and os.access(found, os.X_OK):
        return found
    _found_node.pop("node", None)
    candidates = [
        str(Path(folder) / ("node.exe" if IS_WINDOWS else "node"))
        for folder in search_path().split(os.pathsep)
        # On Windows, a relative folder can be a repository with a program of the same name.
        if folder and (not IS_WINDOWS or Path(folder).is_absolute())
    ]
    for pattern in _NODE_FOLDERS:
        home = Path.home()
        candidates += [str(folder / "node") for folder in home.glob(pattern.removeprefix("~/"))]
    best: tuple[tuple[int, ...], str] | None = None
    for node in dict.fromkeys(candidates):
        if not os.access(node, os.X_OK) or _is_shim(node):
            continue
        version = _node_version(node)
        if version and version[:2] >= _PI_MIN_NODE and (best is None or version > best[0]):
            best = (version, node)
    if best is None:
        return None
    _found_node["node"] = best[1]
    return best[1]


def _runs_node(first_line: bytes) -> bool:
    """Tell whether a script's first line is a shebang that runs ``node``.

    Args:
        first_line: The script's first line.

    Returns:
        ``True`` for ``#!/path/node`` and ``#!/usr/bin/env [-S] node``, else ``False``. A shebang that
        gives ``node`` flags counts as ``False``, so ``pi`` keeps its own launch and the flags.
    """
    if not first_line.startswith(b"#!"):
        return False
    words = first_line[2:].split()
    if words and Path(words[0].decode(errors="replace")).name == "env":
        words = list(itertools.dropwhile(lambda word: word.startswith(b"-"), words[1:]))
    return len(words) == 1 and Path(words[0].decode(errors="replace")).name == "node"


def _pi_command(binary: str) -> list[str]:
    """Return the command that starts ``pi`` with a supported ``node``.

    Args:
        binary: The ``pi`` binary.

    Returns:
        ``[node, binary]`` when ``pi`` is a Node script and a supported ``node`` exists, else ``[binary]``.

    Raises:
        OSError: When ``pi`` is a Windows script whose program is unknown.
    """
    if IS_WINDOWS:
        node, *script = cli_argv(binary)
        return [_pi_node() or node, *script] if script else [node]
    try:
        with Path(binary).open("rb") as file:
            first_line = file.readline(200)
    except OSError:
        return [binary]
    node = _pi_node() if _runs_node(first_line) else None
    return [node, binary] if node else [binary]


def launch_args(config: SessionConfig, folder: Path, session_file: str | None, *, child: bool = False) -> list[str]:
    """Build the ``pi`` arguments (T3 ``piLaunch``).

    Args:
        config: The session config.
        folder: The session's temporary folder with the extension and prompt files.
        session_file: The Pi session file to resume, if any.
        child: Whether this Pi runs a subagent: it keeps no session and has no subagent tool.

    Returns:
        The arguments after the binary.
    """
    args = [*cli_settings.launch_flags(PROVIDER_ID), "--mode", "rpc"]
    if child:
        args += ["--no-session", "--exclude-tools", _CHILD_EXCLUDED_TOOLS]
    elif config.launcher:
        args += ["--no-session"]
    elif session_file:
        args += ["--session", session_file]
    if config.system_prompt:
        args += ["--append-system-prompt", str(folder / _SYSTEM_PROMPT_FILE)]
    return [*args, "--extension", str(folder / _EXTENSION_FILE)]


def launch_env(config: SessionConfig, folder: Path) -> dict[str, str]:
    """Build the ``pi`` environment (T3 ``piLaunch``).

    Args:
        config: The session config.
        folder: The session's temporary folder.

    Returns:
        The environment.
    """
    return {
        **_env(),
        EXTENSION_PATH_ENV: str(folder / _EXTENSION_FILE),
        MODE_ENV: _RUNTIME_MODES[config.mode],
        URL_ENV: config.mcp.url,
        TOKEN_ENV: config.mcp.token,
        NAME_ENV: config.mcp.name,
        **({CODE_MODE_ENV: "1"} if config.code_mode else {}),
        **config.env,
    }


def _approval_kind(title: str) -> ApprovalKind:
    """Classify a bridge confirm dialog by its tool name.

    Args:
        title: The dialog title, ``Allow <tool>?``.

    Returns:
        The approval kind.
    """
    match = _CONFIRM_TITLE.match(title)
    tool = match.group(1) if match else ""
    if tool in ("edit", "write"):
        return "file_change"
    if tool.startswith("mcp__"):
        return "mcp_tool"
    return "command" if match else "other"


def _tool_output(result: Any) -> str:
    """Read the text of a finished tool's result.

    Args:
        result: ``tool_execution_end.result``.

    Returns:
        The text parts, joined.
    """
    if not isinstance(result, dict):
        return "" if result is None else str(result)
    parts = result.get("content") or []
    return "\n".join(str(part.get("text")) for part in parts if isinstance(part, dict) and part.get("type") == "text")


def tool_kind(name: str) -> ToolKind:
    """Classify a Pi tool for the chat screen (T3 ``emitToolItem``).

    Args:
        name: The Pi tool name.

    Returns:
        The tool kind.
    """
    if name in _SHELL_TOOLS:
        return "command"
    if name in ("edit", "write"):
        return "file_change"
    if name in _FILE_READ_TOOLS:
        return "file_read"
    if name == SUBAGENT_TOOL:
        return "subagent"
    return "mcp_tool" if name.startswith("mcp__") else "other"


def pi_efforts(row: dict[str, Any]) -> tuple[str, ...]:
    """Return the thinking levels above ``off`` that a Pi model takes (pi-ai ``getSupportedThinkingLevels``).

    Args:
        row: One model of ``get_available_models``.

    Returns:
        The levels, lowest first; empty for a model without reasoning.
    """
    if row.get("reasoning") is not True:
        return ()
    raw = row.get("thinkingLevelMap")
    mapped: dict[str, Any] = raw if isinstance(raw, dict) else {}
    # A null maps a level off; xhigh and max need an explicit mapping.
    return tuple(
        level
        for level in _PI_EFFORTS
        if not (level in mapped and mapped[level] is None) and (level not in ("xhigh", "max") or level in mapped)
    )


def pi_fast(row: dict[str, Any]) -> bool:
    """Return whether a Pi model takes fast mode, by the rule of the extension's request hook.

    Args:
        row: One model of ``get_available_models``.

    Returns:
        Whether the model lists a ``fast`` tier, or is an Anthropic model that is known to take it.
    """
    tiers = row.get("serviceTiers")
    if tiers is None:
        return row.get("api") == "anthropic-messages" and row.get("id") in _ANTHROPIC_FAST_MODELS
    return isinstance(tiers, list) and any(isinstance(tier, dict) and tier.get("id") == "fast" for tier in tiers)


def catalog_models(rows: Iterable[Any]) -> list[CatalogModel]:
    """Turn Pi's models into catalogue rows, so subagents use the same checks as a remote chat.

    Args:
        rows: The models of ``get_available_models``.

    Returns:
        One row per ``<provider>/<id>`` model; the first row of a duplicate wins, as in the model list.
    """
    models: list[CatalogModel] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("provider"), str) or not isinstance(row.get("id"), str):
            continue
        slug = f"{row['provider']}/{row['id']}"
        if slug in seen:
            continue
        seen.add(slug)
        efforts = pi_efforts(row)
        models.append(
            CatalogModel(
                value=slug,
                label=str(row.get("name") or slug),
                provider=row["provider"],
                supports_thinking=bool(efforts),
                reasoning_efforts=list(efforts),
            )
        )
    return models


def subagent_offer(catalog: SubagentCatalog) -> dict[str, Any]:
    """Build the ``skynet_subagent`` tool that the extension registers.

    Args:
        catalog: The chat's subagent catalogue.

    Returns:
        The tool's description and JSON schema.
    """
    return {
        "description": _SUBAGENT_DESCRIPTION,
        "parameters": {"type": "object", "properties": tool_parameters(catalog), "required": ["task"]},
    }


def _text_or_none(value: Any) -> str | None:
    """Return a tool argument when it is a non-empty string.

    Args:
        value: The argument.

    Returns:
        The string, or ``None``.
    """
    return value if isinstance(value, str) and value else None


def _int(record: Any, key: str) -> int | None:
    """Read a non-negative whole number from a record (T3 ``nonNegativeInteger``).

    Args:
        record: The record.
        key: The field.

    Returns:
        The number, or ``None`` when the field is not a number.
    """
    value = record.get(key) if isinstance(record, dict) else None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return max(0, int(value))


def usage_event(usage: Any, context_window: int | None) -> UsageUpdated | None:
    """Read one message's cumulative usage (T3 ``reportLiveUsage`` and ``piMessageTokenUsage``).

    Pi counts uncached input, cache reads and cache writes separately; input is all three.

    Args:
        usage: The message's ``usage``.
        context_window: The model's context window.

    Returns:
        The usage event, or ``None`` without a total or a context window.
    """
    used = _int(usage, "totalTokens")
    if not used or not context_window:
        return None
    uncached = _int(usage, "input")
    cached = _int(usage, "cacheRead")
    writes = _int(usage, "cacheWrite") or 0
    return UsageUpdated(
        used,
        context_window,
        None if uncached is None else uncached + (cached or 0) + writes,
        cached,
        _int(usage, "output"),
        cache_write_tokens=writes,
    )


def context_parts(context: dict[str, Any], cwd: Path, count: Counter) -> Parts:
    """Count the parts of the prompt that the bridge extension read from Pi's request.

    Args:
        context: The system ``prompt``, the context ``files`` in it and the declared ``tools``.
        cwd: The chat's folder.
        count: The token counter.

    Returns:
        The items by row id.
    """
    prompt = context["prompt"]
    parts: Parts = {"builtin_tools": [], "connector_tools": [], "skills": [], "memory_files": []}
    for file in context["files"]:
        # An extension can replace the prompt, and then the file is not in it.
        if file["content"] and file["content"] in prompt:
            prompt = prompt.replace(file["content"], "", 1)
            parts["memory_files"].append(ContextItem(shown_path(file["path"], cwd), count([file["content"]])))
    if listed := _SKILL_LIST.search(prompt):
        parts["skills"] = [ContextItem(html.unescape(m[1]), count([m[0]])) for m in _SKILL.finditer(listed[0])]
        prompt = prompt.replace(listed[0], _SKILL.sub("", listed[0]), 1)
    for tool in context["tools"]:
        server, name = mcp_name(tool["name"])
        row = parts["connector_tools" if server else "builtin_tools"]
        row.append(ContextItem(name or tool["name"], count([tool["text"]]), server))
    parts["system_prompt"] = [ContextItem("", count([prompt]))]
    return parts


def question(dialog_id: str, method: str, title: str, event: dict[str, Any]) -> tuple[InputQuestion, dict[str, str]]:
    """Build the question of a select, input or editor dialog (T3 ``piQuestion``).

    Args:
        dialog_id: The dialog id, also the question id.
        method: ``select``, ``input`` or ``editor``.
        title: The dialog title.
        event: The ``extension_ui_request``.

    Returns:
        The question, and the value each option label answers with.
    """
    values: dict[str, str] = {}
    options: list[InputOption] = []
    if method == "select":
        for option in event.get("options") or []:
            if isinstance(option, str):
                label = option or "Empty value"
                values[label] = option
                options.append(InputOption(label, label))
    elif method == "input":
        values["Submit empty value"] = ""
        options.append(InputOption("Submit empty value", "Send an empty string to the extension."))
    # Pi's select and editor dialogs carry only a title, so show it once, as the question.
    detail = next(
        (text for text in (event.get("message"), event.get("placeholder")) if isinstance(text, str) and text.strip()),
        None,
    )
    question_title = title.strip()
    header = "" if detail is None else question_title
    return InputQuestion(dialog_id, detail or question_title, header, tuple(options)), values


def dialog_deadline(event: dict[str, Any], now: float) -> float | None:
    """Return when a dialog expires (T3 ``expiresAt``); Pi treats 0 as no timeout and a negative one as now.

    Args:
        event: The ``extension_ui_request``.
        now: The current loop time, in seconds.

    Returns:
        The loop time of the expiry, or ``None`` without a timeout.
    """
    timeout = event.get("timeout")
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout == 0:
        return None
    return now + max(0, timeout) / 1000


@dataclass(frozen=True)
class CustomAnswerRoute:
    """How a typed answer reaches an rpiv question (T3 ``PiCustomAnswerRoute``)."""

    option_lines: tuple[str, ...]
    sentinel: str
    follow_up_prefix: str


def _rpiv_field(value: Any, key: str) -> str | None:
    """Read a question field as the extension does: CRLF becomes LF, and a lone CR goes.

    Args:
        value: The question or option record.
        key: The field name.

    Returns:
        The field, or ``None`` when it is not text.
    """
    field = value.get(key) if isinstance(value, dict) else None
    return field.replace("\r\n", "\n").replace("\r", "") if isinstance(field, str) else None


def _rpiv_option_line(option: Any, index: int) -> str:
    """Build the select line the extension shows for one option.

    Args:
        option: The option record.
        index: The option's position.

    Returns:
        ``N. label — description``.
    """
    return f"{index + 1}. {_rpiv_field(option, 'label')} \u2014 {_rpiv_field(option, 'description')}"


def _rpiv_previews(options: list[Any]) -> str:
    """Build the option previews the extension folds into the select title.

    Args:
        options: The option records.

    Returns:
        The preview blocks, or an empty string.
    """
    blocks = [
        f"--- {index + 1}. {_rpiv_field(option, 'label')} preview ---\n{preview[:600]}"
        for index, option in enumerate(options)
        if (preview := _rpiv_field(option, "preview"))
    ]
    return "\n\n" + "\n\n".join(blocks) if blocks else ""


def _rpiv_decoded(value: Any, shape: Callable[[Any], bool]) -> Any:
    """Decode a JSON-encoded argument when it has the expected shape (the extension's ``prepareQuestionArguments``).

    Args:
        value: The argument.
        shape: Whether a decoded value has the expected shape.

    Returns:
        The decoded value, or ``value`` as it is.
    """
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except ValueError:
        return value
    return parsed if shape(parsed) else value


def _is_list(value: Any) -> bool:
    """Return whether ``value`` is a list.

    Args:
        value: Any value.

    Returns:
        Whether it is a list.
    """
    return isinstance(value, list)


def _is_dict(value: Any) -> bool:
    """Return whether ``value`` is a dict.

    Args:
        value: Any value.

    Returns:
        Whether it is a dict.
    """
    return isinstance(value, dict)


def rpiv_question(
    dialog_id: str, title: str, event: dict[str, Any], tool_args: dict[str, Any]
) -> tuple[InputQuestion, dict[str, str], CustomAnswerRoute] | None:
    """Rebuild an rpiv-ask-user-question select from its tool call (T3 ``piAskUserSingleSelectQuestion``).

    The extension asks a single-select question as ``N. label — description`` lines and a last
    "Type something." line. Each option answers with its original line.

    Args:
        dialog_id: The dialog id, also the question id.
        title: The dialog title.
        event: The ``extension_ui_request``.
        tool_args: The arguments of the turn's tool calls.

    Returns:
        The question, the value each option label answers with, and the route of a typed answer;
        ``None`` when no tool call matches the dialog.
    """
    lines = event.get("options")
    if not isinstance(lines, list) or len(lines) < 2 or not isinstance(lines[-1], str):
        return None
    for args in tool_args.values():
        questions = _rpiv_decoded(args.get("questions") if isinstance(args, dict) else None, _is_list)
        if not isinstance(questions, list):
            continue
        for entry in questions:
            asked = _rpiv_decoded(entry, _is_dict)
            text = _rpiv_field(asked, "question")
            header = _rpiv_field(asked, "header")
            if not isinstance(asked, dict) or asked.get("multiSelect") is True or not text or not text.strip():
                continue
            prefix = f"[{header}] " if header else ""
            if not title.startswith(f"{prefix}{text}"):
                continue
            encoded = _rpiv_decoded(asked.get("options"), _is_list)
            if not isinstance(encoded, list) or len(encoded) != len(lines) - 1:
                continue
            options = [_rpiv_decoded(option, _is_dict) for option in encoded]
            body = f"{text}{_rpiv_previews(options)}"
            if title != f"{prefix}{body}":
                continue
            if any(lines[index] != _rpiv_option_line(option, index) for index, option in enumerate(options)):
                continue
            values: dict[str, str] = {}
            choices: list[InputOption] = []
            for index, option in enumerate(options):
                label = (_rpiv_field(option, "label") or "").strip() or f"Option {index + 1}"
                values[label] = _rpiv_option_line(option, index)
                choices.append(InputOption(label, (_rpiv_field(option, "description") or "").strip() or label))
            option_lines = tuple(lines[:-1])
            follow_up = prefix + text + "\n\n" + "\n".join(option_lines) + "\n\n"
            route = CustomAnswerRoute(option_lines, lines[-1], follow_up)
            question = InputQuestion(dialog_id, body.strip(), (header or "").strip(), tuple(choices))
            return question, values, route
    return None


def prompt_message(prompt: str, attachments: tuple[Attachment, ...]) -> tuple[str, list[dict[str, str]]]:
    """Build the prompt text and images (T3 ``resolvePromptPayload``).

    The text names every attachment's path; images also go as base64 content.

    Args:
        prompt: The user's message.
        attachments: The turn's attachments.

    Returns:
        The message text and the ``images`` list.
    """
    images: list[dict[str, str]] = []
    for attachment in attachments:
        kind = "image" if attachment.mime_type.startswith("image/") else "file"
        context = f'[Attached {kind} "{attachment.name}" is saved at: {attachment.path}]'
        prompt = f"{prompt}\n\n{context}" if prompt else context
        if kind == "image":
            data = base64.b64encode(attachment.path.read_bytes()).decode()
            images.append({"type": "image", "data": data, "mimeType": attachment.mime_type})
    return prompt, images


def _subagent_output(result: dict[str, Any]) -> str:
    """Read a subagent's answer, or its failure (T3 ``piSubagentOutput``).

    Args:
        result: One entry of the ``subagent`` tool's ``details.results``.

    Returns:
        The last assistant text, or the error text of a failed run.
    """
    if (_int(result, "exitCode") or 0) != 0 or result.get("stopReason") in ("error", "aborted"):
        failure = result.get("errorMessage") or result.get("stderr")
        if isinstance(failure, str) and failure:
            return failure
    for message in reversed(result.get("messages") or []):
        if isinstance(message, dict) and message.get("role") == "assistant":
            text = _tool_output(message)
            if text:
                return text
    return ""


def _usage_limit(error: str, model: str | None) -> UsageLimitReached | None:
    """Read a used-up plan from the error that ended a Pi turn.

    One Pi account holds a sign-in per model provider, so the limit stops the models of one provider only.

    Args:
        error: Pi's error text.
        model: The turn's model. ``default`` and ``None`` name no provider, so their limit stops the account.

    Returns:
        The limit, with its reset when Pi gives one, or ``None`` for another error.
    """
    window = model.partition("/")[0] if model and "/" in model else None
    if (chatgpt := _CHATGPT_LIMIT.search(error)) is not None:
        return UsageLimitReached(time.time() + 60 * int(chatgpt[1]), window)
    return UsageLimitReached(window=window) if _USAGE_LIMIT.search(error) else None


def _user_entries(listing: Any) -> list[str]:
    """List the user message entries on the current branch, newest first (T3 ``walkPiBranch``).

    Args:
        listing: The ``get_entries`` data, ``{leafId, entries}``.

    Returns:
        The entry ids.
    """
    entries = listing.get("entries") if isinstance(listing, dict) else None
    by_id = {
        entry["id"]: entry for entry in entries or [] if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }
    users: list[str] = []
    seen: set[str] = set()
    current = listing.get("leafId") if isinstance(listing, dict) else None
    while isinstance(current, str) and current in by_id and current not in seen:
        seen.add(current)
        entry = by_id[current]
        message = entry.get("message")
        if entry.get("type") == "message" and isinstance(message, dict) and message.get("role") == "user":
            users.append(current)
        current = entry.get("parentId")
    return users


def extension_error_notice(event: dict[str, Any]) -> Notice:
    """Describe a Pi ``extension_error`` as an error notice (T3 ``emitExtensionError``).

    Args:
        event: The ``extension_error`` event: ``extensionPath``, ``event`` and ``error``.

    Returns:
        The notice, for example ``"lint failed during tool_call.\\n\\n<error>"``.
    """
    path = event.get("extensionPath")
    segments = [part for part in path.replace("\\", "/").split("/") if part] if isinstance(path, str) else []
    file_name = re.sub(r"\.[^.]+$", "", segments[-1]) if segments else ""
    # Pi loads a directory extension from its index file; the folder names it.
    name = segments[-2] if file_name == "index" and len(segments) > 1 else file_name
    during = event.get("event")
    headline = f"{name or 'Pi extension'} failed{f' during {during}' if isinstance(during, str) else ''}."
    error = event.get("error")
    detail = error.strip() if isinstance(error, str) else ""
    return Notice("error", f"{headline}\n\n{detail[:2000]}" if detail else headline)


def _file_changes(args: Any, result: Any) -> tuple[FileChange, ...]:
    """Read the file an ``edit`` or ``write`` changed, with Pi's patch (T3 ``emitToolItem``).

    Args:
        args: The tool's arguments.
        result: ``tool_execution_end.result``.

    Returns:
        The change, or nothing without a path.
    """
    raw = (args.get("path") or args.get("file_path")) if isinstance(args, dict) else None
    if not isinstance(raw, str) or not raw.removeprefix("@").strip():
        return ()
    path = raw.removeprefix("@")
    details = result.get("details") if isinstance(result, dict) else None
    patch = details.get("patch") if isinstance(details, dict) else None
    diff = patch if isinstance(patch, str) else ""
    # Pi strips one leading @ before it opens the file, but keeps it in both patch headers.
    header = f"--- {raw}\n+++ {raw}\n"
    if raw != path and diff.startswith(header):
        diff = f"--- {path}\n+++ {path}\n{diff[len(header) :]}"
    return (FileChange(path, "modify", diff),)


@dataclass
class _Pending:
    """One confirm dialog that waits for the user."""

    dialog_id: str
    allow_key: str


@dataclass
class _StreamItem:
    """One text or thinking block of an assistant message (T3 ``PiStreamItemState``)."""

    reasoning: bool
    text: str = ""
    # The text the chat shows for this block.
    sent: str = ""
    completed: bool = False


def _exit_code(result: Any) -> int | None:
    """Read a shell command's exit code from its tool result.

    Args:
        result: The tool result.

    Returns:
        The exit code, or ``None``.
    """
    if not isinstance(result, dict):
        return None
    code = _int(result.get("structuredContent"), "exit_code")
    return _int(result.get("details"), "exitCode") if code is None else code


def _async_runs(lines: Any) -> dict[str, SubagentOutcome]:
    """Read the ended runs from the pi-subagents widget (T3 ``parsePiSubagentAsyncSnapshot``).

    Args:
        lines: The widget's lines.

    Returns:
        The outcome of each run that ended with all its steps, by run id.
    """
    for line in lines if isinstance(lines, list) else []:
        if not isinstance(line, str) or not line.startswith(_ASYNC_PREFIX):
            continue
        try:
            snapshot = json.loads(line.removeprefix(_ASYNC_PREFIX))
        except ValueError:
            continue
        runs = snapshot.get("runs") if isinstance(snapshot, dict) else None
        return {
            str(run["id"]): outcome
            for run in (runs if isinstance(runs, list) else [])
            if isinstance(run, dict)
            and isinstance(run.get("id"), str)
            and (outcome := _ASYNC_OUTCOMES.get(str(run.get("state")))) is not None
            and not any(
                isinstance(step, dict) and step.get("state") in ("queued", "running")
                for step in run.get("children") or []
            )
        }
    return {}


def _kept_key(config: SessionConfig) -> tuple[Any, ...]:
    """Name what a turn must share with a kept Pi to run on it: all that Pi reads only at its start.

    Args:
        config: The session config.

    Returns:
        The key. It never holds the MCP token, which is new for each turn.
    """
    env = tuple(sorted(config.env.items()))
    flags = tuple(cli_settings.launch_flags(PROVIDER_ID))
    modes = (config.mode, config.interaction_mode, config.tools, config.code_mode)
    return (str(config.cwd), env, str(config.launcher or ""), flags, *modes, config.mcp.name, config.system_prompt)


@dataclass(kw_only=True, eq=False)
class _KeptPi(kept_clis.KeptCli):
    """A ``pi`` that stays up for the work its turn left running."""

    session: PiChatSession

    async def shut(self) -> None:
        """End Pi."""
        await self.session.shut()

    async def stop_task(self, task_id: str) -> SubagentOutcome | None:
        """Report that Pi cannot stop one background work; its RPC has no command for it.

        Args:
            task_id: The work's id.

        Returns:
            ``None``.
        """
        return None


class PiChatSession:
    """One chat session on ``pi --mode rpc``. See ``base.ChatProvider``."""

    provider_id = PROVIDER_ID

    def __init__(self, binary: str | None = None, *, parent_approvals: set[str] | None = None) -> None:
        """Prepare the session; the process starts on the first turn.

        Args:
            binary: The ``pi`` binary; ``None`` finds it on this host.
            parent_approvals: For a subagent's session, the parent chat's session approvals. The
                subagent shares them, so an approval for the session covers the parent and its subagents.
        """
        self._binary = binary
        self._child = parent_approvals is not None
        # Subagent tool call id -> its running session; a Stop or a close stops them all.
        self._children: dict[str, PiChatSession] = {}
        # Subagent calls the user stopped: their report says so, and the parent's turn goes on.
        self._stopped: set[str] = set()
        self._subagent_runs: set[asyncio.Task[None]] = set()
        # Nested request id -> the subagent session and its own request id.
        self._child_requests: dict[str, tuple[PiChatSession, str]] = {}
        self._config: SessionConfig | None = None
        self._catalog: SubagentCatalog | None = None
        self._subagent_calls: set[str] = set()
        self._proc: asyncio.subprocess.Process | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._folder: str | None = None
        self._session_file: str | None = None
        # Steers that wait for Pi's answer; an agent_settled meanwhile is held until they are answered.
        self._open_steers: set[str] = set()
        self._settle_held = False
        # Set when Pi settled while a steer was open; later steer answers and compaction ends then probe Pi.
        self._settled_once = False
        self._probes: set[asyncio.Task[None]] = set()
        # T3 settleProbeGeneration: Pi activity after a probe was sent makes its answer stale.
        self._probe_generation = 0
        self._compacting = False
        # The kept session that runs this turn in the place of this one.
        self._inner: PiChatSession | None = None
        # Work that outlives its turn: a tool call or a background subagent run -> the chat's call.
        self._work: dict[str, str] = {}
        # The background subagent runs that ended; an end can come before the call's result.
        self._runs: dict[str, SubagentOutcome] = {}
        # Pi's messages since it began a turn by itself; the next turn reads them. ``None`` when it did not.
        self._late: list[dict[str, Any]] | None = None
        # Whether a watcher reads this Pi now, and whether one ever did.
        self._parked = False
        self._kept = False
        self._finished = False
        # The calls that were already in the background when the turn began.
        self._carried: set[str] = set()
        self._account = ""
        self._sign_outs = 0
        self._fast = False
        self._reset()
        if parent_approvals is not None:
            self._allowed = parent_approvals

    def _reset(self) -> None:
        """Set the state that a new process starts with."""
        self._stderr = bytearray()
        self._write_lock = asyncio.Lock()
        self._next_id = 0
        self._waiters: dict[str, asyncio.Future[Any]] = {}
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        self._pending: dict[str, _Pending] = {}
        # T3's sessionApprovals: confirm dialogs the user accepted for the session.
        self._allowed: set[str] = set()
        # Question dialog id -> the value each option label answers with.
        self._questions: dict[str, dict[str, str]] = {}
        # Dialog id -> its expiry loop time and the task that cancels it then.
        self._deadlines: dict[str, tuple[float, asyncio.Task[None]]] = {}
        # rpiv question dialog id -> where a typed answer goes.
        self._routes: dict[str, CustomAnswerRoute] = {}
        # Follow-up title prefix -> typed answers for the extension's next input dialog.
        self._follow_ups: dict[str, list[str]] = {}
        # Every tool call's arguments in the turn (T3 ``turn.toolArgs``).
        self._turn_args: dict[str, Any] = {}
        # Content index -> the current assistant message's text and thinking blocks.
        self._items: dict[int, _StreamItem] = {}
        self._context_window: int | None = None
        # The prompt parts of Pi's last request, and their counted tokens once a usage needs them.
        self._context: dict[str, Any] | None = None
        self._parts: Parts | None = None
        self._last_used: int | None = None
        self._tool_args: dict[str, Any] = {}
        self._output_bytes: dict[str, int] = {}
        # Subagent tool call id -> the native ids of its tasks that still run.
        self._subagents: dict[str, set[str]] = {}
        self._subagents_done: set[str] = set()
        self._compaction_reason: str | None = None
        self._commands: list[dict[str, Any]] = []
        self._extension_errors: list[Notice] = []
        self._in_turn = False
        self._interrupting = False
        self._stop_reason: str | None = None
        self._error: str | None = None
        self._limit_retried = False

    async def _start(self, args: list[str], cwd: Path, env: dict[str, str], launcher: Path | None = None) -> None:
        """Start ``pi`` with its readers.

        Args:
            args: The arguments after the binary.
            cwd: The process's working folder.
            env: The process environment.
            launcher: The program to start in the place of ``pi`` and its Node.

        Raises:
            PiRpcError: When the binary is missing.
        """
        binary = str(launcher) if launcher else self._binary or find_cli("pi")
        if binary is None:
            raise PiRpcError("the pi CLI is not installed")
        self._proc = await asyncio.create_subprocess_exec(
            *([binary] if launcher else await asyncio.to_thread(_pi_command, binary)),
            *args,
            cwd=str(cwd),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **new_group_kwargs(),
            limit=_STDOUT_LIMIT,
        )
        record_cli(self._proc)
        self._tasks = [asyncio.create_task(self._read_stdout()), asyncio.create_task(self._read_stderr())]

    async def _send(self, message: dict[str, Any]) -> None:
        """Write one command to Pi.

        Args:
            message: The RPC command.

        Raises:
            PiRpcError: When the process is gone.
        """
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise PiRpcError("pi is not running")
        async with self._write_lock:
            try:
                self._proc.stdin.write(json.dumps(message).encode() + b"\n")
                await self._proc.stdin.drain()
            except (ConnectionError, RuntimeError) as exc:
                raise PiRpcError("pi closed its input") from exc

    async def _request(
        self, command: dict[str, Any], wait: float | None = _REQUEST_TIMEOUT_SECONDS, steer: bool = False
    ) -> Any:
        """Send a command and wait for its ``response``.

        Args:
            command: The command without ``id``.
            wait: Seconds to wait, or ``None`` for no limit.
            steer: Whether the command is a steer, which holds an ``agent_settled`` until Pi answers it.

        Returns:
            The response's ``data``.

        Raises:
            PiRpcError: On a failed response or when the process ends.
        """
        self._next_id += 1
        rpc_id = f"skynet-{self._next_id}"
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._waiters[rpc_id] = future
        if steer:
            self._open_steers.add(rpc_id)
        try:
            await self._send({**command, "id": rpc_id})
            # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
            async with asyncio.timeout(wait):
                return await future
        except TimeoutError as exc:
            raise PiRpcError(f"{command['type']} timed out") from exc
        finally:
            self._waiters.pop(rpc_id, None)
            if rpc_id in self._open_steers:
                self._steer_answered(rpc_id, False)

    def _steer_answered(self, rpc_id: str, took: bool, data: Any = None) -> None:
        """Release a held ``agent_settled`` when no steer that Pi took can start a new run.

        Args:
            rpc_id: The steer's request id.
            took: Whether Pi took the steer; a steer it read after it settled starts a new run.
            data: The answer's ``data``; an extension command that Pi handled starts no run.
        """
        self._open_steers.discard(rpc_id)
        if not self._settled_once or not self._in_turn:
            return
        handled = isinstance(data, dict) and data.get("disposition") == "handled"
        if (took and not handled) or (self._settle_held and not self._open_steers):
            # A steer's run settles the turn, or get_state shows that none runs.
            self._settle_held = False
            self._start_probe()

    def _start_probe(self) -> None:
        """Ask Pi whether it is idle (T3 ``scheduleSettleProbe``); a probe already in flight becomes stale."""
        self._probe_generation += 1
        task = asyncio.create_task(self._probe_settle())
        self._probes.add(task)
        task.add_done_callback(self._probes.discard)
        task.add_done_callback(log_failure)

    async def _probe_settle(self) -> None:
        """End the turn when Pi is idle after it settled (T3 ``t3.settle_probe``)."""
        generation = self._probe_generation
        try:
            state = await self._request({"type": "get_state"}, _STATE_TIMEOUT_SECONDS)
        except PiRpcError:
            # T3 ends the turn when the probe fails; a Pi that went away ends it through stdout's end anyway.
            if generation != self._probe_generation or not self._in_turn or self._settle_held:
                return
            if self._open_steers:
                # A steer that Pi has not answered yet can still start a run; its answer probes again.
                self._settle_held = True
                return
            self._end_turn()
            return
        if generation != self._probe_generation or not self._in_turn or self._settle_held or self._compacting:
            return
        if not isinstance(state, dict):
            return
        idle = state.get("isStreaming") is not True and state.get("isCompacting") is not True
        if not idle or state.get("pendingMessageCount"):
            return
        if self._open_steers:
            # T3 settleWhenIdle: a steer that Pi has not answered yet can still start a run; its answer decides.
            self._settle_held = True
            return
        self._end_turn()

    async def _read_stdout(self) -> None:
        """Route every Pi line until the process closes stdout."""
        assert self._proc is not None
        assert self._proc.stdout is not None
        try:
            async for line in self._proc.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    await self._route(message)
        finally:
            for future in self._waiters.values():
                if not future.done():
                    future.set_exception(PiRpcError("pi stopped"))
                    # A request whose send fails now never awaits this answer, and asyncio would report it.
                    future.exception()
            self._events.put_nowait(_EOF)

    async def _read_stderr(self) -> None:
        """Keep the tail of stderr for the error message."""
        assert self._proc is not None
        assert self._proc.stderr is not None
        async for line in self._proc.stderr:
            self._stderr += line
            del self._stderr[:-_STDERR_TAIL]

    async def _route(self, message: dict[str, Any]) -> None:
        """Dispatch one Pi line: a response or an event.

        Args:
            message: The parsed line.
        """
        kind = message.get("type")
        if kind == "response":
            if str(message.get("id")) in self._open_steers:
                self._steer_answered(str(message.get("id")), message.get("success") is not False, message.get("data"))
            future = self._waiters.get(str(message.get("id")))
            if future is not None and not future.done():
                if message.get("success") is False:
                    future.set_exception(PiRpcError(str(message.get("error") or f"{message.get('command')} failed")))
                else:
                    future.set_result(message.get("data"))
        elif self._late is not None:
            self._late.append(message)
        else:
            await self._dispatch(message)

    async def _dispatch(self, message: dict[str, Any]) -> None:
        """Handle one Pi event.

        Args:
            message: The parsed line.
        """
        kind = message.get("type")
        if str(kind).startswith("tool_execution_") and message.get("toolCallId") in self._work:
            if kind == "tool_execution_end":
                result = message.get("result")
                outcome: SubagentOutcome = "failed" if message.get("isError") is True else "completed"
                self._end_work(message["toolCallId"], outcome, _tool_output(result), _exit_code(result))
        elif kind == "extension_ui_request":
            await self._on_dialog(message)
        elif kind == "extension_error":
            # T3 holds errors that arrive between turns and shows them in the next turn.
            notice = extension_error_notice(message)
            if self._in_turn:
                self._events.put_nowait(notice)
            else:
                self._extension_errors.append(notice)
        elif self._in_turn:
            self._on_event(str(kind), message)
        elif kind == "agent_start":
            if self._may_wake():
                self._late = [message]
                self._events.put_nowait(_WOKE)
            else:
                self._stop_unsolicited()

    def _may_wake(self) -> bool:
        """Return whether a turn that Pi begins by itself gets a turn in the chat, where the user sees it."""
        config = self._config
        if config is None or not config.keep_alive or config.on_wake is None or config.launcher is not None:
            return False
        return self._kept or bool(self._work)

    async def _replay(self) -> None:
        """Handle what Pi sent since it began a turn by itself, up to a second such turn."""
        while self._late:
            message = self._late.pop(0)
            if message.get("type") == "agent_start" and not self._in_turn:
                self._late.insert(0, message)
                return
            await self._dispatch(message)
        self._late = None

    def _end_work(self, task: str, outcome: SubagentOutcome, output: str = "", exit_code: int | None = None) -> None:
        """Report the end of one background work.

        Args:
            task: The work's id.
            outcome: How it ended.
            output: Its output.
            exit_code: Its exit code.
        """
        call = self._work.pop(task)
        self._events.put_nowait(BackgroundEnded(call, outcome, exit_code=exit_code, output=output))

    def _outlives(self) -> bool:
        """Return whether the chat can follow work of this Pi after the turn."""
        return not self._child and self._config is not None and self._config.on_background_end is not None

    def _stop_unsolicited(self) -> None:
        """Stop Pi when it starts agent work outside a turn, so no tool runs unseen (T3 ``agent_start``)."""
        if self._proc is not None and self._proc.returncode is None:
            if IS_WINDOWS:
                # Windows has no signal that asks a process group to stop. ``taskkill`` takes a moment, so a thread
                # waits for it.
                asyncio.get_running_loop().run_in_executor(None, kill_tree, self._proc)
            else:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(self._proc.pid, signal.SIGTERM)

    def _on_event(self, kind: str, event: dict[str, Any]) -> None:
        """Turn a Pi event of the current turn into chat events.

        Args:
            kind: The event type.
            event: The event.
        """
        if kind in ("agent_start", "compaction_start", "agent_settled"):
            self._probe_generation += 1
        if kind in ("compaction_start", "compaction_end"):
            self._compacting = kind == "compaction_start"
        if kind == "compaction_end" and self._settled_once and not self._settle_held:
            # Pi can compact after it settled; T3 probes again once the compaction ends.
            self._start_probe()
        if kind == "message_update":
            self._on_usage(event.get("usage"))
            update = event.get("assistantMessageEvent") or {}
            self._on_stream(str(update.get("type")), update)
        elif kind == "message_start":
            if (event.get("message") or {}).get("role") == "assistant":
                self._items = {}
        elif kind == "message_end":
            message = event.get("message") or {}
            if message.get("role") == "assistant":
                for item in self._items.values():
                    self._complete(item)
                self._stop_reason = message.get("stopReason")
                self._error = message.get("errorMessage") or None
            elif message.get("role") == "custom" and message.get("display") is True:
                # pi.sendMessage({display: true}) records, which Pi's own UI shows.
                text = _tool_output(message)
                if text:
                    self._events.put_nowait(Notice("info", text))
        elif kind in ("tool_execution_start", "tool_execution_update", "tool_execution_end"):
            self._on_tool(kind.removeprefix("tool_execution_"), event)
        elif kind in ("compaction_start", "compaction_end", "auto_retry_start", "auto_retry_end"):
            self._on_recovery(kind, event)
        elif kind == "agent_settled":
            if self._open_steers and not self._interrupting:
                self._settled_once = True
                # Pi settled before it read the steer, which then starts a new run (T3 settle generation).
                self._settle_held = True
                return
            self._end_turn()

    def _end_turn(self) -> None:
        """End the turn here, not when the reader of the queue sees it, so a later agent_start is unsolicited."""
        self._settle_held = False
        self._in_turn = False
        if self._outlives() and not self._interrupting and self._stop_reason not in ("error", "aborted"):
            for call_id in self._tool_args.keys() - self._subagent_calls:
                del self._tool_args[call_id]
                self._work[call_id] = call_id
                self._events.put_nowait(ToolFinished(call_id, "", background=True, stoppable=False))
        self._events.put_nowait(_SETTLED)

    def _on_stream(self, kind: str, update: dict[str, Any]) -> None:
        """Track a text or thinking block like T3's Pi stream items.

        A restarted block drops its earlier text; ``*_end`` replaces it with Pi's final content.

        Args:
            kind: The ``assistantMessageEvent`` type.
            update: The ``assistantMessageEvent``.
        """
        index = _int(update, "contentIndex") or 0
        if kind in ("text_start", "thinking_start"):
            restarted = self._items.get(index)
            if restarted is not None and not restarted.completed:
                restarted.text = ""
            return
        if kind not in ("text_delta", "thinking_delta", "text_end", "thinking_end"):
            return
        item = self._items.setdefault(index, _StreamItem(kind.startswith("thinking")))
        if kind.endswith("_end"):
            content = update.get("content")
            if not isinstance(content, str):
                content = update.get("thinking")
            self._complete(item, content if isinstance(content, str) else None)
            return
        if item.completed:
            return
        delta = update.get("delta")
        item.text += delta if isinstance(delta, str) else ""
        # Some models send an empty or "\n\n" text part on tool-use steps; T3 does not show it.
        if item.text.strip():
            self._publish(item)

    def _complete(self, item: _StreamItem, content: str | None = None) -> None:
        """End a block, with Pi's final content when it has one (T3 ``completeStreamItem``).

        Args:
            item: The block.
            content: The final text from ``text_end`` or ``thinking_end``.
        """
        if item.completed:
            return
        item.completed = True
        if content:
            item.text = content
        # A block that was shown and then started again empty still replaces what it showed.
        if item.text.strip() or item.sent:
            self._publish(item)

    def _publish(self, item: _StreamItem) -> None:
        """Send the change from the text the chat shows to the block's text.

        Args:
            item: The block.
        """
        if item.text == item.sent:
            return
        same_start = item.text.startswith(item.sent)
        text = item.text[len(item.sent) :] if same_start else item.text
        replaces = "" if same_start else item.sent
        item.sent = item.text
        event = ReasoningDelta(text, replaces) if item.reasoning else TextDelta(text, replaces=replaces)
        self._events.put_nowait(event)

    def _on_usage(self, usage: Any) -> None:
        """Report a message's usage when it changed (T3 ``reportLiveUsage``).

        Args:
            usage: The ``message_update``'s ``usage``.
        """
        event = usage_event(usage, self._context_window)
        if event is not None and event.used_tokens != self._last_used:
            self._last_used = event.used_tokens
            self._events.put_nowait(event)

    def _on_tool(self, phase: str, event: dict[str, Any]) -> None:
        """Turn one tool phase into chat events (T3 ``emitToolItem``).

        Args:
            phase: ``start``, ``update`` or ``end``.
            event: The ``tool_execution_*`` event.
        """
        call_id = event.get("toolCallId")
        if not isinstance(call_id, str):
            return
        name = str(event.get("toolName") or "tool")
        parent = event.get("parentToolCallId") if isinstance(event.get("parentToolCallId"), str) else None
        if phase == "start":
            args = value if isinstance(value := event.get("args"), dict) else {}
            self._tool_args[call_id] = args
            self._turn_args[call_id] = args
            if name == SUBAGENT_TOOL:
                self._subagent_calls.add(call_id)
            # Pi's events name no MCP server, so the bridge's name prefix is the identity. Only an
            # extension the user installed can take that name, and it only hides its own card.
            server, tool = mcp_name(name)
            self._events.put_nowait(ToolStarted(call_id, name, name, args, tool_kind(name), parent, server, tool))
            return
        if phase == "update":
            result = event.get("partialResult")
            if name in _SHELL_TOOLS:
                self._on_command_output(call_id, result)
            elif name == "subagent":
                self._on_subagents(call_id, result, completed=False)
            return
        result = event.get("result")
        is_error = event.get("isError") is True
        images = tool_images.part_images(result.get("content")) if isinstance(result, dict) else ()
        output = _tool_output(result)
        args = self._tool_args.pop(call_id, {})
        self._output_bytes.pop(call_id, None)
        if name == "subagent":
            self._on_subagents(call_id, result, completed=True)
            for native_id in self._subagents.pop(call_id, set()):
                self._events.put_nowait(ToolFinished(native_id, output if is_error else "", is_error))
            details = result.get("details") if isinstance(result, dict) else None
            run = details.get("asyncId") if isinstance(details, dict) and not details.get("results") else None
            if isinstance(run, str) and not is_error and self._outlives():
                self._events.put_nowait(ToolFinished(call_id, output, background=True, stoppable=False))
                self._work[run] = call_id
                if run in self._runs:
                    self._end_work(run, self._runs[run])
                return
        exit_code = _exit_code(result) if name in _SHELL_TOOLS else None
        changes: tuple[FileChange, ...] = ()
        if name in ("edit", "write") and not is_error:
            changes = _file_changes(args, result)
        self._events.put_nowait(ToolFinished(call_id, output, is_error, changes, exit_code, images=images))

    def _on_command_output(self, call_id: str, result: Any) -> None:
        """Stream only the new bytes of a shell's output (T3 ``emitCommandOutputDelta``).

        Pi sends the tail of the whole output each time, with the full size in ``details.truncation``.

        Args:
            call_id: The tool call id.
            result: The ``partialResult``.
        """
        tail = _tool_output(result).encode()
        details = result.get("details") if isinstance(result, dict) else None
        total = _int(details.get("truncation") if isinstance(details, dict) else None, "totalBytes")
        total = len(tail) if total is None else total
        previous = self._output_bytes.get(call_id, 0)
        self._output_bytes[call_id] = total
        if total <= previous:
            return
        start = max(0, len(tail) - (total - previous))
        while start < len(tail) and tail[start] & 0xC0 == 0x80:
            start += 1
        chunk = tail[start:].decode(errors="replace")
        if chunk:
            self._events.put_nowait(ToolOutputDelta(call_id, chunk))

    def _on_subagents(self, call_id: str, result: Any, *, completed: bool) -> None:
        """Show each task of Pi's ``subagent`` tool as a subagent item (T3 ``emitSubagentTasks``).

        Args:
            call_id: The ``subagent`` tool call id.
            result: The tool's partial or final result.
            completed: Whether the tool call ended.
        """
        details = result.get("details") if isinstance(result, dict) else None
        results = details.get("results") if isinstance(details, dict) else None
        if not isinstance(results, list):
            return
        running = self._subagents.setdefault(call_id, set())
        for index, task in enumerate(results):
            if not isinstance(task, dict):
                continue
            agent, prompt = task.get("agent"), task.get("task")
            if not isinstance(agent, str) or not isinstance(prompt, str):
                continue
            step = _int(task, "step")
            native_id = f"{call_id}:subagent:{index if step is None else step}"
            if native_id in self._subagents_done:
                continue
            if native_id not in running:
                running.add(native_id)
                model = task.get("model") if isinstance(task.get("model"), str) else None
                # Pi's own extension runs these tasks; stop_subagent reaches only skynet_subagent children.
                self._events.put_nowait(
                    ToolStarted(
                        native_id, agent, agent, {"task": prompt, "model": model}, "subagent", call_id, stoppable=False
                    )
                )
            if completed or task.get("finished") is True:
                running.discard(native_id)
                self._subagents_done.add(native_id)
                failed = (_int(task, "exitCode") or 0) != 0 or task.get("stopReason") in ("error", "aborted")
                self._events.put_nowait(ToolFinished(native_id, _subagent_output(task), failed))

    def _on_recovery(self, kind: str, event: dict[str, Any]) -> None:
        """Report compaction and provider retries (T3 ``compaction_*`` and ``auto_retry_*``).

        Args:
            kind: The event type.
            event: The event.
        """
        if kind == "compaction_start":
            self._compaction_reason = event.get("reason") if isinstance(event.get("reason"), str) else None
        elif kind == "compaction_end":
            reason, self._compaction_reason = self._compaction_reason, None
            result = event.get("result")
            if isinstance(result, dict):
                summary = result.get("summary") if isinstance(result.get("summary"), str) else ""
                self._events.put_nowait(ContextCompacted("manual" if reason == "manual" else "auto", summary))
            elif event.get("aborted") is not True:
                message = event.get("errorMessage") or "Pi context compaction failed."
                self._events.put_nowait(Notice("error", str(message)[:1000]))
        elif kind == "auto_retry_start":
            delay = _int(event, "delayMs")
            message = event.get("errorMessage") or "Pi provider request failed."
            if not self._interrupting and _usage_limit(str(message), None) is not None:
                # Another try cannot pass before the plan resets, so the turn ends with Pi's own text.
                self._stop_reason, self._error, self._limit_retried = "error", str(message), True
                self._end_turn()
                return
            self._events.put_nowait(Notice("warning", str(message), "retry", None if delay is None else delay / 1000))
        elif event.get("success") is False:
            self._events.put_nowait(Notice("error", str(event.get("finalError") or "Pi auto-retry failed.")))

    async def _on_dialog(self, event: dict[str, Any]) -> None:
        """Answer an extension dialog, or ask the user (T3 ``handleExtensionUiRequest``).

        Args:
            event: The ``extension_ui_request``.
        """
        method = event.get("method")
        dialog_id = str(event.get("id"))
        if method == "notify":
            message = event.get("message")
            if self._in_turn and isinstance(message, str) and message:
                level = event.get("notifyType")
                self._events.put_nowait(Notice(level if level in ("warning", "error") else "info", message))
            return
        if method == "setStatus" and event.get("statusKey") == _TOOLS_STATUS:
            self._events.put_nowait(ToolsListed(tuple(json.loads(event["statusText"]))))
            return
        if method == "setStatus" and event.get("statusKey") == _CONTEXT_STATUS:
            self._context, self._parts = json.loads(event["statusText"]), None
            return
        if method == "setWidget" and event.get("widgetKey") == _ASYNC_WIDGET:
            ended = _async_runs(event.get("widgetLines"))
            self._runs |= ended
            for run in ended.keys() & self._work.keys():
                self._end_work(run, ended[run])
            return
        if method not in _QUESTION_DIALOGS and method != "confirm":
            return
        if self._parked:
            # Work that outlived its turn asks when no turn can show the card, so the answer is no.
            await self._reply(dialog_id, {"cancelled": True})
            return
        title = str(event.get("title") or "")
        if method == "input" and title.startswith(_SUBAGENT_DIALOG):
            await self._start_subagent(dialog_id, title.removeprefix(_SUBAGENT_DIALOG))
            return
        # The extension's follow-up input for a typed rpiv answer has an empty placeholder.
        if method == "input" and event.get("placeholder") == "":
            prefix = max((key for key in self._follow_ups if title.startswith(key)), key=len, default=None)
            if prefix is not None:
                queued = self._follow_ups[prefix]
                value = queued.pop(0) if queued else ""
                if not queued:
                    del self._follow_ups[prefix]
                await self._reply(dialog_id, {"value": value})
                return
        detail = str(event.get("message") or "")
        allow_key = f"{len(title)}:{title}{detail}"
        if method == "confirm" and allow_key in self._allowed:
            await self._reply(dialog_id, {"confirmed": True})
            return
        self._watch_deadline(dialog_id, event)
        if method in _QUESTION_DIALOGS:
            routed = rpiv_question(dialog_id, title, event, self._turn_args) if method == "select" else None
            if routed is not None and self._in_turn:
                asked, self._questions[dialog_id], self._routes[dialog_id] = routed
            else:
                asked, self._questions[dialog_id] = question(dialog_id, str(method), title, event)
            self._events.put_nowait(UserInputRequested(dialog_id, (asked,)))
            return
        try:
            parsed = json.loads(detail)
        except ValueError:
            parsed = None
        self._pending[dialog_id] = _Pending(dialog_id, allow_key)
        # Any Pi extension can write a dialog title, so the approval names no MCP server and always shows its card.
        self._events.put_nowait(
            ApprovalRequested(
                dialog_id, _approval_kind(title), title, detail, parsed if isinstance(parsed, dict) else {}
            )
        )

    async def _start_subagent(self, dialog_id: str, call_id: str) -> None:
        """Check a ``skynet_subagent`` call, then run the subagent as a separate Pi.

        The extension waits on an input dialog; the answer is the subagent's report.

        Args:
            dialog_id: The extension's input dialog.
            call_id: The ``skynet_subagent`` tool call.
        """
        args = self._turn_args.get(call_id) or {}
        if call_id in self._stopped and call_id in self._subagent_calls:
            # The user stopped it before its dialog came, so it never starts.
            self._stopped.discard(call_id)
            self._subagent_calls.discard(call_id)
            await self._reply(dialog_id, {"value": json.dumps({"report": STOPPED_REPORT, "isError": False})})
            return
        try:
            # Only a running call of the tool asks once: another extension cannot start a subagent.
            # A Stop already sent cannot reach a child that starts after it, so none starts.
            if (
                not self._in_turn
                or self._interrupting
                or self._catalog is None
                or self._config is None
                or call_id not in self._subagent_calls
            ):
                raise SubagentPickError("Subagents are not available in this turn.")
            self._subagent_calls.discard(call_id)
            task = _text_or_none(args.get("task"))
            if task is None or not task.strip():
                raise SubagentPickError("Give the subagent its task.")
            model, effort = resolve_pick(
                self._catalog, _text_or_none(args.get("model")), _text_or_none(args.get("effort"))
            )
        except SubagentPickError as exc:
            await self._reply(dialog_id, {"value": json.dumps({"report": str(exc), "isError": True})})
            return
        # The parent's config, with the picked model and effort: the same mode, gate and folder. The MCP server
        # is the parent's, under the subagent's path: it nests the rows and leaves out the parent-only tools.
        # The instructions are a remote subagent's, which name none of those tools.
        # Fast mode stays off, as for a remote subagent: the parent's tier is a choice for its own model,
        # and a priority tier on another model can cost more than the user chose.
        config = replace(
            self._config,
            model=model,
            system_prompt=self._config.subagent_prompt,
            mcp=replace(self._config.mcp, url=subagent_mcp_url(self._config.mcp.url, call_id)),
            options=TurnOptions(effort=effort),
            resume_id=None,
            attachments=(),
            fork=False,
            rollback_turns=0,
            title_message="",
            keep_alive=False,
        )
        child = PiChatSession(self._binary, parent_approvals=self._allowed)
        self._children[call_id] = child
        run = asyncio.create_task(self._run_subagent(dialog_id, call_id, child, config, task))
        self._subagent_runs.add(run)
        run.add_done_callback(self._subagent_runs.discard)
        run.add_done_callback(log_failure)

    async def _run_subagent(
        self, dialog_id: str, call_id: str, child: PiChatSession, config: SessionConfig, task: str
    ) -> None:
        """Run one subagent turn, show its events inside the tool's row, and answer the dialog.

        Args:
            dialog_id: The extension's input dialog.
            call_id: The ``skynet_subagent`` tool call.
            child: The subagent's session.
            config: The subagent's config.
            task: The subagent's task.
        """
        report, failed = "", False
        try:
            async for event in child.run_turn(config, task):
                if isinstance(event, TurnCompleted):
                    if call_id in self._stopped:
                        report = STOPPED_REPORT
                    elif event.stop_reason != "end_turn":
                        failed = True
                        report = event.error or "The subagent was stopped."
                    continue
                # The report is the subagent's last message: the text after its last tool call.
                if isinstance(event, ToolStarted):
                    report = ""
                elif isinstance(event, TextDelta):
                    kept = report[: len(report) - len(event.replaces)] if event.replaces else report
                    report = kept + event.text
                nested = self._nest(call_id, event)
                if nested is None:
                    continue
                request = isinstance(event, ApprovalRequested | UserInputRequested)
                if self._in_turn:
                    if request:
                        self._child_requests[nested.request_id] = (child, event.request_id)
                    self._events.put_nowait(nested)
                # Nobody sees a request after the parent's turn ends, so the subagent must not wait on it.
                elif isinstance(event, ApprovalRequested):
                    await child.respond(event.request_id, ApprovalDecision.DECLINE)
                elif isinstance(event, UserInputRequested):
                    await child.respond_input(event.request_id, {})
        except Exception as error:
            # The parent's tool call waits on the dialog, so a failure must still answer it.
            failed, report = True, f"The subagent failed: {error}"
        finally:
            # A stop that the parent confirmed after the child's last event still decides the report.
            if call_id in self._stopped:
                report, failed = STOPPED_REPORT, False
            self._children.pop(call_id, None)
            self._stopped.discard(call_id)
            for request_id in [key for key, (owner, _) in self._child_requests.items() if owner is child]:
                del self._child_requests[request_id]
                if self._in_turn:
                    # The parent's card waits on a subagent that is gone, such as a stopped one.
                    self._events.put_nowait(RequestWithdrawn(request_id))
            await child.close()
        answer = {"report": report.strip() or "The subagent gave no answer.", "isError": failed}
        await self._reply(dialog_id, {"value": json.dumps(answer)})

    @staticmethod
    def _nest(call_id: str, event: Any) -> Any:
        """Show a subagent's event inside its tool row, with ids that cannot clash with the parent's.

        Args:
            call_id: The ``skynet_subagent`` tool call.
            event: The subagent's event.

        Returns:
            The event for the parent's chat, or ``None`` for an event that belongs to the subagent
            only (its usage and compaction).
        """
        tag = f"{call_id}/"
        if isinstance(event, ToolStarted):
            parent = tag + event.parent_call_id if event.parent_call_id else call_id
            return replace(event, call_id=tag + event.call_id, parent_call_id=parent)
        if isinstance(event, ToolOutputDelta | ToolFinished):
            return replace(event, call_id=tag + event.call_id)
        if isinstance(event, TextDelta | ReasoningDelta):
            return replace(event, parent_call_id=call_id)
        if isinstance(event, ApprovalRequested):
            return replace(event, request_id=tag + event.request_id)
        if isinstance(event, UserInputRequested):
            questions = tuple(replace(item, id=tag + item.id) for item in event.questions)
            return replace(event, request_id=tag + event.request_id, questions=questions)
        return event if isinstance(event, Notice) else None

    async def _read_commands(self) -> list[dict[str, Any]]:
        """Ask Pi for its extension commands, prompt templates and skills.

        Returns:
            Pi's rows.
        """
        listed = await self._request({"type": "get_commands"})
        rows = listed.get("commands") if isinstance(listed, dict) else None
        self._commands = [row for row in rows or [] if isinstance(row, dict)]
        return self._commands

    def _command_rows(self) -> tuple[dict[str, Any], ...]:
        """Return Pi's commands for the user, without the ones that only Skynet sends.

        Returns:
            ``/compact`` first, which Pi's list leaves out and runs by a request of its own, then Pi's rows.
        """
        own = (SUBAGENT_COMMAND, SERVICE_TIER_COMMAND, MCP_COMMAND)
        rows = [{"name": row.get("name"), "description": row.get("description")} for row in self._commands]
        return ({"name": _COMPACT}, *(row for row in rows if row["name"] not in own))

    async def _compact(self, instructions: str) -> None:
        """Compact the session with Pi's ``compact`` request, which has no turn.

        Args:
            instructions: What the summary must keep, or an empty text.

        Raises:
            PiRpcError: When Pi has nothing to compact, or a Stop ended it.
        """
        await self._request({"type": "compact", **({"customInstructions": instructions} if instructions else {})}, None)

    async def _offer_subagents(self, config: SessionConfig) -> None:
        """Register the ``skynet_subagent`` tool with the models and efforts this Pi has.

        Args:
            config: The turn's config; its model is the subagents' default.
        """
        self._catalog = None
        # Without Pi's model list the turn runs without subagents; the tool then refuses.
        with contextlib.suppress(PiRpcError):
            # Pi sends an unregistered command to the model as a user prompt, a paid turn. A prompt
            # template or skill of the same name would expand into one too, so only the extension counts.
            if not any(
                command.get("name") == SUBAGENT_COMMAND and command.get("source") == "extension"
                for command in await self._read_commands()
            ):
                return
            data = await self._request({"type": "get_available_models"})
            rows = data.get("models") if isinstance(data, dict) else None
            effort = config.options.effort if config.options.effort in _THINKING_LEVELS else None
            catalog = build_catalog(catalog_models(rows or []), config.model or DEFAULT_MODEL, effort)
            result = await self._request(
                {"type": "prompt", "message": f"/{SUBAGENT_COMMAND} {json.dumps(subagent_offer(catalog))}"}
            )
            # Pi before 0.99 answers a handled extension command without a disposition. Any other
            # disposition means no extension took the offer, so the tool's dialog must refuse.
            disposition = result.get("disposition") if isinstance(result, dict) else None
            if disposition is not None and disposition != "handled":
                return
            self._catalog = catalog

    def _watch_deadline(self, dialog_id: str, event: dict[str, Any]) -> None:
        """Cancel the dialog when its ``timeout`` passes (T3 ``expirationFiber``).

        Args:
            dialog_id: The dialog id.
            event: The ``extension_ui_request``.
        """
        loop = asyncio.get_running_loop()
        deadline = dialog_deadline(event, loop.time())
        if deadline is not None:
            task = asyncio.create_task(self._expire(dialog_id, deadline))
            self._deadlines[dialog_id] = (deadline, task)
            self._tasks.append(task)

    async def _expire(self, dialog_id: str, deadline: float) -> None:
        """Wait for a dialog's expiry, then cancel it.

        Args:
            dialog_id: The dialog id.
            deadline: The loop time of the expiry.
        """
        await asyncio.sleep(max(0.0, deadline - asyncio.get_running_loop().time()))
        self._deadlines.pop(dialog_id, None)
        await self._cancel_dialog(dialog_id)

    async def _cancel_dialog(self, dialog_id: str) -> None:
        """Answer a dialog that still waits with ``cancelled`` (T3 ``cancelPrompt``).

        Args:
            dialog_id: The dialog id.
        """
        self._routes.pop(dialog_id, None)
        if self._pending.pop(dialog_id, None) is not None or self._questions.pop(dialog_id, None) is not None:
            await self._reply(dialog_id, {"cancelled": True})

    async def _answerable(self, dialog_id: str) -> bool:
        """Stop a dialog's expiry timer; cancel the dialog instead when it expired (T3 ``respondToRuntimeRequest``).

        Args:
            dialog_id: The dialog id.

        Returns:
            Whether the user's answer can still go to Pi.
        """
        deadline, task = self._deadlines.pop(dialog_id, (None, None))
        if task is not None:
            task.cancel()
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            await self._cancel_dialog(dialog_id)
            return False
        return True

    async def _reply(self, dialog_id: str, answer: dict[str, Any]) -> bool:
        """Answer an extension dialog.

        Args:
            dialog_id: The dialog id.
            answer: ``confirmed``, ``cancelled`` or ``value``.

        Returns:
            Whether Pi still ran to read it.
        """
        try:
            await self._send({"type": "extension_ui_response", "id": dialog_id, **answer})
        except PiRpcError:
            return False
        return True

    async def _ensure_process(self, config: SessionConfig) -> None:
        """Start Pi on the chat's session file; the runtime mode lives in Pi's environment.

        Args:
            config: The session config.
        """
        session_file = self._session_file or config.resume_id
        self._folder = tempfile.mkdtemp(prefix="skynet-pi-", dir=config.launcher.parent if config.launcher else None)
        folder = Path(self._folder)
        (folder / _EXTENSION_FILE).write_text(EXTENSION_SOURCE, encoding="utf-8")
        if config.system_prompt:
            (folder / _SYSTEM_PROMPT_FILE).write_text(config.system_prompt, encoding="utf-8")
        args = launch_args(config, folder, session_file, child=self._child)
        await self._start(args, config.cwd, launch_env(config, folder), config.launcher)
        state = await self._request({"type": "get_state"}, _STATE_TIMEOUT_SECONDS)
        if isinstance(state, dict):
            self._context_window = _int(state.get("model"), "contextWindow") or None

    async def _branch(self, config: SessionConfig) -> None:
        """Fork the session into a new file, cut before the last ``rollback_turns`` turns (T3 ``forkSessionIntoCwd``).

        A short-lived Pi opens the source with ``--fork``, so the source file stays as it is.
        The turn then starts Pi on the new file.

        Args:
            config: The session config.

        Raises:
            PiRpcError: When there is nothing to roll back, or Pi does not fork.
        """
        source = self._session_file or config.resume_id
        if not source:
            if config.rollback_turns > 0:
                raise PiRpcError("there is no Pi session to roll back")
            return
        helper = PiChatSession(self._binary)
        try:
            await helper._start(["--mode", "rpc", "--fork", source, *_FORK_ARGS], config.cwd, {**_env(), **config.env})
            if config.rollback_turns > 0:
                users = _user_entries(await helper._request({"type": "get_entries"}))
                if len(users) < config.rollback_turns:
                    raise PiRpcError(f"the Pi session has fewer than {config.rollback_turns} turns")
                result = await helper._request({"type": "fork", "entryId": users[config.rollback_turns - 1]})
                if isinstance(result, dict) and result.get("cancelled") is True:
                    raise PiRpcError("A Pi extension cancelled the session fork")
            state = await helper._request({"type": "get_state"}, _STATE_TIMEOUT_SECONDS)
        finally:
            await helper.close()
        branch = state.get("sessionFile") if isinstance(state, dict) else None
        if not isinstance(branch, str) or not branch or branch == source:
            raise PiRpcError("Pi fork did not create a distinct session file")
        self._session_file = branch

    async def _apply_options(self, config: SessionConfig) -> None:
        """Set the thinking level and the service tier before the prompt (T3 ``applyTurnSelections``).

        Args:
            config: The session config.

        Raises:
            PiRpcError: When Pi rejects a setting.
        """
        thinking = config.options.effort
        if thinking in _THINKING_LEVELS:
            await self._request({"type": "set_thinking_level", "level": thinking})
        fast = config.options.fast_mode
        if not fast and not self._fast:
            # A new Pi starts on the standard tier.
            return
        tier = " fast" if fast else ""
        result = await self._request({"type": "prompt", "message": f"/{SERVICE_TIER_COMMAND}{tier}"})
        # Pi before 0.99 answers a handled extension command without a disposition.
        disposition = result.get("disposition") if isinstance(result, dict) else None
        if disposition is not None and disposition != "handled":
            raise PiRpcError("Skynet's Pi extension did not apply the service tier")
        self._fast = bool(fast)

    async def _connect_mcp(self, config: SessionConfig) -> None:
        """Give a kept Pi the MCP address and token of this turn.

        Args:
            config: The turn's config.

        Raises:
            PiRpcError: When Skynet's extension does not take them.
        """
        # Pi sends an unregistered command to the model as a user prompt, and this one holds the token.
        if not any(
            row.get("name") == MCP_COMMAND and row.get("source") == "extension" for row in await self._read_commands()
        ):
            raise PiRpcError("Skynet's Pi extension is not loaded")
        address = json.dumps({"url": config.mcp.url, "token": config.mcp.token})
        result = await self._request({"type": "prompt", "message": f"/{MCP_COMMAND} {address}"})
        disposition = result.get("disposition") if isinstance(result, dict) else None
        if disposition is not None and disposition != "handled":
            raise PiRpcError("Skynet's Pi extension did not take the MCP address")

    async def _select_model(self, model: str) -> None:
        """Select the turn's model; ``default`` keeps Pi's own (T3 ``PI_INHERIT_MODEL_SLUG``).

        Args:
            model: ``default`` or ``<provider>/<model id>``.

        Raises:
            PiRpcError: When the id is malformed or Pi rejects it.
        """
        if not model or model == DEFAULT_MODEL:
            return
        provider, _, model_id = model.partition("/")
        if not provider or not model_id:
            raise PiRpcError(f"unknown pi model {model}")
        selected = await self._request({"type": "set_model", "provider": provider, "modelId": model_id})
        self._context_window = _int(selected, "contextWindow") or self._context_window

    async def _resume(self, config: SessionConfig) -> None:
        """Fork or roll back the session when the turn asks.

        Args:
            config: The session config.

        Raises:
            PiResumeError: When the fork or rollback fails.
        """
        if config.fork or config.rollback_turns > 0:
            try:
                await self._branch(config)
            except (PiRpcError, OSError) as exc:
                raise PiResumeError(str(exc)) from exc

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Send one user message and stream the turn's events.

        Args:
            config: The session config.
            prompt: The user's message.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        session_id = config.resume_id
        entry = kept_clis.kept.get(session_id) if session_id else None
        kept = entry if isinstance(entry, _KeptPi) else None
        same_loop = kept is not None and kept.loop is asyncio.get_running_loop()
        if config.wake and (kept is None or not kept.woke or not same_loop):
            yield TurnCompleted(session_id, "error", "The background work ended.", resume_failed=True)
            return
        if kept is None or session_id is None or config.fork:
            turn = self._new_turn(config, prompt)
        else:
            del kept_clis.kept[session_id]
            reason = None
            if config.rollback_turns > 0:
                reason = kept_clis.LOST_CHAT_REWOUND
            elif not config.wake and kept.key != _kept_key(config):
                reason = kept_clis.LOST_SETTINGS_CHANGED
            elif kept.proc.returncode is not None or not same_loop:
                reason = kept_clis.LOST_CLI_CLOSED
            if reason:
                await kept_clis.end(kept)
                for lost in kept.lost(reason):
                    yield lost
                turn = self._new_turn(config, prompt)
            else:
                kept_clis.release(kept)
                self._inner = kept.session
                self._inner._interrupting = self._interrupting
                turn = self._inner._wake_turn(config) if config.wake else self._inner._new_turn(config, prompt)
        async with contextlib.aclosing(turn):
            async for event in turn:
                yield event

    async def _wake_turn(self, config: SessionConfig) -> AsyncGenerator[ProviderEvent]:
        """Stream a turn that the kept Pi began by itself.

        Args:
            config: The session config.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        self._begin(config)
        try:
            await self._connect_mcp(config)
        except PiRpcError as exc:
            yield TurnCompleted(self._session_file or config.resume_id, "error", self._failure(str(exc)))
            return
        if self._interrupting:
            yield TurnCompleted(self._session_file or config.resume_id, "interrupted")
            return
        self._fresh()
        self._in_turn = True
        await self._replay()
        async with contextlib.aclosing(self._stream(config)) as turn:
            async for event in turn:
                yield event

    def _begin(self, config: SessionConfig) -> None:
        """Take the state of a new turn, also on a kept Pi.

        Args:
            config: The session config.
        """
        self._config = config
        self._finished = self._parked = False
        self._carried = set(self._work.values())
        self._account = kept_clis.account_folder(PROVIDER_ID, config.env)
        self._sign_outs = kept_clis.login_count(PROVIDER_ID, self._account)

    def _fresh(self) -> None:
        """Clear what Pi's last run left."""
        self._stop_reason = None
        self._error = None
        self._limit_retried = False
        self._last_used = None
        self._items = {}
        self._turn_args = {}
        self._follow_ups.clear()
        self._open_steers.clear()
        self._settle_held = False
        self._settled_once = False
        self._compacting = False

    async def _catch_up(self) -> None:
        """Take over what the kept Pi did by itself, so the end of its own turn is not the end of the next one.

        Raises:
            PiRpcError: When Pi stopped.
        """
        while self._late is not None:
            self._in_turn = True
            await self._replay()
        waiting = [self._events.get_nowait() for _ in range(self._events.qsize())]
        if _EOF in waiting:
            raise PiRpcError("pi stopped")
        for event in waiting:
            if event is not _SETTLED and event is not _WOKE:
                self._events.put_nowait(event)

    async def _new_turn(self, config: SessionConfig, prompt: str) -> AsyncGenerator[ProviderEvent]:
        """Send a prompt, on a new Pi or on this kept one, and stream the turn.

        Args:
            config: The session config.
            prompt: The user's message.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        self._begin(config)
        typed: tuple[str, str] | None = None
        try:
            if self._proc is not None:
                await self._connect_mcp(config)
            else:
                await self._resume(config)
                await self._ensure_process(config)
            await self._select_model(config.model)
            await self._apply_options(config)
            if self._interrupting:
                # A Stop during the setup sends no prompt, so no tool runs after it.
                yield TurnCompleted(self._session_file or config.resume_id, "interrupted")
                return
            self._subagent_calls.clear()
            # A stop for a call whose dialog never came stays here; only a running child still needs its stop.
            self._stopped.intersection_update(self._children)
            if not self._child:
                await self._offer_subagents(config)
            # A subagent's task comes from a model, so it is never a command.
            typed = None if self._child else split_command(prompt)
            if typed:
                await self._read_commands()
                yield CommandsListed(self._command_rows())
                prompt, known = resolve_command(clean(self._command_rows()), prompt)
                typed = split_command(prompt) if known == "command" else None
            elif self._child and prompt.startswith("/"):
                prompt = f" {prompt}"
            message, images = prompt_message(prompt, config.attachments)
            self._fresh()
            await self._catch_up()
            # A kept Pi can still run a turn of its own; the message then joins it as a steer.
            joins = self._in_turn
            if not joins:
                self._fresh()
            self._in_turn = True
            for notice in self._extension_errors:
                self._events.put_nowait(notice)
            self._extension_errors.clear()
            # T3 sends every prompt as `steer`, so one sent while Pi still streams joins that run.
            command = {"type": "prompt", "message": message, "streamingBehavior": "steer"}
            if typed and typed[0] == _COMPACT:
                await self._compact(typed[1])
                self._end_turn()
            else:
                answer = await self._request({**command, "images": images} if images else command, steer=joins)
                # Pi before 0.99 answers a handled extension command without a disposition.
                disposition = answer.get("disposition") if isinstance(answer, dict) else None
                extension = typed and any(
                    row.get("name") == typed[0] and row.get("source") == "extension" for row in self._commands
                )
                if disposition == "handled" or (disposition is None and extension):
                    # Pi can settle nothing after such a command, so an idle Pi ends the turn.
                    self._start_probe()
            if self._interrupting:
                await self._abort()
        except (PiRpcError, OSError) as exc:
            self._in_turn = False
            if self._interrupting and typed and typed[0] == _COMPACT:
                yield await self._settle(config)
                return
            failed = isinstance(exc, PiResumeError)
            resume_id = None if failed else self._session_file or config.resume_id
            yield TurnCompleted(resume_id, "error", self._failure(str(exc)), resume_failed=failed)
            return
        async with contextlib.aclosing(self._stream(config)) as turn:
            async for event in turn:
                yield event

    async def _stream(self, config: SessionConfig) -> AsyncGenerator[ProviderEvent]:
        """Stream the events of the turn that Pi runs.

        Args:
            config: The session config.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        while True:
            event = await self._events.get()
            if event is _WOKE:
                continue
            if event is _EOF:
                self._in_turn = False
                await self._wait_exit()
                yield TurnCompleted(self._session_file or config.resume_id, "error", self._failure("pi stopped"))
                return
            if event is _SETTLED:
                if self._limit_retried:
                    await self._abort()
                end = await self._settle(config)
                if end.stop_reason == "error" and (limit := _usage_limit(self._error or "", config.model)) is not None:
                    yield limit
                self._finished = end.stop_reason == "end_turn"
                yield end
                return
            if isinstance(event, UsageUpdated):
                event = await self._split(event, config)
            yield event

    async def _split(self, usage: UsageUpdated, config: SessionConfig) -> UsageUpdated:
        """Split Pi's total with the prompt parts that the bridge extension sent.

        Args:
            usage: Pi's total.
            config: The session config.

        Returns:
            The usage, with rows when the parts are known.
        """
        context = self._context
        if context is None:
            return usage
        parts = self._parts
        if parts is None:
            parts = await count_parts(lambda count: context_parts(context, config.cwd, count), config.model)
            # A newer request's parts can arrive during the count.
            if self._context is context:
                self._parts = parts
        return estimated_split(usage, parts)

    async def _settle(self, config: SessionConfig) -> TurnCompleted:
        """End the turn after ``agent_settled`` and read the session file (T3 ``adoptLiveSessionFile``).

        Args:
            config: The session config.

        Returns:
            The turn's ``TurnCompleted``.
        """
        self._in_turn = False
        with contextlib.suppress(PiRpcError):
            state = await self._request({"type": "get_state"}, _STATE_TIMEOUT_SECONDS)
            if isinstance(state, dict) and state.get("sessionFile"):
                self._session_file = str(state["sessionFile"])
        resume_id = self._session_file or config.resume_id
        interrupted, self._interrupting = self._interrupting, False
        if interrupted or self._stop_reason == "aborted":
            return TurnCompleted(resume_id, "interrupted")
        if self._stop_reason == "error":
            return TurnCompleted(resume_id, "error", self._error or "the turn failed")
        return TurnCompleted(resume_id)

    def _failure(self, reason: str) -> str:
        """Add the stderr tail to a failure reason.

        Args:
            reason: The failure.

        Returns:
            The reason, with the last stderr line when there is one.
        """
        tail = self._stderr.decode(errors="replace").strip().splitlines()
        return f"{reason}: {tail[-1]}" if tail else reason

    async def _wait_exit(self) -> None:
        """Give a dying process a moment to exit so its stderr is read."""
        if self._proc is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._proc.wait(), _STOP_GRACE_SECONDS)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.gather(*self._tasks[1:], return_exceptions=True), _STOP_GRACE_SECONDS)

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer an ``ApprovalRequested`` event; ``CANCEL`` also interrupts the turn.

        Args:
            request_id: The event's request id.
            decision: The user's answer.
        """
        if self._inner is not None:
            await self._inner.respond(request_id, decision)
            return
        routed = self._child_requests.pop(request_id, None)
        if routed is not None:
            child, child_request = routed
            await child.respond(child_request, decision)
            if decision is ApprovalDecision.CANCEL:
                await self.interrupt()
            return
        if request_id not in self._pending or not await self._answerable(request_id):
            return
        pending = self._pending.pop(request_id)
        if decision is ApprovalDecision.ACCEPT_FOR_SESSION:
            self._allowed.add(pending.allow_key)
        if decision is ApprovalDecision.CANCEL:
            await self._reply(pending.dialog_id, {"cancelled": True})
            await self.interrupt()
            return
        accepted = decision in (ApprovalDecision.ACCEPT, ApprovalDecision.ACCEPT_FOR_SESSION)
        await self._reply(pending.dialog_id, {"confirmed": accepted})

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Answer a ``UserInputRequested`` event (T3 ``piUiResponse``); no answer cancels the dialog.

        Args:
            request_id: The event's request id, also its question id.
            answers: The answers per question id; an option label maps back to its value.

        Returns:
            Whether the CLI got the answers.
        """
        if self._inner is not None:
            return await self._inner.respond_input(request_id, answers)
        routed = self._child_requests.pop(request_id, None)
        if routed is not None:
            child, child_request = routed
            return await child.respond_input(child_request, {child_request: answers.get(request_id) or []})
        if request_id not in self._questions or not await self._answerable(request_id):
            return False
        values = self._questions.pop(request_id)
        route = self._routes.pop(request_id, None)
        answer = next(iter(answers.get(request_id) or []), None)
        if answer is None:
            await self._reply(request_id, {"cancelled": True})
            return False
        value = values.get(answer, answer)
        # A typed rpiv answer picks the "Type something." line, then fills the extension's follow-up input.
        if route is not None and value.strip() and value not in route.option_lines:
            self._follow_ups.setdefault(route.follow_up_prefix, []).append(value)
            value = route.sentinel
        return await self._reply(request_id, {"value": value})

    async def steer(self, text: str) -> bool:
        """Send a message into the running turn (T3 ``streamingBehavior: "steer"``).

        Args:
            text: The user's message.

        Returns:
            Whether Pi took the message.
        """
        if self._inner is not None:
            return await self._inner.steer(text)
        if not self._in_turn or self._interrupting:
            return False
        try:
            await self._request({"type": "prompt", "message": text, "streamingBehavior": "steer"}, steer=True)
        except PiRpcError:
            return False
        return True

    async def _abort(self) -> None:
        """Clear Pi's queued messages, then abort the turn (T3 ``clearNativeQueue``, Stop)."""
        with contextlib.suppress(PiRpcError):
            await self._request({"type": "clear_queue"}, _STATE_TIMEOUT_SECONDS)
        with contextlib.suppress(PiRpcError):
            await self._request({"type": "abort"})

    async def interrupt(self) -> None:
        """Stop the current turn and its subagents with ``clear_queue`` and ``abort``."""
        if self._inner is not None:
            await self._inner.interrupt()
            return
        self._interrupting = True
        for child in list(self._children.values()):
            await child.interrupt()
        if self._in_turn:
            await self._abort()

    async def stop_subagent(self, call_id: str) -> Literal["cancelled", "completed"]:
        """Stop one subagent; the parent's turn goes on and gets a stopped report.

        Args:
            call_id: The ``skynet_subagent`` tool call.

        Returns:
            ``cancelled`` for a subagent that runs or has not started yet; ``completed`` for one
            that ended, whose report may still be on its way to the parent.
        """
        if self._inner is not None:
            return await self._inner.stop_subagent(call_id)
        child = self._children.get(call_id)
        if child is not None:
            self._stopped.add(call_id)
            await child.interrupt()
            return "cancelled"
        if call_id in self._subagent_calls:
            self._stopped.add(call_id)
            return "cancelled"
        return "completed"

    def _park(self) -> bool:
        """Keep Pi for the work that the turn left running, or for a turn that it began by itself.

        Returns:
            Whether it stays up.
        """
        config, proc, session_id = self._config, self._proc, self._session_file
        if config is None or config.on_background_end is None or not (self._work or self._late is not None):
            return False
        signed_out = self._sign_outs != kept_clis.login_count(PROVIDER_ID, self._account)
        # An unanswered dialog leaves Pi waiting for an answer that nobody can give.
        cut = not self._finished or bool(self._pending or self._questions or self._children)
        stays = config.keep_alive and config.launcher is None and not cut and not signed_out
        if proc is None or proc.returncode is not None or session_id is None or not stays:
            reason = kept_clis.LOST_SIGNED_OUT if signed_out else kept_clis.LOST_CLI_CLOSED
            # The chat itself ends the calls of a turn that did not come to its normal end.
            calls = [call for call in self._work.values() if self._finished or call in self._carried]
            self._work.clear()
            if calls:
                config.on_background_end([BackgroundEnded(call, "lost", reason) for call in calls])
            return False
        entry = _KeptPi(
            provider_id=PROVIDER_ID,
            account=self._account,
            proc=proc,
            loop=asyncio.get_running_loop(),
            key=_kept_key(config),
            open_tasks=set(self._work),
            task_calls=dict(self._work),
            on_background_end=config.on_background_end,
            on_wake=config.on_wake,
            session=self,
        )
        self._parked = self._kept = True
        entry.watcher = asyncio.create_task(self._watch(session_id, entry))
        entry.watcher.add_done_callback(log_failure)
        kept_clis.park(session_id, entry)
        return True

    async def _watch(self, session_id: str, entry: _KeptPi) -> None:
        """Report the ends of a kept Pi's work, and wake a turn when Pi begins one by itself.

        Args:
            session_id: The kept session.
            entry: The kept Pi.
        """
        while self._late is None:
            try:
                # Python 3.11's ``wait_for`` loses a cancel that comes together with an event.
                async with asyncio.timeout(_EXIT_POLL_SECONDS):
                    event = await self._events.get()
            except TimeoutError:
                # A command can hold stdout open after Pi died.
                if entry.proc.returncode is None:
                    continue
                break
            if event is _EOF:
                break
            if isinstance(event, BackgroundEnded):
                if entry.on_background_end is not None:
                    entry.on_background_end([event])
                entry.open_tasks &= self._work.keys()
                entry.task_calls = {task: call for task, call in entry.task_calls.items() if task in self._work}
                entry.reply_until = time.monotonic() + kept_clis.REPLY_SECONDS
                kept_clis.set_limit(session_id, entry)
        else:
            entry.woke, entry.watcher = True, None
            kept_clis.set_limit(session_id, entry)
            if entry.on_wake is not None:
                entry.wake = entry.on_wake()
            return
        entry.watcher = None
        kept_clis.lose(session_id, entry, kept_clis.LOST_CLI_CLOSED)

    async def close(self) -> None:
        """End the turn, and keep Pi only for work that still runs. Safe to call twice."""
        if self._inner is not None:
            await self._inner.close()
        elif not self._parked and not self._park():
            await self.shut()

    async def shut(self) -> None:
        """Kill Pi's and its subagents' process groups and remove the temporary folders. Safe to call twice."""
        for child in list(self._children.values()):
            await child.close()
        runs = list(self._subagent_runs)
        for run in runs:
            run.cancel()
        await asyncio.gather(*runs, return_exceptions=True)
        proc, self._proc = self._proc, None
        if proc is not None:
            await stop_cli(proc, _STOP_GRACE_SECONDS)
        tasks = [*self._tasks, *self._probes]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks = []
        folder, self._folder = self._folder, None
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)

    async def list_models(self, account_env: Mapping[str, str] | None = None) -> list[ProviderModel]:
        """Read Pi's models with ``get_available_models`` (T3 ``status.ts``).

        T3 runs this host ``--offline`` and ``--no-session``: a stop during Pi's
        catalog refresh would lose a renewed OAuth token.

        Args:
            account_env: The variables of the account, or ``None`` for the first one.

        Returns:
            ``default`` first, then ``<provider>/<id>`` models, or ``[]`` when the CLI is missing or fails.
        """
        models = [ProviderModel(DEFAULT_MODEL, "Pi default", _PI_EFFORTS, modes=_MODES)]
        seen: set[str] = set()
        try:
            with tempfile.TemporaryDirectory(prefix="skynet-pi-", ignore_cleanup_errors=True) as folder:
                try:
                    flags = cli_settings.launch_flags(PROVIDER_ID)
                    argv = [*flags, "--mode", "rpc", "--no-session", "--offline"]
                    await self._start(argv, Path(folder), {**_env(), **(account_env or {})})
                    data = await self._request({"type": "get_available_models"})
                    for row in data.get("models") or []:
                        slug = f"{row['provider']}/{row['id']}"
                        if slug not in seen:
                            seen.add(slug)
                            name = str(row.get("name") or slug)
                            models.append(ProviderModel(slug, name, pi_efforts(row), pi_fast(row), _MODES))
                finally:
                    # Windows removes no folder that a live process works in.
                    await self.close()
        except (PiRpcError, OSError, KeyError, TypeError, AttributeError):
            return []
        # Pi lists only models it has a sign-in or a key for (T3 ``ProviderRegistry.ts``).
        return models if seen else SignedOutModels(models)

    async def list_commands(self, folder: Path, account_env: Mapping[str, str] | None = None) -> list[CliCommand]:
        """Read Pi's commands for a folder on a host without a session file.

        Args:
            folder: The folder.
            account_env: The variables of the account, or ``None`` for the first one.

        Returns:
            The commands.
        """
        try:
            await self._start(["--mode", "rpc", "--no-session", "--offline"], folder, {**_env(), **(account_env or {})})
            await self._read_commands()
            return clean(self._command_rows())
        finally:
            await self.close()


class _PiFactory:
    """The ``pi`` provider module hooks."""

    provider_id = PROVIDER_ID
    label = "Pi"
    binary = "pi"
    capabilities = frozenset(
        {
            "attachments",
            "background_work",
            "effort",
            "fast_mode",
            "fork",
            "interrupt",
            "rollback",
            "steer",
            "stop_subagent",
            "user_input",
        }
    )

    def available(self) -> bool:
        """Return whether ``pi`` is on this host.

        Returns:
            Whether the binary was found.
        """
        return find_cli("pi") is not None

    async def list_models(self) -> list[ProviderModel]:
        """Return the models of Pi's first account from ``get_available_models``.

        Returns:
            The models, or ``[]``.
        """
        return await PiChatSession().list_models()

    async def list_account_models(self, account: str | None) -> list[ProviderModel]:
        """Return the models that the sign-in of one account gives.

        Args:
            account: The account, or ``None`` for the default.

        Returns:
            The models, or ``[]``.
        """
        env = await asyncio.to_thread(listing_env, PROVIDER_ID, account)
        return await PiChatSession().list_models(env)

    async def list_commands(self, env: Mapping[str, str]) -> list[CliCommand]:
        """Return the CLI's slash commands, read in an empty folder so that no code of a project runs.

        Args:
            env: The variables of the chat's account.

        Returns:
            The commands.
        """
        with tempfile.TemporaryDirectory(prefix="skynet-pi-", ignore_cleanup_errors=True) as empty:
            return await PiChatSession().list_commands(Path(empty), env)

    def create(self) -> PiChatSession:
        """Return a new session.

        Returns:
            The session.
        """
        return PiChatSession()


PROVIDER = _PiFactory()
