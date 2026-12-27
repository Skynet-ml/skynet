/** The limits of one skill; the server checks the same numbers. */
export const SKILL_FILES_MAX = 200;
export const SKILL_MB_MAX = 5;

/** Files that Finder, archives, Git and Python leave in a folder; the server refuses them in any case. */
const LEFTOVERS = new Set([".ds_store", "__macosx", ".git", "__pycache__"]);

/** What the browser's file input gives for each file; the path is empty for a single file. */
type PickedFile = Pick<File, "name" | "size" | "webkitRelativePath">;

export type SkillUpload<T> =
  | { files: Array<{ path: string; file: T }> }
  | { refusal: "agent.skill.no_skill_file" }
  | { refusal: "agent.skill.too_many_files" | "agent.skill.too_large"; limit: number };

/** Name the files to send, or the reason why the server would refuse them, before the upload starts. */
export function skillUpload<T extends PickedFile>(picked: readonly T[]): SkillUpload<T> {
  const files = picked
    .map((file) => ({ path: file.webkitRelativePath || file.name, file }))
    .filter(({ path }) => !path.split("/").some((part) => LEFTOVERS.has(part.toLowerCase())));
  if (files.length === 0) return { refusal: "agent.skill.no_skill_file" };
  if (files.length > SKILL_FILES_MAX) {
    return { refusal: "agent.skill.too_many_files", limit: SKILL_FILES_MAX };
  }
  if (files.reduce((sum, { file }) => sum + file.size, 0) > SKILL_MB_MAX * 1024 * 1024) {
    return { refusal: "agent.skill.too_large", limit: SKILL_MB_MAX };
  }
  return { files };
}
