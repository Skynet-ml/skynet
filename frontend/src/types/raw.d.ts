// Turbopack bundles a file imported with `?raw` as its text (the rule in next.config.ts).
declare module "*?raw" {
  const text: string;
  export default text;
}
