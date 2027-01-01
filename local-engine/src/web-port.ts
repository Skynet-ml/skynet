/**
 * Where Skynet's web screens are for other devices: beside T3's own port, by a fixed rule.
 * The page of a pairing link runs on T3's port and finds the screens with the same rule, so the link stays T3's own.
 */
const DISTANCE = 100;
const LAST = 65_535;

export const webPortOf = (port: number): number => (port + DISTANCE <= LAST ? port + DISTANCE : port - DISTANCE);

/** The address of the web screens for a page on T3's port. */
export function webOriginOf(page: URL): string {
  const url = new URL(page.origin);
  url.port = String(webPortOf(Number(page.port || (page.protocol === "https:" ? 443 : 80))));
  return url.origin;
}
