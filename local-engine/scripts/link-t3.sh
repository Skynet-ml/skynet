#!/bin/sh
# Point the adapter at one T3 checkout: scripts/link-t3.sh <checkout>.
# `effect` must be T3's own patched copy, so it is linked from the same checkout.
set -eu
cd "$(dirname "$0")/.."
T3=$(cd "${1:?Name the T3 checkout}" && pwd)
mkdir -p node_modules/@effect node_modules/@t3tools node_modules/@types
for p in contracts client-runtime shared ssh tailscale; do ln -sfn "$T3/packages/$p" "node_modules/@t3tools/$p"; done
ln -sfn "$T3/apps/desktop" node_modules/@t3tools/desktop
ln -sfn "$T3/apps/server" node_modules/@t3tools/server
ln -sfn "$(cd "$T3/packages/client-runtime/node_modules/effect" && pwd -P)" node_modules/effect
ln -sfn "$(cd "$T3/apps/server/node_modules/@effect/platform-node" && pwd -P)" node_modules/@effect/platform-node
ln -sfn "$(cd "$T3/packages/client-runtime/node_modules/gt-i18n" && pwd -P)" node_modules/gt-i18n
ln -sfn "$(cd "$T3/apps/server/node_modules/@types/node" && pwd -P)" node_modules/@types/node
ln -sfn "$(ls -d "$T3"/node_modules/.pnpm/typescript@6*/node_modules/typescript | sed -n 1p)" node_modules/typescript
echo "$T3" > node_modules/.t3-checkout
echo "linked $T3"
