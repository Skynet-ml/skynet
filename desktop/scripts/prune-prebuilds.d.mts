// Types for prune-prebuilds.mjs, so the TypeScript tests can import it.
export type Target = "darwin" | "win32" | "linux";
export declare function pruneForeignPrebuilds(dir: string, target?: Target): void;
export declare function foreignBinaries(root: string, target?: Target): string[];
