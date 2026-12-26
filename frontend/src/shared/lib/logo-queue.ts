// The browser opens few connections to one host, so a slow site's logo must not hold them all.
const MAX_LOADS = 3;
const waiting: Array<() => void> = [];
let loads = 0;

/** Run one logo's load when fewer than three others run. */
export async function queueLogo<T>(load: () => Promise<T>): Promise<T> {
  if (loads >= MAX_LOADS) await new Promise<void>((resolve) => waiting.push(resolve));
  else loads += 1;
  try {
    return await load();
  } finally {
    const next = waiting.shift();
    if (next) next();
    else loads -= 1;
  }
}
