// The sessions that the CLIs already have for a folder, and the chats made from them.

import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";

export interface CliSession {
  /** The CLI's id, such as `codex-cli` or `acp:cursor`. */
  provider: string;
  account: string;
  id: string;
  title: string;
  updated_at: string;
  message_count: number;
  /** The CLI can delete the session. */
  can_delete?: boolean;
}

/** The CLIs and their files are on this computer, so its own backend answers, never the web account's. */
const url = (path: string) => `${getRuntimeEnv().apiUrl}/local/cli-sessions${path}`;

async function answer<T>(response: Response): Promise<T> {
  if (!response.ok) throw new Error(`CLI sessions: ${response.status}`);
  return (await response.json()) as T;
}

/**
 * List the sessions of a folder that are not chats yet, newest first. An ACP CLI starts to give
 * its sessions, so only a call with its id as `provider` lists them. `wholeFolderOnly`: the chat
 * engine runs in WSL, where Claude Code, Codex and Pi give all sessions of a folder or none.
 */
export async function listCliSessions(
  folder: string,
  signal: AbortSignal,
  provider?: string,
): Promise<{ sessions: CliSession[]; wholeFolderOnly: boolean }> {
  const query = new URLSearchParams({ path: folder, ...(provider && { provider }) });
  const response = await fetchWithAuthRetry(url(`?${query}`), { signal });
  const found = await answer<{ sessions: CliSession[]; whole_folder_only?: boolean }>(response);
  return { sessions: found.sessions, wholeFolderOnly: found.whole_folder_only === true };
}

/** Make a chat from each session. Returns the ids of the new chats; a session that is gone gives none. */
export async function importCliSessions(
  folder: string,
  sessions: readonly CliSession[],
): Promise<string[]> {
  const response = await fetchWithAuthRetry(url("/import"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      path: folder,
      sessions: sessions.map(({ provider, account, id }) => ({ provider, account, id })),
    }),
  });
  return (await answer<{ imported: string[] }>(response)).imported;
}

/** Delete a session in the CLI's own list. Nobody can get it back. */
export async function deleteCliSession(
  folder: string,
  { provider, account, id }: CliSession,
): Promise<void> {
  const response = await fetchWithAuthRetry(url("/delete"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: folder, session: { provider, account, id } }),
  });
  await answer<{ deleted: boolean }>(response);
}
