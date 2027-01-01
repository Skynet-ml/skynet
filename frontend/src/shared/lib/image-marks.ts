/*
 * The marks a user draws over an attached image. All positions are in pixels of the
 * original image, so the screen and the saved file show the same marks.
 */

export interface Point {
  x: number;
  y: number;
}

export interface Size {
  width: number;
  height: number;
}

export type Mark =
  | { id: number; kind: "draw" | "arrow"; color: string; width: number; path: string; points: Point[] }
  | { id: number; kind: "text"; color: string; size: number; text: string; at: Point };

export const LABEL_FONT = "system-ui, sans-serif";
export const LABEL_WEIGHT = 600;

/** The line around a label keeps it readable on any picture. */
export const labelOutline = (color: string) =>
  color.toLowerCase() === "#ffffff" ? "rgba(0,0,0,0.6)" : "rgba(255,255,255,0.85)";
export const labelOutlineWidth = (size: number) => size / 7;

export const labelDirection = (text: string): "rtl" | "ltr" =>
  /^[^A-Za-z\u0590-\u08ff]*[\u0590-\u08ff]/.test(text) ? "rtl" : "ltr";

/** A freehand line through the points; one point draws a dot. */
export function strokePath(points: readonly Point[]): string {
  const [first, ...rest] = points;
  if (!first) return "";
  if (!rest.length) return `M ${first.x} ${first.y} l 0.01 0`;
  return `M ${first.x} ${first.y} ${rest.map((p) => `L ${p.x} ${p.y}`).join(" ")}`;
}

/** An arrow from one point to another, or null when it is too short to see. */
export function arrowPath(from: Point, to: Point, width: number): string | null {
  const length = Math.hypot(to.x - from.x, to.y - from.y);
  if (length < width) return null;
  const angle = Math.atan2(to.y - from.y, to.x - from.x);
  const head = Math.min(width * 4.5, length * 0.65);
  const side = (turn: number) =>
    `${to.x - head * Math.cos(angle + turn)} ${to.y - head * Math.sin(angle + turn)}`;
  return `M ${from.x} ${from.y} L ${to.x} ${to.y} M ${side(-Math.PI / 7)} L ${to.x} ${to.y} L ${side(Math.PI / 7)}`;
}

/** The distance from a point to the line between two points. */
function distance(p: Point, a: Point, b: Point): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const square = dx * dx + dy * dy;
  const t = square ? Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / square)) : 0;
  return Math.hypot(p.x - a.x - t * dx, p.y - a.y - t * dy);
}

/** The newest mark under a point, or null. */
export function markAt(marks: readonly Mark[], point: Point): Mark | null {
  const hit = (mark: Mark) => {
    if (mark.kind === "text") {
      const width = mark.text.length * mark.size * 0.6;
      return (
        point.x >= mark.at.x - mark.size / 2 &&
        point.x <= mark.at.x + width &&
        Math.abs(point.y - mark.at.y) <= mark.size
      );
    }
    return mark.points.some(
      (p, i) => distance(point, mark.points[i - 1] ?? p, p) <= mark.width * 2,
    );
  };
  return marks.findLast(hit) ?? null;
}

/** The type and the name of the saved file. A picture that is not JPEG or WebP becomes PNG. */
export function markedFile(name: string): { name: string; type: string } {
  const ext = /\.([a-z0-9]+)$/i.exec(name)?.[1]?.toLowerCase();
  if (ext === "jpg" || ext === "jpeg") return { name, type: "image/jpeg" };
  if (ext === "webp") return { name, type: "image/webp" };
  return { name: `${ext ? name.slice(0, -ext.length - 1) : name}.png`, type: "image/png" };
}

/** The picture with its marks as one file, or null when the browser cannot make it. */
export async function flattenMarks(
  image: HTMLImageElement,
  marks: readonly Mark[],
  name: string,
  colorSpace: PredefinedColorSpace,
): Promise<File | null> {
  const canvas = document.createElement("canvas");
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const context = canvas.getContext("2d", { colorSpace });
  if (!context) return null;
  context.drawImage(image, 0, 0);
  context.lineCap = "round";
  context.lineJoin = "round";
  for (const mark of marks) {
    if (mark.kind === "text") {
      context.font = `${LABEL_WEIGHT} ${mark.size}px ${LABEL_FONT}`;
      context.direction = labelDirection(mark.text);
      context.textAlign = "left";
      context.textBaseline = "middle";
      context.lineWidth = labelOutlineWidth(mark.size);
      context.strokeStyle = labelOutline(mark.color);
      context.fillStyle = mark.color;
      context.strokeText(mark.text, mark.at.x, mark.at.y);
      context.fillText(mark.text, mark.at.x, mark.at.y);
    } else {
      context.strokeStyle = mark.color;
      context.lineWidth = mark.width;
      context.stroke(new Path2D(mark.path));
    }
  }
  const out = markedFile(name);
  const blob = await new Promise<Blob | null>((done) => canvas.toBlob(done, out.type, 0.92));
  // A browser that cannot write a type gives PNG, and the server checks the bytes.
  if (!blob || blob.type !== out.type) return null;
  return new File([blob], out.name, { type: out.type });
}
