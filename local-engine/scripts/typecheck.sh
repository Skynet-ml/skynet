#!/bin/sh
# T3's packages ship as source, so tsc also checks them with our options. Only our own errors count.
cd "$(dirname "$0")/.."
out=$(node node_modules/typescript/lib/tsc.js -p tsconfig.json --pretty false 2>&1) || true
ours=$(printf '%s\n' "$out" | grep -E '^(src|guest|test|fake)/|^error|^tsconfig' || true)
printf '%s\n' "$out" | grep -c '^\.\./.*error' | sed 's/^/errors inside T3 source (not counted): /'
[ -z "$ours" ] && echo "adapter: 0 errors" && exit 0
printf '%s\n' "$out" | grep -vE '^\.\./'
exit 1
