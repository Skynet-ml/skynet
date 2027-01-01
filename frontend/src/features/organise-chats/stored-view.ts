import { DEFAULT_LIST_VIEW, type ListView } from "./types";

const VIEW_KEY = "app.sidebar.chats.organised_view";
const GROUP_BYS = ["order", "need", "date", "folder", "environment", "none"];
const SORTS = ["manual", "updatedAt", "createdAt", "name"];

/** The stored view, or the default when none is stored or it is not valid. */
export function readListView(): ListView {
  try {
    const raw = JSON.parse(window.localStorage.getItem(VIEW_KEY) ?? "null") as Partial<ListView> | null;
    if (!raw || !GROUP_BYS.includes(raw.groupBy!) || !SORTS.includes(raw.sort!)) return DEFAULT_LIST_VIEW;
    return { groupBy: raw.groupBy!, sort: raw.sort!, direction: raw.direction === "asc" ? "asc" : "desc" };
  } catch {
    return DEFAULT_LIST_VIEW;
  }
}

export function writeListView(view: ListView): void {
  try {
    window.localStorage.setItem(VIEW_KEY, JSON.stringify(view));
  } catch {
    // A full or blocked storage keeps the view for this visit only.
  }
}
