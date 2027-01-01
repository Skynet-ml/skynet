// Types for release-feed.mjs, so the TypeScript tests can import it.
export declare const FEED_PACKAGES: Record<string, string>;
export declare function writeFeedManifests(options: { version: string; dist: string; stage: string; now?: Date }): string[];
