import { readFileSync } from "node:fs";
import { defineConfig, globalIgnores } from "eslint/config";
import i18next from "eslint-plugin-i18next";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

const canonicalTermLiteralSelectors = [
  "Literal[value=/אופטימיזציה|אופטימיזציות|דאטאסט|מודל רפלקציה|מודל מג׳נרט|מודל מג'נרט|אופטימייזר|אופטימייזרים|פונקציית מדידה/u]",
  "TemplateElement[value.raw=/אופטימיזציה|אופטימיזציות|דאטאסט|מודל רפלקציה|מודל מג׳נרט|מודל מג'נרט|אופטימייזר|אופטימייזרים|פונקציית מדידה/u]",
];

const hebrewLiteralSelectors = ["Literal[value=/[א-ת]/u]", "TemplateElement[value.raw=/[א-ת]/u]"];

const config = defineConfig([
  {
    files: ["src/**/*.{ts,tsx}"],
    plugins: {
      "@typescript-eslint": tseslint.plugin,
    },
    languageOptions: {
      parser: tseslint.parser,
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
    rules: {
      "@typescript-eslint/array-type": ["error", { default: "array-simple" }],
      "@typescript-eslint/consistent-indexed-object-style": ["error", "record"],
      "@typescript-eslint/consistent-type-imports": [
        "error",
        {
          disallowTypeAnnotations: true,
          fixStyle: "separate-type-imports",
          prefer: "type-imports",
        },
      ],
      "@typescript-eslint/no-floating-promises": "error",
      "@typescript-eslint/no-inferrable-types": "error",
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "@lobehub/icons",
              message:
                "Import one icon by its path (@lobehub/icons/es/<Name>). The index loads 10,000 files in each render test.",
            },
          ],
          patterns: [
            {
              group: [
                "@/features/*/components/*",
                "@/features/*/hooks/*",
                "@/features/*/lib/*",
                "@/features/*/constants",
              ],
              message:
                "Import feature internals with relative paths inside the same feature, or import from the feature public API.",
            },
          ],
        },
      ],
      "object-shorthand": "error",
      "prefer-template": "error",
    },
  },
  {
    plugins: {
      react,
      "react-hooks": reactHooks,
    },
    settings: {
      react: {
        version: "detect",
      },
    },
    rules: {
      "react-hooks/immutability": "error",
      "react-hooks/preserve-manual-memoization": "error",
      "react-hooks/purity": "error",
      "react-hooks/refs": "error",
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/static-components": "error",
      // Tracked separately; enabling this today creates broad churn in
      // stateful client components without changing runtime behavior.
      "react-hooks/set-state-in-effect": "off",
      "prefer-const": "error",
      "react/no-unescaped-entities": "error",
    },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: [
      "src/shared/lib/messages.ts",
      "src/shared/lib/tooltips.ts",
      "src/shared/lib/terms.ts",
    ],
    plugins: {
      i18next,
    },
    rules: {
      "i18next/no-literal-string": [
        "error",
        {
          framework: "react",
          mode: "jsx-text-only",
          message:
            "Move user-facing JSX text into src/shared/lib/messages.ts or src/shared/lib/terms.ts",
        },
      ],
    },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: [
      "src/shared/lib/messages.ts",
      "src/shared/lib/tooltips.ts",
      "src/shared/lib/terms.ts",
      "src/shared/lib/locale.ts",
      "src/shared/lib/generated/**",
      "src/shared/constants/job-status.ts",
      "src/features/auth/login-samples.ts",
      // Public docs pick their language from the URL, not the app locale.
      "src/features/docs/lib/chrome.ts",
      "src/features/docs/lib/nav.ts",
      "src/shared/lib/mcp-clients.ts",
    ],
    rules: {
      "no-restricted-syntax": [
        "error",
        ...hebrewLiteralSelectors.map((selector) => ({
          selector,
          message:
            "Hebrew literals must live in src/shared/lib/messages.ts, tooltips.ts, or terms.ts.",
        })),
        ...canonicalTermLiteralSelectors.map((selector) => ({
          selector,
          message: "Canonical Hebrew domain terms must come from TERMS in src/shared/lib/terms.ts.",
        })),
      ],
    },
  },
  globalIgnores([
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
    "node_modules/**",
    "src/**/*.test.ts",
  ]),
]);

// `npm run lint` splits the rules into two passes; plain `eslint` runs them all.
// These rules read type information, so a change in one file can change the
// result of another file. Their pass must never use the ESLint cache. Add each
// new rule that uses types here.
const typedRules = new Set([
  "@typescript-eslint/no-floating-promises",
  "i18next/no-literal-string",
]);

const pickRules = (typed) =>
  config.map((entry) =>
    entry.rules
      ? {
          ...entry,
          rules: Object.fromEntries(
            Object.entries(entry.rules).filter(([name]) => typedRules.has(name) === typed),
          ),
        }
      : entry,
  );

const passes = {
  typed: () => [
    ...pickRules(true),
    // Directives for the rules of the other pass look unused here.
    { linterOptions: { reportUnusedDisableDirectives: "off" } },
  ],
  cached: () => [
    ...pickRules(false),
    {
      files: ["src/**/*.{ts,tsx}"],
      languageOptions: { parserOptions: { projectService: false } },
    },
    // ESLint puts settings in its cache key, but not the version of each plugin.
    // The installed lockfile makes every package change drop the cache.
    {
      settings: {
        lintCacheKey: ["node_modules/.package-lock.json", "eslint.config.mjs"].map((file) =>
          readFileSync(new URL(file, import.meta.url), "utf8"),
        ),
      },
    },
  ],
};

export default process.env.LINT_PASS ? passes[process.env.LINT_PASS]() : config;
