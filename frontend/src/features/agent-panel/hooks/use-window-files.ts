import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { originalFormat } from "@/shared/ui/agent/file-originals";
import { fitImage, MAX_SOURCE_BYTES } from "@/shared/ui/agent/fit-image";
import { isUnsupportedImage, mediaKind } from "@/shared/ui/agent/media-attachments";
import { attachedFile } from "@/shared/ui/agent/pasted-text";

import { freeMediaUrl, localMediaUrl } from "../lib/chat-media";
import { idOf, isImage, windowFiles, type WindowFile } from "../lib/window-files";

const MB = 1024 * 1024;
/** T3's limits for one message, or for one answer to all questions of a form. */
const MAX_FILES = 100;
const MAX_IMAGE_MB = 10;
const MAX_IMAGES_MB = 80;
const MAX_FILE_MB = 2048;

const urlOf = (each: WindowFile) => ("media" in each ? each.media : each.original)?.url;
/** Skynet still checks the size of the image, so its message or answer must wait. */
export const isPreparing = (each: WindowFile) => "media" in each && each.media.status === "uploading";

function windowFile(file: File, group: string): WindowFile {
  const id = crypto.randomUUID();
  const { name } = file;
  const kind = isUnsupportedImage(file) ? null : mediaKind(file);
  if (kind) {
    return { file, group, media: { id, name, kind, url: localMediaUrl(file), ...(isImage(file) ? { status: "uploading" } : {}) } };
  }
  const card = attachedFile(name, `type: ${file.type || "unknown"}\nsize: ${file.size} bytes`);
  const format = originalFormat(name);
  if (!format) return { file, group, card };
  // The viewer shows a PDF in a frame without a sandbox, so its type is PDF whatever the file claims.
  const url = localMediaUrl(format === "pdf" ? new Blob([file], { type: "application/pdf" }) : file);
  return { file, group, card, original: { id, name, kind: "document", url, card: card.id } };
}

/** The files on a message or an answer to a chat of the engine. They stay in this window until it goes. */
export function useWindowFiles() {
  const [files, setFiles] = React.useState<readonly WindowFile[]>([]);
  const latest = React.useRef(files);
  const update = (next: readonly WindowFile[]) => {
    const urls = new Set(next.map(urlOf));
    for (const each of latest.current) {
      const url = urlOf(each);
      if (url && !urls.has(url)) freeMediaUrl(url);
      windowFiles.delete(idOf(each));
    }
    for (const each of next) windowFiles.set(idOf(each), each.file);
    latest.current = next;
    setFiles(next);
  };
  React.useEffect(
    () => () => {
      for (const each of latest.current) {
        const url = urlOf(each);
        if (url) freeMediaUrl(url);
        windowFiles.delete(idOf(each));
      }
      latest.current = [];
    },
    [],
  );
  const remove = (id: string) => update(latest.current.filter((each) => idOf(each) !== id));
  const imageBytes = (inScope: (group: string) => boolean) =>
    latest.current.reduce(
      (sum, each) => sum + (inScope(each.group) && isImage(each.file) && !(isPreparing(each) && each.file.size > MAX_IMAGE_MB * MB) ? each.file.size : 0),
      0,
    );

  const prepare = async (id: string, inScope: (group: string) => boolean) => {
    const source = latest.current.find((each) => idOf(each) === id)!.file;
    const fitted = await fitImage(source, MAX_IMAGE_MB * MB);
    const waiting = latest.current.find((each) => idOf(each) === id);
    // The user removed it, or the message is gone.
    if (!waiting || !("media" in waiting)) return;
    if ("problem" in fitted) {
      remove(id);
      toast.error(msg(`agent.media.image_${fitted.problem}`, { name: source.name }));
    } else if (source.size > MAX_IMAGE_MB * MB && imageBytes(inScope) + fitted.file.size > MAX_IMAGES_MB * MB) {
      remove(id);
      toast.error(msg("machine_handoff.there.images_too_large", { max: MAX_IMAGES_MB }));
    } else {
      const { status: _, ...shown } = waiting.media;
      if (fitted.file === source) {
        update(latest.current.map((each) => (each === waiting ? { ...waiting, media: shown } : each)));
        return;
      }
      const media = { ...shown, name: fitted.file.name, url: localMediaUrl(fitted.file) };
      update(latest.current.map((each) => (each === waiting ? { ...waiting, file: fitted.file, media } : each)));
    }
  };

  return {
    files,
    /** Adds files to `group`. The limits count all groups in the scope. */
    add: (picked: readonly File[], group = "", inScope: (group: string) => boolean = () => true) => {
      const added: WindowFile[] = [];
      const count = latest.current.filter((each) => inScope(each.group)).length;
      let images = imageBytes(inScope);
      const problems = new Set<string>();
      for (const file of picked) {
        const image = isImage(file);
        const large = image && file.size > MAX_IMAGE_MB * MB;
        if (file.size === 0) problems.add(msg("machine_handoff.there.file_empty", { name: file.name }));
        else if (image && file.size > MAX_SOURCE_BYTES) problems.add(msg("agent.media.image_too_large", { name: file.name }));
        else if (file.size > MAX_FILE_MB * MB)
          problems.add(msg("agent.composer.attach_too_large", { name: file.name, max_mb: MAX_FILE_MB }));
        else if (count + added.length >= MAX_FILES) problems.add(msg("agent.media.too_many", { max: MAX_FILES }));
        else if (image && !large && images + file.size > MAX_IMAGES_MB * MB)
          problems.add(msg("machine_handoff.there.images_too_large", { max: MAX_IMAGES_MB }));
        else {
          if (image && !large) images += file.size;
          added.push(windowFile(file, group));
        }
      }
      for (const problem of problems) toast.error(problem);
      if (added.length) update([...latest.current, ...added]);
      for (const each of added) if (isPreparing(each)) void prepare(idOf(each), inScope);
    },
    remove,
    /** Removes the files in the scope. */
    clear: (inScope: (group: string) => boolean = () => true) =>
      update(latest.current.filter((each) => !inScope(each.group))),
  };
}
