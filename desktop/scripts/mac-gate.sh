#!/usr/bin/env bash
# The macOS steps of .github/workflows/desktop.yml on this Mac: `just ci-desktop`.
# Prints PASS, FAIL or SKIP for each step and exits non-zero if one did not pass.
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1

[ "$(uname -sm)" = "Darwin arm64" ] || { echo "This gate needs macOS on Apple silicon." >&2; exit 2; }
for tool in docker jq node npm python3; do
    command -v "$tool" >/dev/null || { echo "This gate needs $tool." >&2; exit 2; }
done
case "$(node --version)" in
    v22.*) ;;
    *) echo "This gate needs Node 22, as desktop.yml uses. Found $(node --version)." >&2; exit 2 ;;
esac
# The Python of macOS is 3.9, and the stop code of the app needs 3.10.
python=$(python3 -c 'import sys; print(sys.executable); sys.exit(sys.version_info < (3, 10))') \
    || { echo "This gate needs Python 3.10 or later as python3. Found $(python3 --version)." >&2; exit 2; }

logs=$(mktemp -d "${TMPDIR:-/tmp}/skynet-ci-desktop.XXXXXX") || exit 1
work=$(mktemp -d "${TMPDIR:-/tmp}/skynet-ci-desktop-work.XXXXXX") || exit 1
trap 'rm -rf "$work"' EXIT
trap 'exit 130' INT TERM HUP
# macOS temporary folders are behind a symlink, and the sandbox compares real paths.
work=$(cd "$work" && pwd -P)
mkdir "$work/home" "$work/bin"
echo "Full logs: $logs"

app=$PWD/desktop/dist/mac-arm64/Skynet.app
res=$app/Contents/Resources
helper="$app/Contents/Frameworks/Skynet Helper.app/Contents/MacOS/Skynet Helper"

sandbox_image() {
    # The default Docker builder cannot export an OCI tar. This builder stays,
    # so that the next run reuses its layers.
    if [ -z "${BUILDX_BUILDER:-}" ]; then
        export BUILDX_BUILDER=skynet-ci-desktop
        docker buildx inspect "$BUILDX_BUILDER" >/dev/null 2>&1 \
            || docker buildx create --name "$BUILDX_BUILDER" --driver docker-container
    fi
    node desktop/scripts/build-sandbox-image.mjs "$work/image"
}

install() {
    # A link is an environment of another worktree, and npm ci would change it.
    if [ -L frontend/node_modules ] || [ -L desktop/node_modules ]; then
        echo "Remove the node_modules link in frontend/ or desktop/, not its target."
        exit 1
    fi
    # Two unit tests load jsdom from the web app.
    (cd frontend && npm ci --no-audit --no-fund)
    cd desktop
    npm ci --no-audit --no-fund
}

typecheck() {
    cd desktop
    npm run typecheck
}

unit_tests() {
    cd desktop
    # The tests must not see the settings, keys or app data of the user. They
    # start /bin/ps, which is setuid, so they cannot run inside sandbox-exec.
    # The folder of node can hold the agent CLIs of the user, so link only these tools.
    ln -s "$(command -v node)" "$(command -v npm)" "$work/bin/"
    ln -s "$python" "$work/bin/python3"
    env -i PATH="$work/bin:/usr/bin:/bin" HOME="$work/home" npm test
}

build() {
    cd desktop
    # Ad-hoc signing needs no certificate, so the build must not look for one.
    # Without the rebuild flag, the app would get the last frontend build of this checkout.
    env -u CSC_LINK -u CSC_NAME CSC_IDENTITY_AUTO_DISCOVERY=false CSC_FOR_PULL_REQUEST=true \
        SKYNET_DESKTOP_REBUILD_FRONTEND=1 SKYNET_SANDBOX_IMAGE_DIR="$work/image" npm run build:mac
}

bundled_pi() {
    # The app runs Pi's CLI with its own Helper in Node mode (desktop/src/main/pi.ts).
    local pin got
    pin=$(jq -r '.dependencies["@earendil-works/pi-coding-agent"]' desktop/pi/package.json)
    got=$(env -i PATH=/usr/bin:/bin HOME="$work/home" PI_OFFLINE=1 ELECTRON_RUN_AS_NODE=1 "$helper" \
        "$res/pi/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js" --version)
    echo "pinned $pin, bundled $got"
    [ "$got" = "$pin" ]
}

in_sandbox() {
    # The same call as the app's launcher (desktop/src/main/sandbox-runtime.ts).
    env -i PATH=/usr/bin:/bin HOME="$work/home" ELECTRON_RUN_AS_NODE=1 "$helper" \
        --import 'data:text/javascript,delete process.env.ELECTRON_RUN_AS_NODE;process.defaultApp=true' \
        "$res/sandbox-runtime/node_modules/@anthropic-ai/sandbox-runtime/dist/cli.js" \
        --settings "$work/settings.json" -- "$@"
}

sandbox_runtime() {
    mkdir "$work/in"
    jq -n --arg dir "$work/in" '{network: {allowedDomains: [], deniedDomains: []},
        filesystem: {denyRead: [], allowWrite: [$dir], denyWrite: []}}' >"$work/settings.json"
    in_sandbox /usr/bin/touch "$work/in/allowed"
    [ -e "$work/in/allowed" ]
    if in_sandbox /usr/bin/touch "$work/denied"; then exit 1; fi
    [ ! -e "$work/denied" ]
}

signatures() {
    # The Electron binary already has a linker ad-hoc signature, so also check
    # that electron-builder signed the bundle (identifier and hardened runtime).
    local info entitlements
    info=$(codesign -dv "$app" 2>&1)
    echo "$info"
    grep -q "Signature=adhoc" <<<"$info"
    grep -q "Identifier=com.skynetml.desktop" <<<"$info"
    grep -q "flags=.*runtime" <<<"$info"
    codesign --verify --deep --strict "$app"
    # The bundled `container` keeps Apple's signature and the virtualization entitlement.
    codesign --verify --strict "$res/container/bin/container"
    entitlements=$(codesign -d --entitlements - "$res/container/libexec/container/plugins/container-runtime-linux/bin/container-runtime-linux" 2>&1)
    grep -q com.apple.security.virtualization <<<"$entitlements"
    jq -e --arg d "$(jq -r .digest "$work/image/image.json")" '.digest == $d' "$res/sandbox-image/image.json"
    [ -f "$res/sandbox-image/image.tar" ]
    # Each native file of the chat engine needs its own signature, or macOS refuses to load it.
    if [ -d "$res/engine" ]; then
        jq -r '.machO[]' desktop/engine/pin.json | while read -r file; do
            codesign --verify --strict "$res/engine/$file"
        done
    else
        echo "this build has no chat engine"
    fi
}

passed=" " total=0 bad=0
# step <name> [needed step...] runs the function <name>, unless a needed step did not pass.
step() {
    local name=$1 need code start=$SECONDS
    shift
    total=$((total + 1))
    for need in "$@"; do
        case "$passed" in
            *" $need "*) ;;
            *) echo "SKIP $name ($need did not pass)"; bad=$((bad + 1)); return ;;
        esac
    done
    # `set -e` has no effect inside a condition, so read the exit code after.
    (set -e; "$name") >"$logs/$name.log" 2>&1 </dev/null
    code=$?
    if [ "$code" -eq 0 ]; then
        passed="$passed$name "
        echo "PASS $name $((SECONDS - start))s"
    else
        bad=$((bad + 1))
        echo "FAIL $name $((SECONDS - start))s"
        echo "--- last 40 lines of $logs/$name.log"
        tail -n 40 "$logs/$name.log"
        echo "---"
    fi
}

step sandbox_image
step install
step typecheck install
step unit_tests install
step build install sandbox_image
step bundled_pi build
step sandbox_runtime build
step signatures build
echo "$total steps, $bad did not pass, ${SECONDS}s"
[ "$bad" -eq 0 ]
