// Types for engine-bundle.mjs, so the TypeScript tests can import it.
export declare const DEFAULT_ADAPTER: string;
export declare const DEFAULT_OUT: string;
export declare const MONITORS: Record<"darwin" | "win32" | "linux", { triple: string; file: string }>;
export declare const CAPTURE_HELPERS: Record<string, string>;
export declare function packageTree(from: string, name: string): Set<string>;
export declare function readPin(): { t3Commit: string; nodeVersion: string; nodeSha256: Record<string, string>; machO: string[] };
export declare function checkCheckout(t3: string, commit: string): void;
export declare function commitDate(t3: string): string;
export declare function copyPackage(name: string, from: string, to: string, target: NodeJS.Platform): void;
export declare function cratesOf(metadata: {
  packages: { name: string; version: string; license: string | null; manifest_path: string; source: string | null }[];
}): { name: string; version: string; license: string | null; dir: string }[];
export declare function isOpenLicence(license: unknown): boolean;
export declare function writeLicences(
  out: string,
  t3: string,
  node: string,
  packageDirs: Iterable<string>,
  crates: { name: string; version: string; license: string | null; dir: string }[],
): string[];
export declare function machOFiles(root: string): string[];
export declare function useEngineBundle(from: string, out?: string, target?: NodeJS.Platform): void;
export declare function useWslEngine(from: string, out?: string): void;
export declare function buildEngineBundle(options: {
  t3: string;
  node: string;
  adapter?: string;
  out?: string;
  target?: NodeJS.Platform;
}): Promise<{ out: string; openPoints: string[] }>;
