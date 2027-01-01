import { constants } from "node:fs";
import { access, copyFile } from "node:fs/promises";
import { basename, extname, join } from "node:path";

const MAX_NAMES = 100;

/**
 * Copy a finished download into the user's downloads folder. It never replaces a file there.
 *
 * Args:
 *   directory: The user's downloads folder.
 *   source: The file that the browser saved for the agent.
 *   name: The name that the page gave the file.
 *
 * Returns:
 *   The path of the copy, or null when every name is in use.
 */
export async function copyToDownloads(directory: string, source: string, name: string): Promise<string | null> {
  const extension = extname(name);
  const stem = basename(name, extension) || "download";
  for (let turn = 0; turn < MAX_NAMES; turn += 1) {
    const target = join(directory, turn === 0 ? `${stem}${extension}` : `${stem} (${turn})${extension}`);
    const taken = await access(target).then(() => true, () => false);
    if (taken) continue;
    try {
      await copyFile(source, target, constants.COPYFILE_EXCL);
      return target;
    } catch (err) {
      // Another program can take the name after the check.
      if ((err as NodeJS.ErrnoException).code !== "EEXIST") throw err;
    }
  }
  return null;
}
