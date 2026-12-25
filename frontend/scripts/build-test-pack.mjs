// Bundles the third-party packages that the .tsx tests load.
//
// `scripts/test-preload.cjs` runs this when the package versions or the imports
// change. Without the pack, each jiti child reads about 2,000 small package
// files, and that costs more CPU than most tests. The pack holds the same code
// from node_modules, and each module still runs only when a test imports it.
//
// Usage: node scripts/build-test-pack.mjs <output dir> < {specifiers, entries}
import { existsSync, mkdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const work = path.resolve(process.argv[2]);
const { specifiers: names, entries } = JSON.parse(readFileSync(0, "utf8"));
const require = createRequire(import.meta.url);

// The preload finds the names in the source text, so a comment or an import of only types can name a file that is
// not there. No test can load such a file, so leave it out.
const specifiers = names.filter((name) => {
  if (entries[name]) return true;
  try {
    return existsSync(require.resolve(name));
  } catch {
    try {
      return existsSync(fileURLToPath(import.meta.resolve(name)));
    } catch {
      return false;
    }
  }
});

// The packed and the unpacked code must share one React, and Node loads these single files fast.
const external = ["react", "react-dom", "scheduler", "typescript"];
// A child pays for the size of each pack that it loads, so the parts are separate files.
const packOf = (name) => {
  if (external.includes(name.split("/")[0])) return "external";
  return name === "jsdom" ? "jsdom" : "ui";
};
const isIcon = (name) => name.startsWith("@phosphor-icons/react/dist/ssr/");

// jsdom finds its worker file beside itself, and the pack moves that code.
const jsdomWorkerPath = {
  name: "jsdom-worker-path",
  setup({ onLoad }) {
    onLoad({ filter: /jsdom[\\/]living[\\/]xhr[\\/]XMLHttpRequest-impl\.js$/ }, (args) => ({
      contents: readFileSync(args.path, "utf8").replaceAll(
        'require.resolve("./xhr-sync-worker.js")',
        JSON.stringify(path.join(path.dirname(args.path), "xhr-sync-worker.js")),
      ),
    }));
  },
};

mkdirSync(path.join(work, "in"), { recursive: true });
const getters = { external: [], jsdom: [], ui: [] };
specifiers.forEach((name, i) => {
  // `import * as` in an .mjs file picks the same package files and exports as a test's import.
  writeFileSync(
    path.join(work, "in", `${i}.mjs`),
    `import * as ns from ${JSON.stringify(name)};\nexport { ns };\n`,
  );
  getters[packOf(name)].push(`get ${JSON.stringify(name)}() { return require("./${i}.mjs").ns; },`);
});
for (const [pack, lines] of Object.entries(getters)) {
  writeFileSync(
    path.join(work, "in", `${pack}.cjs`),
    `module.exports = {\n${lines.join("\n")}\n};\n`,
  );
  // Node scans all of a CommonJS file for export names on `import`, but not on `require`.
  writeFileSync(
    path.join(work, `${pack}.js`),
    'import { createRequire } from "node:module";\n' +
      `export default createRequire(import.meta.url)("./${pack}.cjs");\n`,
  );
}
await build({
  entryPoints: Object.keys(getters).map((pack) => path.join(work, "in", `${pack}.cjs`)),
  outdir: work,
  outExtension: { ".js": ".cjs" },
  bundle: true,
  platform: "node",
  format: "cjs",
  alias: entries,
  external: [...external, "canvas", "bufferutil", "utf-8-validate"],
  legalComments: "none",
  minifyWhitespace: true,
  logLevel: "error",
  plugins: [jsdomWorkerPath],
});
rmSync(path.join(work, "in"), { recursive: true });

// A module can throw when it loads, for example when a test has no `matchMedia`. The helpers of
// esbuild then give the next import a half-loaded module. Node throws again, so do the same.
const helpers = {
  "(fn,res)=>function __init(){return fn&&(res=(0,fn[__getOwnPropNames(fn)[0]])(fn=0)),res}":
    "(fn,res)=>function __init(){const f=fn;try{return f&&(fn=0,res=(0,f[__getOwnPropNames(f)[0]])(0)),res}catch(e){throw fn=f,e}}",
  "(cb,mod)=>function __require(){return mod||(0,cb[__getOwnPropNames(cb)[0]])((mod={exports:{}}).exports,mod),mod.exports}":
    "(cb,mod)=>function __require(){try{return mod||(0,cb[__getOwnPropNames(cb)[0]])((mod={exports:{}}).exports,mod),mod.exports}catch(e){throw mod=0,e}}",
};
for (const pack of ["jsdom", "ui"]) {
  const file = path.join(work, `${pack}.cjs`);
  let code = readFileSync(file, "utf8");
  for (const [helper, fixed] of Object.entries(helpers)) {
    if (!code.includes(helper)) throw new Error("esbuild changed its module helpers");
    code = code.replace(helper, () => fixed);
  }
  writeFileSync(file, code);
}
writeFileSync(path.join(work, "package.json"), '{"type":"module"}\n');

const reexport = (name) => {
  const module = require(path.join(work, `${packOf(name)}.cjs`))[name];
  const keys = Object.keys(module).filter(
    (key) => /^[A-Za-z_$][\w$]*$/.test(key) && key !== "default" && key !== "__esModule",
  );
  const source = `pack[${JSON.stringify(name)}]`;
  return [
    keys.length ? `export const { ${keys.join(", ")} } = ${source};` : "",
    "default" in module ? `export default ${source}.default;` : "",
  ].join("\n");
};
const write = (file, names) => {
  const pack = path.relative(path.dirname(file), path.join(work, `${packOf(names[0])}.js`));
  writeFileSync(file, [`import pack from "./${pack}";`, ...names.map(reexport), ""].join("\n"));
};

// Each icon file exports only its own names, so one module serves all 250 of them.
const icons = path.join(work, "icons.js");
write(icons, specifiers.filter(isIcon));
for (const name of specifiers) {
  const file = path.join(work, "modules", `${name}.js`);
  mkdirSync(path.dirname(file), { recursive: true });
  if (isIcon(name)) symlinkSync(path.relative(path.dirname(file), icons), file);
  else write(file, [name]);
}
