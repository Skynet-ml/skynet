/** Draws the pictures of a page one at a time. A newer picture replaces one that still waits. */
export function createPagePainter({
  canvas,
  onDone,
  onDrawn,
}: {
  canvas: () => HTMLCanvasElement | null;
  /** The picture is drawn or dropped, so the next one can come. */
  onDone: (id: number) => void;
  onDrawn: () => void;
}): { paint: (frame: { id: number; data: string }) => void; close: () => void } {
  let next: { id: number; data: string } | null = null;
  let busy = false;
  let closed = false;

  const draw = async (data: string) => {
    const bytes = Uint8Array.from(atob(data), (letter) => letter.charCodeAt(0));
    const picture = await createImageBitmap(new Blob([bytes], { type: "image/jpeg" }));
    const target = canvas();
    const context = closed ? null : target?.getContext("2d");
    if (target && context) {
      if (target.width !== picture.width) target.width = picture.width;
      if (target.height !== picture.height) target.height = picture.height;
      context.drawImage(picture, 0, 0);
      onDrawn();
    }
    picture.close();
  };
  const run = async () => {
    busy = true;
    while (next && !closed) {
      const { id, data } = next;
      next = null;
      // A broken picture must not stop the next one.
      if (data) await draw(data).catch(() => {});
      if (!closed) onDone(id);
    }
    busy = false;
  };

  return {
    paint(frame) {
      if (next) onDone(next.id);
      next = frame;
      if (!busy) void run();
    },
    close() {
      closed = true;
      next = null;
    },
  };
}
