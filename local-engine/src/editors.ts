/** The editors of this computer that T3 found, and the one call that opens a folder or a file in one of them. */
import { isAbsolute, join } from "node:path";
import type { Context } from "./context.ts";
import { EDITORS, WS_METHODS, id } from "./t3.ts";
import { LocalChatError, type EditorsApi } from "./types.ts";

const invalid = (message: string) => new LocalChatError("invalid", message);

export function createEditors({ connection }: Pick<Context, "connection">): EditorsApi {
  return {
    async list() {
      const { availableEditors } = await connection.call(WS_METHODS.serverGetConfig, {});
      return EDITORS.filter(({ id: editor }) => availableEditors.includes(editor)).map(({ id: editor, label }) => ({ id: editor, name: label }));
    },

    async open({ folder, editor, file, line }) {
      const known = EDITORS.find((one) => one.id === editor);
      if (!known) throw invalid("T3 does not know this editor.");
      if (typeof folder !== "string" || !isAbsolute(folder)) throw invalid("The folder is not valid.");
      if (file !== undefined && (typeof file !== "string" || !file || file.includes("\0") || isAbsolute(file) || file.split(/[\\/]/).includes(".."))) throw invalid("The file is not inside the folder.");
      if (line !== undefined && (!Number.isInteger(line) || line < 1)) throw invalid("The line is not valid.");
      await connection.call(WS_METHODS.shellOpenInEditor, {
        cwd: file === undefined ? folder : join(folder, file),
        editor: known.id,
        // Without a position T3 reads one from the end of the path, and a file name can look like that.
        position: line === undefined ? {} : { line },
        projectRoot: id(folder),
        // Only show it: to open a program, a script or an app bundle (a folder on macOS) in the file manager starts it.
        ...(known.id === "file-manager" ? { reveal: true } : {}),
      });
    },
  };
}
