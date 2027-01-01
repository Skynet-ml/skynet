// Types for release-feed.mjs, so the TypeScript tests can import it.
import type { KeyObject } from "node:crypto";
export declare const FEED_PACKAGES: Record<string, string>;
export declare function writeFeedManifests(options: { version: string; dist: string; database: { engine: number; revisions: string[] }; key: KeyObject | null; now?: Date }): string[];
export declare function signingKey(pem: string, publicKey: string): KeyObject | null;
