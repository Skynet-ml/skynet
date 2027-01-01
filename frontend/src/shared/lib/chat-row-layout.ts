/**
 * What a chat row of the sidebar shows next to its title, and what it shows on a second line.
 * The device keeps the user's layout as one short text. The title always shows, so it is no item.
 */

export const CHAT_ROW_ITEMS = [
  "project",
  "branch",
  "place",
  "time",
  "terminals",
  "subagents",
  "issues",
  "agent",
  "pull",
  "pin",
] as const;
export type ChatRowItem = (typeof CHAT_ROW_ITEMS)[number];
export const CHAT_ROW_PLACES = ["beside", "below", "hidden"] as const;
export type ChatRowPlace = (typeof CHAT_ROW_PLACES)[number];

/** The items in the order the row draws them. */
export type ChatRowLayout = ReadonlyArray<{ readonly id: ChatRowItem; readonly at: ChatRowPlace }>;

export const DEFAULT_CHAT_ROW_LAYOUT: ChatRowLayout = [
  { id: "project", at: "hidden" },
  { id: "branch", at: "hidden" },
  { id: "place", at: "hidden" },
  { id: "time", at: "hidden" },
  { id: "terminals", at: "hidden" },
  { id: "subagents", at: "hidden" },
  { id: "issues", at: "hidden" },
  { id: "agent", at: "hidden" },
  { id: "pull", at: "beside" },
  { id: "pin", at: "beside" },
];

/** Read the stored text. An unknown item is dropped, and an item that is missing takes its default place. */
export function parseChatRowLayout(stored: string): ChatRowLayout {
  const layout: Array<{ id: ChatRowItem; at: ChatRowPlace }> = [];
  for (const part of stored.split(",")) {
    const [name, place] = part.split(":");
    const id = CHAT_ROW_ITEMS.find((item) => item === name);
    const at = CHAT_ROW_PLACES.find((each) => each === place);
    if (id && at && !layout.some((item) => item.id === id)) layout.push({ id, at });
  }
  return [...layout, ...DEFAULT_CHAT_ROW_LAYOUT.filter(({ id }) => !layout.some((item) => item.id === id))];
}

const write = (layout: ChatRowLayout) => layout.map(({ id, at }) => `${id}:${at}`).join(",");

/** The text to store. The default is empty, so a later change of the default still reaches the user. */
export function storeChatRowLayout(layout: ChatRowLayout): string {
  const text = write(layout);
  return text === write(DEFAULT_CHAT_ROW_LAYOUT) ? "" : text;
}

/** Move one item before (-1) or after (1) its neighbour. At an end the layout stays the same. */
export function moveChatRowItem(layout: ChatRowLayout, id: ChatRowItem, by: -1 | 1): ChatRowLayout {
  const from = layout.findIndex((item) => item.id === id);
  const to = from + by;
  if (from < 0 || to < 0 || to >= layout.length) return layout;
  const next = [...layout];
  [next[from], next[to]] = [next[to]!, next[from]!];
  return next;
}
