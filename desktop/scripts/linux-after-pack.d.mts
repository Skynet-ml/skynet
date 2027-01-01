export declare function glibcNeed(output: string): string | undefined;
export declare function closeToOthers(entry: string): string[];
export default function afterPack(
  context: {
    appOutDir: string;
    electronPlatformName: string;
    targets: { name: string; options?: { depends?: string[] } }[];
  },
  read?: (file: string) => string,
): Promise<void>;
