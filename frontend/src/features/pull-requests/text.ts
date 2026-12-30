import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";

type Name<Key> = Key extends `pull_requests.${infer Rest}` ? Rest : never;

/** A text of this feature, with or without values. */
export function text(name: Name<MessageKey>, values?: Record<string, string | number>): string {
  const key: MessageKey = `pull_requests.${name}`;
  return values ? formatMsg(key, values) : msg(key);
}
