export interface ShareCard {
  heading: string;
  title: string;
  stats: Array<{ value: string; label: string }>;
  rtl: boolean;
}

const WIDTH = 1200;
const HEIGHT = 630;
const EDGE = 80;

/** Draw the year card as a PNG in the colors of the page. */
export async function drawShareCard(card: ShareCard): Promise<Blob> {
  const canvas = document.createElement("canvas");
  canvas.width = WIDTH;
  canvas.height = HEIGHT;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("No canvas");
  const page = getComputedStyle(document.body);
  const color = (name: string) => page.getPropertyValue(name).trim();
  const write = (text: string, x: number, y: number, size: number, fill: string, weight = 500) => {
    ctx.font = `${weight} ${size}px ${page.fontFamily}`;
    ctx.fillStyle = fill;
    ctx.fillText(text, x, y, WIDTH / 2 - EDGE);
  };
  const ink = color("--foreground");
  const quiet = color("--muted-foreground");
  ctx.fillStyle = color("--background");
  ctx.fillRect(0, 0, WIDTH, HEIGHT);
  ctx.direction = card.rtl ? "rtl" : "ltr";
  ctx.textAlign = "start";
  const start = card.rtl ? WIDTH - EDGE : EDGE;
  const half = ((WIDTH - 2 * EDGE) / 2) * (card.rtl ? -1 : 1);
  write(card.heading, start, 120, 32, quiet);
  write(card.title, start, 200, 64, color("--primary"), 700);
  card.stats.forEach(({ value, label }, i) => {
    const x = start + (i % 2) * half;
    const y = 350 + Math.floor(i / 2) * 150;
    write(value, x, y, 64, ink, 700);
    write(label, x, y + 44, 28, quiet);
  });
  return new Promise((resolve, reject) =>
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("No picture"))), "image/png"),
  );
}
