/** The first start's import: the project folders that hold old chats of the user's CLIs. The rules are T3 Code's. */
import { engineCall } from "@/features/local-engine";
import type { ImportApi } from "@/features/local-engine/types";

type ScanEntry = Awaited<ReturnType<ImportApi["scan"]>>[number];
type ImportResult = Awaited<ReturnType<ImportApi["import"]>>[number];
export type ProjectCandidate = ScanEntry & { readonly chats: number };

const RECENT_MS = 30 * 24 * 60 * 60 * 1000;
const MIN_CHATS = 3;

/** The CLI ids that the app has logos and names for, by the name of the engine's driver. */
const CLI_BY_DRIVER: Readonly<Record<string, string>> = {
  claudeAgent: "claude-code",
  codex: "codex-cli",
  pi: "pi",
};

/** The CLIs whose chats a folder holds. */
export function projectClis(driver: string): string[] {
  return driver.split(", ").flatMap((name) => CLI_BY_DRIVER[name] ?? []);
}

/** The folders to offer: repositories first, then the newest. A folder that is a project already is left out. */
export function projectsToOffer(entries: readonly ScanEntry[]): ProjectCandidate[] {
  return entries
    .filter((entry): entry is ProjectCandidate => entry.chats !== undefined && !entry.known && !entry.error)
    .sort((a, b) => Number(b.git) - Number(a.git) || b.updatedAt.localeCompare(a.updatedAt));
}

/** Whether a folder starts ticked: a repository with a few chats and work in the last 30 days. */
export function startsPicked(project: ProjectCandidate, now = Date.now()): boolean {
  const last = Date.parse(project.updatedAt);
  return !!project.git && project.chats >= MIN_CHATS && last >= now - RECENT_MS && last <= now;
}

/** A folder's own name and the path above it. */
export function splitProjectPath(path: string): { name: string; parent: string } {
  const trimmed = path.replace(/[\\/]+$/, "");
  const cut = Math.max(trimmed.lastIndexOf("/"), trimmed.lastIndexOf("\\")) + 1;
  return trimmed ? { name: trimmed.slice(cut), parent: trimmed.slice(0, cut) } : { name: path, parent: "" };
}

/** Reads the folders to offer from the engine, or from a linked computer. */
export async function scanProjects(environmentId?: string): Promise<ProjectCandidate[]> {
  return projectsToOffer(
    environmentId === undefined
      ? await engineCall<ScanEntry[]>("import", "scan")
      : await engineCall<ScanEntry[]>("linkedImport", "scan", environmentId),
  );
}

/** Imports one folder of the last scan. Gives the number of new chats; 0 when none of them came in. */
export async function importProject(id: string, environmentId?: string): Promise<number> {
  const results =
    environmentId === undefined
      ? await engineCall<ImportResult[]>("import", "import", [id])
      : await engineCall<ImportResult[]>("linkedImport", "import", environmentId, [id]);
  return results.filter((result) => result.chatId !== null).length;
}
