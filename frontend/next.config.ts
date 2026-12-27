import { lstatSync, realpathSync } from "node:fs";
import path from "node:path";
import type { NextConfig } from "next";
import { withSentryConfig } from "@sentry/nextjs";
import { withMotionStudio } from "motion-studio/next";

// Agent worktrees may link frontend/node_modules to another checkout's copy
// (SKY-1352). Turbopack resolves no file outside its root, so then the root
// must be a folder that holds both this folder and the link target. A real
// node_modules folder keeps the root at this folder, as before.
function buildRoot(): string {
  const nodeModules = path.join(__dirname, "node_modules");
  if (!lstatSync(nodeModules).isSymbolicLink()) return __dirname;
  const target = realpathSync(nodeModules);
  let root = realpathSync(__dirname);
  while (path.relative(root, target).startsWith("..")) root = path.dirname(root);
  return root;
}

const root = buildRoot();

const nextConfig: NextConfig = {
  output: "standalone",
  // Next.js requires these two roots to be the same.
  outputFileTracingRoot: root,
  reactStrictMode: true,
  compress: true,
  poweredByHeader: false,
  // CI's `npm run typecheck` is the type gate; repeating it inside `next build`
  // added about 90 seconds to every deploy.
  typescript: { ignoreBuildErrors: true },
  images: {
    formats: ["image/avif", "image/webp"],
    deviceSizes: [640, 750, 828, 1080, 1200, 1920],
    imageSizes: [16, 32, 48, 64, 96, 128, 256],
  },
  headers: async () => [
    {
      source: "/(.*)",
      headers: [
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "X-Frame-Options", value: "DENY" },
        { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
        // HSTS: after the first HTTPS response, browsers refuse plain HTTP for
        // two years. Every skynetml.com host (apex, www, api and the staging
        // hosts) terminates TLS on the AWS load balancer, so
        // includeSubDomains stays safe. No `preload` — that opts into the
        // browser preload list, which is slow to reverse.
        {
          key: "Strict-Transport-Security",
          value: "max-age=63072000; includeSubDomains",
        },
      ],
    },
    // The Mac sign-in hand-off issues a link code on page load (SKY-1223). A
    // site that opened this window could otherwise reload it to use up the
    // account's hourly link codes; COOP cuts its handle on the first load.
    // X-Frame-Options: DENY above already stops framing.
    {
      source: "/desktop/link",
      headers: [{ key: "Cross-Origin-Opener-Policy", value: "same-origin" }],
    },
    {
      source: "/favicon.png",
      headers: [{ key: "Cache-Control", value: "public, max-age=31536000, immutable" }],
    },
    {
      source: "/robots.txt",
      headers: [{ key: "Cache-Control", value: "public, max-age=86400" }],
    },
    // Next.js already serves content-hashed /_next/static assets with
    // `immutable` long-lived caching; setting our own Cache-Control there is
    // redundant and trips a build-time warning, so it's intentionally omitted.
  ],
  // The public docs ship a Markdown twin of every page (/docs/<page>.md), for
  // readers that are agents. The route handler serves the same source file.
  rewrites: async () => [
    { source: "/docs.md", destination: "/docs-md" },
    { source: "/docs/:path(.+)\\.md", destination: "/docs-md/:path" },
  ],
  turbopack: {
    root,
    rules: {
      // The docs content loader imports its Markdown pages as strings.
      "*.md": { condition: { query: "?raw" }, type: "text" },
      // A chat visualization frame has no network, so it gets its chart scripts inline.
      "*.min.js": { condition: { query: "?raw" }, type: "text" },
    },
  },
  experimental: {
    optimizePackageImports: [
      "motion",
      "react-toastify",
      "radix-ui",
      "@radix-ui/react-direction",
      "class-variance-authority",
      "clsx",
      "tailwind-merge",
      "recharts",
      "@fontsource-variable/heebo",
      "@fontsource-variable/geist",
      "@fontsource-variable/jetbrains-mono",
      "@fontsource-variable/noto-sans-arabic",
      "@fontsource-variable/vazirmatn",
      "@fontsource-variable/noto-sans-devanagari",
      "@fontsource-variable/noto-sans-jp",
      "@fontsource-variable/noto-sans-kr",
      "@fontsource-variable/noto-sans-sc",
      "@uiw/react-codemirror",
      "@codemirror/lang-python",
      "xlsx",
      "@lobehub/icons",
    ],
  },
};

// Source maps are not generated or uploaded (SKY-193). The image build gets no
// Sentry auth token, so the plugin also creates no Sentry release. `release`
// keeps its default on purpose: `create: false` would also stop the plugin from
// baking the detected release name (the commit SHA) into the bundle.
const sentryConfig = withSentryConfig(nextConfig, {
  silent: true,
  sourcemaps: { disable: true },
  webpack: { treeshake: { removeDebugLogging: true } },
  telemetry: false,
});

// Motion Studio (https://motion.dev/docs/studio) edits animations in the running
// app. It changes the config only under `next dev`; production builds are as before.
// Its config type wants an index signature that NextConfig's turbopack type lacks.
export default withMotionStudio(sentryConfig as Parameters<typeof withMotionStudio>[0]);
