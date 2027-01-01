import type { GuestLink } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";

/** The engine keeps an ended link on its chat until the user clears it. */
export const guestLinkEnded = ({ expiresAt }: GuestLink) => Date.parse(expiresAt) <= Date.now();

/** Who follows the chat through the link. */
export function guestLinkText(link: GuestLink): string {
  if (guestLinkEnded(link)) return msg("guest_link.expired");
  return link.guestName ? msg("guest_link.joined", { name: link.guestName }) : msg("guest_link.nobody");
}
