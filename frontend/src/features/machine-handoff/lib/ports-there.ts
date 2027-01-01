import { EngineError, engineCall } from "@/features/local-engine";
import { openAddress } from "@/shared/lib/in-app-links";
import { msg } from "@/shared/lib/messages";

const REASONS = ["offline", "not_linked", "gone", "old_app", "tunnel_off", "no_port"] as const;
const LOCAL_HOSTS = ["localhost", "127.0.0.1", "0.0.0.0", "[::1]"];

/** Why a port of another computer did not open here, and what helps. */
export function portProblemText(error: unknown, name: string, port: number): string {
  if (error instanceof EngineError && error.reason === "needs_full_access")
    return msg("computer_links.chats.problem.needs_full_access");
  const reason = REASONS.find((known) => error instanceof EngineError && error.reason === known) ?? "port_failed";
  return msg(`machine_handoff.there.${reason}`, { name, port });
}

/** The address of a page that the computer of the chat serves to itself. Null: the link goes somewhere else. */
export function pageThere(href: string): URL | null {
  if (!URL.canParse(href)) return null;
  const url = new URL(href);
  return /^https?:$/.test(url.protocol) && LOCAL_HOSTS.includes(url.hostname) ? url : null;
}

export const portOf = (url: URL) => Number(url.port || (url.protocol === "https:" ? 443 : 80));

/** Brings the port of the page to this computer and opens the same page here. */
export async function openPageThere(chatId: string, url: URL): Promise<void> {
  const { localPort } = await engineCall<{ localPort: number }>("movedChat", "openPort", chatId, portOf(url));
  openAddress(`${url.protocol}//localhost:${localPort}${url.pathname}${url.search}${url.hash}`);
}
