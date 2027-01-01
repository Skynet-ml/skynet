/** Share of the tile that the longest side of every logo's artwork fills. */
const ARTWORK_SHARE = 0.7;

/** How to draw artwork: its scale, and its shift to the centre in percent of the tile. */
export type LogoFit = readonly [scale: number, x: number, y: number];

/** The fit of artwork that fills its box edge to edge. */
const EDGE_TO_EDGE: LogoFit = [ARTWORK_SHARE, 0, 0];

/**
 * Bundled marks that do not fill their box, by agent id or lab slug.
 *
 * The brands draw their marks with different margins, and some off centre, so
 * one scale for all makes some look larger than others. These values come from
 * the drawn pixels of each mark.
 */
const BUNDLED_FITS: Record<string, LogoFit> = {
  // Its artwork has its own tile, with the ghost already at the shared size.
  kiro: [1, 0, 0],
  "claude-code": [0.7, 0, -2.1],
  opencode: [0.84, 0, 0],
  "codebuddy-code": [0.73, -2.3, -3.4],
  gemini: [0.76, 0, 0],
  devin: [0.71, 0, 0],
  kilo: [0.73, 0, -2.1],
  kimi: [0.81, -5.8, 8.3],
  "kimi-code": [0.81, -5.8, 8.3],
  qoder: [0.7, 1.3, 0],
  "qwen-code": [0.76, 0, 0],
  openai: [0.7, 0, 0.4],
  anthropic: [0.7, 0, 1],
  google: [0.76, 0, 0],
  xai: [0.76, 0, 0],
  deepseek: [0.7, 0, 0.7],
  qwen: [0.76, 0, 0],
  groq: [0.84, 0, 0],
  xiaomi: [0.7, 0, -1.2],
  together: [0.7, 0, -2.9],
  fireworks: [0.7, 0, 4.2],
  cohere: [0.76, 0, 0],
  cerebras: [0.79, 1.7, 0],
  novita: [0.7, 0, 1.7],
  sambanova: [0.76, 0, 0],
  nebius: [0.7, 0, -0.6],
  nvidia: [0.76, -4.2, 0],
  stepfun: [0.7, 0, 1],
  amazon: [0.7, 0, -4.9],
  tencent: [0.73, -2.1, 0],
  reflection: [0.76, 0, 0],
  thinkingmachines: [0.88, 0, 0],
};

/** The fit of a bundled mark, by agent id or lab slug. */
export function bundledFit(id: string): LogoFit {
  return BUNDLED_FITS[id] ?? EDGE_TO_EDGE;
}

/** The CSS transform that applies a fit to artwork drawn at the full tile size. */
export function fitTransform([scale, x, y]: LogoFit): string {
  return `scale(${scale}) translate(${x}%, ${y}%)`;
}

/** Measure an image's drawn pixels, and fit them to the shared size. */
export async function measureFit(url: string): Promise<LogoFit> {
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    return fitPixels(image);
  } catch {
    // A logo that cannot be measured still shows, with its own margins.
    return EDGE_TO_EDGE;
  }
}

function fitPixels(image: HTMLImageElement): LogoFit {
  const side = 128;
  const canvas = document.createElement("canvas");
  canvas.width = side;
  canvas.height = side;
  const context = canvas.getContext("2d");
  const longest = Math.max(image.naturalWidth, image.naturalHeight);
  if (!context || !longest) return EDGE_TO_EDGE;
  const width = (image.naturalWidth / longest) * side;
  const height = (image.naturalHeight / longest) * side;
  context.drawImage(image, (side - width) / 2, (side - height) / 2, width, height);
  const { data } = context.getImageData(0, 0, side, side);
  let left = side;
  let top = side;
  let right = 0;
  let bottom = 0;
  for (let index = 0; index < side * side; index++) {
    // A faint edge pixel is antialiasing, not artwork.
    if ((data[index * 4 + 3] ?? 0) < 40) continue;
    const x = index % side;
    const y = Math.floor(index / side);
    left = Math.min(left, x);
    right = Math.max(right, x + 1);
    top = Math.min(top, y);
    bottom = Math.max(bottom, y + 1);
  }
  if (right <= left) return EDGE_TO_EDGE;
  const share = Math.max(right - left, bottom - top) / side;
  const shift = (start: number, end: number) => (0.5 - (start + end) / 2 / side) * 100;
  return [ARTWORK_SHARE / share, shift(left, right), shift(top, bottom)];
}
