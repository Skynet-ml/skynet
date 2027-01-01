/** Makes the message of the local chat engine from the request of the setup chat. */
import { EngineError, engineCall, type EngineTurnInput } from "@/features/local-engine";
import { isKnownEngineChat } from "@/features/local-engine/chats";
import { toEngineWorkspace } from "@/features/local-engine/files";
import { engineMsg, type ReplacedMessage } from "@/features/local-engine/turns";
import type { ChatSnapshot, ModelChoice, PermissionMode, Workspace } from "@/features/local-engine/types";
import { engineAccountId, engineModelChoice, hostCliProvider, loadAccounts, turnAccount } from "@/features/local-runtime";
import { sourceOf } from "@/features/snap-shot/sources";
import { msg } from "@/shared/lib/messages";
import { fitImage } from "@/shared/ui/agent/fit-image";
import { fetchChatMedia, knownMedia } from "./chat-media";
import type { RawWorkspace } from "./chat-workspace";
import type { GeneralistAgentRequest } from "./stream";
import type { ChatMode } from "./types";

export const PERMISSION_MODES: Readonly<Record<ChatMode, PermissionMode>> = {
  supervised: "approval-required",
  auto_accept_edits: "auto-accept-edits",
  auto: "auto",
  full_access: "full-access",
};
const MAX_TITLE = 80;
const BASE64_STEP = 0x8000;
/** T3's limit for one image. */
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;

export interface EngineTurn {
  readonly input: EngineTurnInput;
  /** The message starts the chat. */
  readonly isNew: boolean;
  readonly replaced: ReplacedMessage | null;
  /** A chat from before the engine, which the engine gets with this message. */
  readonly moves: boolean;
}

function firstTitle(text: string): string {
  const line = text.split(/\s+/).filter(Boolean).join(" ");
  return line.length <= MAX_TITLE ? line : `${line.slice(0, MAX_TITLE - 1)}…`;
}

async function base64(blob: Blob): Promise<string> {
  const bytes = new Uint8Array(await blob.arrayBuffer());
  let binary = "";
  for (let at = 0; at < bytes.length; at += BASE64_STEP) binary += String.fromCharCode(...bytes.subarray(at, at + BASE64_STEP));
  return btoa(binary);
}

/** A PNG or a JPEG with at most 2000 pixels on a side: a CLI refuses a chat with many larger ones. */
async function smallImage(stored: Blob): Promise<Blob> {
  const type = stored.type.split(";")[0]!;
  if (type !== "image/png" && type !== "image/jpeg") return stored;
  const fitted = await fitImage(new File([stored], "", { type }), MAX_IMAGE_BYTES);
  return "file" in fitted ? fitted.file : stored;
}

/** The stored files as the engine takes them. */
export function engineFiles(ids: readonly string[]): Promise<NonNullable<EngineTurnInput["attachments"]>> {
  return Promise.all(
    ids.map(async (id) => {
      const blob = await smallImage(await fetchChatMedia(id));
      const mimeType = blob.type.split(";")[0] || "application/octet-stream";
      const name = knownMedia(id)?.name;
      const source = sourceOf(name);
      return {
        name: name ?? `file.${mimeType.split("/")[1]}`,
        mimeType,
        data: await base64(blob),
        ...(source ? { source } : {}),
      };
    }),
  );
}

/** The model of the chat in the engine; null for a chat that the engine does not have yet. */
async function currentModel(chatId: string): Promise<ModelChoice | null> {
  try {
    return (await engineCall<ChatSnapshot>("threads", "get", chatId)).chat.model;
  } catch (error) {
    if (error instanceof EngineError && error.code === "not_found") return null;
    throw error;
  }
}

/** Skynet's id of an engine account; null when it is an account of another CLI. */
export function accountOf(provider: string, engineAccount: string): string | null {
  const first = engineAccountId(provider);
  if (engineAccount === first) return "first";
  const start = engineAccountId(provider, "x").slice(0, -1);
  return engineAccount.startsWith(start) ? engineAccount.slice(start.length) : null;
}

/** The CLI, account, model and options of a turn: the user's pick, then the chat's account, then the default one. */
async function turnModel(req: GeneralistAgentRequest): Promise<ModelChoice> {
  const { model, conversation_id: chatId } = req;
  const provider = hostCliProvider(model);
  if (!model || !provider) {
    const current = !model && chatId ? await currentModel(chatId) : null;
    if (current) return current;
    throw new EngineError("invalid", engineMsg("local_engine.turn.cli_model_only"));
  }
  let account = req.cli_account ?? null;
  if (!account && chatId) {
    const current = await currentModel(chatId);
    account = current && accountOf(provider, current.account);
  }
  account ??= turnAccount((await loadAccounts(chatId ?? null)).data, model, {});
  if (account === null) throw new EngineError("invalid", msg("cli_accounts.unknown"));
  return engineModelChoice(model, {
    account,
    effort: req.reasoning_effort ?? null,
    options: req.model_options ?? {},
  });
}

/** Where a new chat works. The engine keeps the place of a chat, so a later message sends none. */
function place(workspace: RawWorkspace | undefined): { folder: string; workspace?: Workspace } {
  if (!workspace?.repo_path || workspace.repo_provider !== "local") return { folder: "" };
  return {
    folder: workspace.repo_path,
    workspace: toEngineWorkspace({
      envMode: workspace.env_mode ?? undefined,
      worktreePath: workspace.worktree_path ?? undefined,
      worktreeBranch: workspace.worktree_branch ?? undefined,
      worktreeBase: workspace.worktree_base ?? workspace.repo_branch ?? undefined,
      worktreeFromOrigin: workspace.worktree_from_origin ?? undefined,
      worktreeRepositories: workspace.worktree_repositories ?? undefined,
    }),
  };
}

/** The remote repository of a new chat. */
function remote(workspace: RawWorkspace | undefined): Pick<EngineTurnInput, "repository"> {
  if (!workspace?.repository || workspace.repo_provider === "local") return {};
  const { repo_provider, repository, repo_branch } = workspace;
  return { repository: { repo_provider, repository, repo_branch: repo_branch ?? null } };
}

export async function engineTurn(req: GeneralistAgentRequest): Promise<EngineTurn> {
  const chatId = req.conversation_id || null;
  const [model, attachments] = await Promise.all([turnModel(req), engineFiles(req.media_ids ?? [])]);
  const moves = chatId !== null && !isKnownEngineChat(chatId) && (await currentModel(chatId)) === null;
  const edited = req.edit_user_text;
  return {
    isNew: !chatId,
    moves,
    replaced:
      chatId && (edited !== undefined || req.regenerate)
        ? { text: edited ?? null, occurrence: req.edit_user_occurrence ?? 0, ...(req.shown_user ? { shown: req.shown_user } : {}) }
        : null,
    input: {
      chatId: chatId ?? crypto.randomUUID(),
      messageId: req.steer_key ?? crypto.randomUUID(),
      text: req.user_message,
      model,
      permissionMode: PERMISSION_MODES[req.trust_mode],
      interactionMode: req.interaction_mode ?? "default",
      ...(chatId ? { folder: "" } : { ...place(req.workspace), ...remote(req.workspace) }),
      wizardState: req.wizard_state,
      locale: req.locale,
      timezone: req.timezone,
      title: firstTitle(req.user_message),
      ...(attachments.length ? { attachments } : {}),
      ...(req.mcp_servers && (!chatId || moves) ? { mcpServers: req.mcp_servers } : {}),
    },
  };
}
