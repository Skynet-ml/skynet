#!/usr/bin/env bash
# Write the Swift types of the phone routes to SkynetAPI's Generated/ folder.
# It reads the routes from the backend code. It needs no running server and no secret.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../../.."
package=ios/Packages/SkynetAPI

if ! command -v swift >/dev/null; then
    echo "api: Swift is missing. On a Mac, install Xcode. On Linux, install the toolchain from swift.org." >&2
    exit 1
fi
if [ -x backend/.venv/bin/python ]; then
    python=(.venv/bin/python)
elif command -v uv >/dev/null; then
    python=(uv run python)
else
    echo "api: the backend environment is missing. Run: just install" >&2
    exit 1
fi

# The new files replace the old ones only when each step passed.
mkdir -p "$package/Generator/.build"
work=$(mktemp -d "$PWD/$package/Generator/.build/api.XXXXXX")
trap 'rm -rf "$work"' EXIT
# A backend/.env for the Mac app must not change the routes.
(cd backend && APP_LOCAL_MODE=false "${python[@]}" -W ignore -m scripts.phone_openapi "$work/openapi.json")
build=(swift build --package-path "$package/Generator" --configuration release --force-resolved-versions
    --product swift-openapi-generator)
"${build[@]}" >"$work/log" 2>&1 || { cat "$work/log" >&2; exit 1; }
"$("${build[@]}" --show-bin-path 2>/dev/null)/swift-openapi-generator" generate "$work/openapi.json" \
    --config "$package/Generator/config.yaml" --output-directory "$work/Generated" >"$work/log" 2>&1 ||
    { cat "$work/log" >&2; exit 1; }
# A warning means that the generator left something out.
if grep "warning:" "$work/log" >&2; then exit 1; fi

# Files that did not change keep their time, so Xcode does not build them again.
output="$package/Sources/SkynetAPI/Generated"
if ! diff -qr "$work/Generated" "$output" >/dev/null 2>&1; then
    rm -rf "$output"
    mv "$work/Generated" "$output"
fi
