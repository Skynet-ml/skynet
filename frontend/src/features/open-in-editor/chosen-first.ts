import type { EditorList } from "@/shared/lib/desktop-editors";

/** The installed editors with the user's last choice first. The others keep their order. */
export function chosenFirst({ editors, chosen }: EditorList): EditorList["editors"] {
  return [...editors].sort((a, b) => Number(b.id === chosen) - Number(a.id === chosen));
}
