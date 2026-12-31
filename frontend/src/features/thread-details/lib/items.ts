/** The parts of the Details tab: which ones show, and in which order. */

const DEFAULTS = {
  workspace: true,
  openIn: true,
  actions: true,
  branch: true,
  gitActions: false,
  repositories: true,
  changes: true,
  servers: true,
  automations: true,
  lineage: true,
  sideChats: true,
  tasks: false,
  usage: false,
  context: false,
  machine: false,
} as const;

export type DetailsItemId = keyof typeof DEFAULTS;

export interface DetailsItem {
  readonly id: DetailsItemId;
  readonly shown: boolean;
}

const IDS = Object.keys(DEFAULTS) as readonly DetailsItemId[];

export const DEFAULT_ITEMS: readonly DetailsItem[] = IDS.map((id) => ({ id, shown: DEFAULTS[id] }));

/**
 * Read the stored list, such as `branch,-usage`: a minus hides the item.
 *
 * A later version can add an item, so an item that the list does not name takes its default place and state.
 */
export function parseItems(stored: string): readonly DetailsItem[] {
  const items: DetailsItem[] = [];
  for (const part of stored.split(",")) {
    const id = IDS.find((each) => each === part.replace(/^-/, ""));
    if (id && !items.some((item) => item.id === id)) items.push({ id, shown: !part.startsWith("-") });
  }
  if (!items.length) return DEFAULT_ITEMS;
  DEFAULT_ITEMS.forEach((item, index) => {
    if (items.some(({ id }) => id === item.id)) return;
    const before = items.findIndex(({ id }) => id === IDS[index - 1]);
    items.splice(before + 1, 0, item);
  });
  return items;
}

/** The text to store, empty for the default list. */
export function formatItems(items: readonly DetailsItem[]): string {
  const text = (list: readonly DetailsItem[]) => list.map(({ id, shown }) => (shown ? id : `-${id}`)).join(",");
  return text(items) === text(DEFAULT_ITEMS) ? "" : text(items);
}

export function showItem(items: readonly DetailsItem[], id: DetailsItemId, shown: boolean): readonly DetailsItem[] {
  return items.map((item) => (item.id === id ? { id, shown } : item));
}

/** Move an item one place up (-1) or down (1). An item at the end of the list stays. */
export function moveItem(items: readonly DetailsItem[], id: DetailsItemId, by: -1 | 1): readonly DetailsItem[] {
  const from = items.findIndex((item) => item.id === id);
  const to = from + by;
  if (from < 0 || to < 0 || to >= items.length) return items;
  const next = [...items];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}
