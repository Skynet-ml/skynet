// Types for release-database.mjs, so the TypeScript tests can import it.
export declare function alembicRevisions(backend: string): { revisions: string[]; heads: string[] };
export declare function engineMigration(t3: string): number;
export declare function writeDatabaseFile(stage: string): void;
export declare function manifestDatabase(stage: string): { engine: number | null; revisions: string[] };
