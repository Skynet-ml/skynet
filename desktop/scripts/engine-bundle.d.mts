// Types for engine-bundle.mjs, so the TypeScript tests can import it.
export declare const DEFAULT_ADAPTER: string;
export declare const DEFAULT_OUT: string;
export declare function readPin(): { t3Commit: string; nodeVersion: string; machO: string[] };
export declare function checkCheckout(t3: string, commit: string): void;
export declare function commitDate(t3: string): string;
export declare function machOFiles(root: string): string[];
export declare function buildEngineBundle(options: {
  t3: string;
  node: string;
  adapter?: string;
  out?: string;
  target?: NodeJS.Platform;
}): Promise<{ out: string; openPoints: string[] }>;
