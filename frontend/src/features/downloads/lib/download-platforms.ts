const REPOSITORY = "Skynet-ml/skynet";
const LATEST_RELEASE_API = `https://api.github.com/repos/${REPOSITORY}/releases/latest`;

/** GitHub sends this page to the newest release. */
export const RELEASES_URL = `https://github.com/${REPOSITORY}/releases/latest`;

export interface DesktopRelease {
  version: string;
  url: string;
  assets: Array<{ name: string; url: string }>;
}

/** Read the newest release from GitHub, so a new version needs no change in this page. */
export async function fetchLatestRelease(signal: AbortSignal): Promise<DesktopRelease | null> {
  try {
    const response = await fetch(LATEST_RELEASE_API, { signal });
    if (!response.ok) return null;
    const data = (await response.json()) as {
      tag_name: string;
      html_url: string;
      assets: Array<{ name: string; browser_download_url: string }>;
    };
    return {
      version: data.tag_name.replace(/^desktop-v/, ""),
      url: data.html_url,
      assets: data.assets.map((asset) => ({ name: asset.name, url: asset.browser_download_url })),
    };
  } catch {
    // No network, or the GitHub limit for this address: the links open the releases page.
    return null;
  }
}

/** The download link of a file type, for example "arm64.dmg" (names: desktop/README.md, Releases). */
export function downloadUrl(release: DesktopRelease | null, suffix: string): string {
  return release?.assets.find((asset) => asset.name.endsWith(`-${suffix}`))?.url ?? RELEASES_URL;
}
