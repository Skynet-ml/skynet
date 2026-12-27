/**
 * The face over the text of the offline page: a sheet of paper with a folded corner that is
 * sad without a connection and glad when it is back. No framework, as in `pixel-font.ts`.
 */

import { wholePixels } from "./pixel-font";

const PAGE = [
  "##########     ",
  "#        ##    ",
  "#        # #   ",
  "#        #  #  ",
  "#        #   # ",
  "#        ######",
  "#             #",
  "#             #",
  "#             #",
  "#             #",
  "#             #",
  "#             #",
  "#             #",
  "#             #",
  "#             #",
  "###############",
];
const EYES = "M4 7h1v2h-1zM10 7h1v2h-1z";
const SHUT = "M4 8h1v1h-1zM10 8h1v1h-1z";
const SAD = "M5 11h5v1h-5zM4 12h1v1h-1zM10 12h1v1h-1z";
const GLAD = "M4 11h1v1h-1zM10 11h1v1h-1zM5 12h5v1h-5z";

const BLINK_EVERY_MS = 5200;
const BLINK_MS = 140;

/** Draw the face in an SVG with one path. It blinks now and then. Returns the way to stop. */
export function showFace(svg: SVGSVGElement, glad = false): () => void {
  const page = PAGE.flatMap((row, y) =>
    Array.from(row.matchAll(/#+/g), (hit) => `M${hit.index} ${y}h${hit[0].length}v1h-${hit[0].length}z`),
  ).join("");
  const draw = (eyes: string) => svg.firstElementChild?.setAttribute("d", page + eyes + (glad ? GLAD : SAD));
  const lay = () => {
    const pixel = wholePixels(3);
    svg.setAttribute("width", String(PAGE[0]!.length * pixel));
    svg.setAttribute("height", String(PAGE.length * pixel));
  };
  svg.setAttribute("viewBox", `0 0 ${PAGE[0]!.length} ${PAGE.length}`);
  lay();
  draw(EYES);
  // A move to another screen changes the size of a pixel.
  window.addEventListener("resize", lay);
  let open: ReturnType<typeof setTimeout>;
  const blink = setInterval(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    draw(SHUT);
    open = setTimeout(() => draw(EYES), BLINK_MS);
  }, BLINK_EVERY_MS);
  return () => {
    window.removeEventListener("resize", lay);
    clearInterval(blink);
    clearTimeout(open);
  };
}
