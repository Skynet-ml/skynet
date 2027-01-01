/** Environment files can hold secrets, so their lines never leave the engine. Skynet's own changes answer has the same rule. */

export const isPrivate = (path: string): boolean => path.split("/").some((part) => part.toLowerCase().startsWith(".env"));

/** Git writes both paths of a file with a prefix, so a private part always comes after a slash. It never quotes a letter or a dot. */
const PRIVATE_HEADER = /^diff --git .*\/\.env/i;

/** The patch without the text of each environment file. The lines stay as empty ones, so their count stays right. */
export function withoutPrivateLines(patch: string): string {
  if (!/\/\.env/i.test(patch)) return patch;
  let isSecret = false;
  let inText = false;
  return patch
    .split("\n")
    .map((line) => {
      if (line.startsWith("diff --git ")) {
        isSecret = PRIVATE_HEADER.test(line);
        inText = false;
        return line;
      }
      if (!isSecret) return line;
      // Git can write a line of the file after the numbers of a hunk.
      const numbers = /^@@[-+,\d ]*(?:@@)?/.exec(line);
      if (numbers || line === "GIT binary patch") inText = true;
      return numbers ? numbers[0] : inText && line !== "GIT binary patch" ? line.slice(0, 1) : line;
    })
    .join("\n");
}
