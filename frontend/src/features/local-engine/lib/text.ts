/** Texts of the engine's screens: one call for texts with and without values. */
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";

export function engineMsg(key: MessageKey, params?: Record<string, string | number>): string {
  return params ? formatMsg(key, params) : msg(key);
}
