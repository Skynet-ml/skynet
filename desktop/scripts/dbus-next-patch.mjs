/** The changes that T3 Code makes to dbus-next 0.10.2 (MIT), made while the app is bundled. */
import fs from "node:fs";
import path from "node:path";

const SOCKET = `const usocket = require('usocket');`;

const CHANGES = {
  // The bus already gives the error to its listeners; the second throw has no handler and would stop the app.
  "bus.js": [[/(this\.emit\('error', err\);)\n\s*throw new Error\(err\);/, "$1"]],
  // usocket is a native package, and only file descriptors need it. Node's own sockets do the rest.
  "connection.js": [
    [/const usocket = require\('usocket'\);\n\s*const sock = new usocket\.USocket\(\{ path: '\\u0000' \+ params\.abstract \}\);\n\s*sock\.supportsUnixFd = negotiateUnixFd;\n\s*return sock;/, "return net.createConnection('\\u0000' + params.abstract);"],
    [/try \{\n\s*const usocket = require\('usocket'\);[^}]*\{ path: params\.path \}\);[^}]*\} catch \(err\) \{[^}]*\}/, "return net.createConnection(params.path);"],
  ],
};

/** The changed text of a file of dbus-next. Throws when the file is not the one that the changes are for. */
export function patchDbusNext(name, source) {
  let text = source;
  for (const [from, to] of CHANGES[name] ?? []) {
    if (!from.test(text)) throw new Error(`dbus-next changed: ${name} does not have the code to replace`);
    text = text.replace(from, to);
  }
  if (text.includes(SOCKET)) throw new Error(`dbus-next changed: ${name} still loads usocket`);
  return text;
}

export const dbusNextPatch = {
  name: "dbus-next-patch",
  setup(build) {
    // dbus-next looks for the bus through X11 only when the environment has no address. The app captures under Wayland only.
    build.onResolve({ filter: /^x11$/ }, () => ({ path: "x11", external: true }));
    build.onLoad({ filter: /[\\/]dbus-next[\\/]lib[\\/](bus|connection)\.js$/ }, ({ path: file }) => ({
      contents: patchDbusNext(path.basename(file), fs.readFileSync(file, "utf8")),
      loader: "js",
    }));
  },
};
