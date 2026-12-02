FROM docker.io/node:22.22.0-bookworm-slim AS node-runtime
FROM docker.io/node:24.21.0-bookworm-slim AS node24-runtime

# npm ci stays on Node 22 although eve's engines field asks for Node >=24.
# npm only warns (EBADENGINE) and still installs eve, and the eve harness runs
# it with /opt/node24 at run time. Node 24's npm 11 skips the install scripts
# that the other harnesses need (opencode-ai, koffi, prime-agent).
FROM node-runtime AS harness-deps

# npm installs only the opencode binary packages that match the build CPU, so
# the package names depend on the target architecture (ECS runs arm64).
ARG TARGETARCH
COPY sandbox-runtime/package.json sandbox-runtime/package-lock.json /usr/local/lib/skynet-harnesses/
RUN case "$TARGETARCH" in \
        amd64) OPENCODE_PKGS="opencode-linux-x64 opencode-linux-x64-baseline" ;; \
        arm64) OPENCODE_PKGS="opencode-linux-arm64" ;; \
        *) echo "unsupported arch for opencode: $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && npm ci --omit=dev --no-audit --no-fund --prefix /usr/local/lib/skynet-harnesses \
    && rm -rf \
        /usr/local/lib/skynet-harnesses/node_modules/opencode-linux-*-musl \
    && mkdir -p \
        /opt/skynet-harness-layers/anthropic \
        /opt/skynet-harness-layers/codex \
        /opt/skynet-harness-layers/opencode \
        /opt/skynet-harness-layers/pi \
        /opt/skynet-harness-layers/prime/@earendil-works \
    && mv /usr/local/lib/skynet-harnesses/node_modules/@anthropic-ai \
        /opt/skynet-harness-layers/anthropic/ \
    && mv /usr/local/lib/skynet-harnesses/node_modules/@openai \
        /opt/skynet-harness-layers/codex/ \
    && mv /usr/local/lib/skynet-harnesses/node_modules/prime-agent \
        /opt/skynet-harness-layers/prime/ \
    && mv \
        /usr/local/lib/skynet-harnesses/node_modules/@earendil-works/pi-agent-core \
        /usr/local/lib/skynet-harnesses/node_modules/@earendil-works/pi-ai \
        /usr/local/lib/skynet-harnesses/node_modules/@earendil-works/pi-tui \
        /opt/skynet-harness-layers/prime/@earendil-works/ \
    && mv /usr/local/lib/skynet-harnesses/node_modules/@earendil-works \
        /opt/skynet-harness-layers/pi/ \
    && mv /usr/local/lib/skynet-harnesses/node_modules/opencode-ai \
        /opt/skynet-harness-layers/opencode/ \
    && for PKG in $OPENCODE_PKGS; do \
        mv "/usr/local/lib/skynet-harnesses/node_modules/$PKG" /opt/skynet-harness-layers/opencode/ || exit 1; \
    done

# 3.12 for PEP 683 immortal objects: core interpreter objects stop taking
# refcount writes, so job children fork()ed from the fat parent dirty far
# fewer copy-on-write pages. Full test suite verified green on 3.12.
FROM docker.io/python:3.12.15-slim

WORKDIR /app

# OSMesa gives PyOpenGL renderers (pyrender, trimesh viewers) a software GL
# context in the headless sandbox; the scorer runs with PYOPENGL_PLATFORM=osmesa.
# The Terminus harness drives a tmux terminal, and the box user cannot install
# packages, so the image carries tmux (SKY-1112).
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates curl unzip git git-lfs \
        libosmesa6 libgl1 libglu1-mesa tmux tzdata \
    && rm -rf /var/lib/apt/lists/*

# Use UID 1001 with GID 0 — works everywhere (Docker, Podman, OpenShift restricted-v2 SCC).
# OpenShift assigns a random UID at runtime but always with GID 0. The install umask below
# keeps generated runtime files group-writable without copying them into a second OCI layer.
RUN groupadd -g 1001 appuser 2>/dev/null || true \
    && useradd -u 1001 -g 0 -m -s /sbin/nologin appuser \
    && chown 1001:0 /app \
    && chmod 0775 /app

# The pinned harness CLIs require Node >=22; Debian's nodejs may be older.
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
# eve needs Node >=24. Keep the other harnesses on Node 22 and give eve its
# own binary; the eve launch puts /opt/node24/bin first on PATH.
COPY --from=node24-runtime /usr/local/bin/node /opt/node24/bin/node

# VCR limits compressed OCI layers to 500 MB. Keep each pinned harness in its
# own layer and omit musl binaries because this Debian image uses glibc.
COPY --from=harness-deps /usr/local/lib/skynet-harnesses /usr/local/lib/skynet-harnesses
COPY --from=harness-deps /opt/skynet-harness-layers/anthropic/ /usr/local/lib/skynet-harnesses/node_modules/
COPY --from=harness-deps /opt/skynet-harness-layers/codex/ /usr/local/lib/skynet-harnesses/node_modules/
COPY --from=harness-deps /opt/skynet-harness-layers/opencode/ /usr/local/lib/skynet-harnesses/node_modules/
COPY --from=harness-deps /opt/skynet-harness-layers/pi/ /usr/local/lib/skynet-harnesses/node_modules/
COPY --from=harness-deps /opt/skynet-harness-layers/prime/ /usr/local/lib/skynet-harnesses/node_modules/
RUN for CLI in pi codex opencode prime-agent; do \
        if [ -e "/usr/local/lib/skynet-harnesses/node_modules/.bin/$CLI" ]; then \
            ln -s "/usr/local/lib/skynet-harnesses/node_modules/.bin/$CLI" "/usr/local/bin/$CLI"; \
        fi; \
    done \
    && printf '#!/bin/sh\nexec /opt/node24/bin/node /usr/local/lib/skynet-harnesses/node_modules/eve/bin/eve.js "$@"\n' \
        > /usr/local/bin/eve \
    && chmod 0755 /usr/local/bin/eve \
    && eve --version | grep -Eq '(^| )1[.]0[.]0-rc[.]6( |$)'

COPY pyproject.toml uv.lock requirements.txt ./

# Dependency installer toggle. PKG_MANAGER=uv (default) installs the exact
# uv.lock wheel set via uv. PKG_MANAGER=pip installs requirements.txt, the
# same set exported from uv.lock, for hosts without uv:
#   docker build --build-arg PKG_MANAGER=pip ...
# Either way the deps land in their own layer (before the source copy) so it
# caches until the lockfile / requirements change. requirements.txt is a
# complete compiled lockfile, so we install with --no-deps to skip
# re-resolution. It pins a gepa git commit for the upstream OA engines and
# GEPA PxN sampling, but dspy's metadata hard-pins gepa==0.1.4 from PyPI, so a
# resolving install would pull the release without gepa.oa. --no-deps
# preserves this deliberate override; the uv path carries the same override
# in uv.lock ([tool.uv] override-dependencies). Compatibility is exercised by
# the pip-path image smoke tests.
ARG PKG_MANAGER=uv
RUN if [ "$PKG_MANAGER" = "pip" ]; then \
        umask 0002; \
        pip install --no-cache-dir --no-deps -r requirements.txt; \
    else \
        umask 0002; \
        pip install --no-cache-dir uv==0.13.11 \
        && chmod 0755 /usr/local/bin/uv /usr/local/bin/uvx \
        && UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-install-project; \
    fi

# Prime Agent runs model code in a Python kernel it normally bootstraps on
# first use by downloading uv, Python and packages. Protected sandboxes have no
# network, so build that kernel here; the Prime launch uses it read-only when
# present (harness.PRIME_AGENT_IMAGE_KERNEL).
COPY sandbox-runtime/prime-agent-kernel.txt /opt/prime-agent/requirements.txt
RUN python -m venv /opt/prime-agent/kernel-venv \
    && /opt/prime-agent/kernel-venv/bin/python -m pip install --no-cache-dir --no-deps \
        -r /opt/prime-agent/requirements.txt \
        /usr/local/lib/skynet-harnesses/node_modules/prime-agent/dist/prime-agent-runtime \
    && /opt/prime-agent/kernel-venv/bin/python -c "import rlm, dill, yaml, dotenv, pandas, scipy, bs4, lxml, pydantic, tyro"

# ShinkaEvolve pins its own closure (openai, anthropic, numpy, pandas, ...) that
# conflicts with the backend's, so it gets its own venv instead of /app/.venv.
# The engine runs it as a child process of the worker with this interpreter
# (native_runtime.SHINKA_IMAGE_PYTHON, SKY-728), and the Continue check reports
# shinka_ready from it. Off by default: the layer is ~700 MB and carries a GPL
# package (Levenshtein). The sandbox image and the deployed backend image, which
# the API and the worker share (infra/terraform/scripts/build-push.sh), opt in
# with --build-arg INCLUDE_SHINKA_EVOLVE=1.
ARG INCLUDE_SHINKA_EVOLVE=false
COPY core/service_gateway/optimization/blackbox/shinka_requirements.txt /opt/shinka/requirements.txt
RUN if [ "$INCLUDE_SHINKA_EVOLVE" = "1" ] || [ "$INCLUDE_SHINKA_EVOLVE" = "true" ]; then \
        python -m venv /opt/shinka/venv \
        && /opt/shinka/venv/bin/python -m pip install --no-cache-dir --no-deps \
            -r /opt/shinka/requirements.txt \
        && /opt/shinka/venv/bin/python -c "import shinka.core.async_runner"; \
    fi

# Vercel runs a box's commands as the image's USER and runs `sudo: true`
# commands (the [run] supervisor, the Codex requirements write) through the
# box's own `sudo` binary, so a custom image must ship one. The NOPASSWD rule
# matches Vercel's managed images. Root stays out of reach of Codex and the
# [run] entry (SKY-389, SKY-398): the parent starts every other command under
# `setpriv --no-new-privs`, and the kernel then ignores sudo's setuid bit, so
# the build fails without setpriv. The box user can write /app/.venv/bin, so
# root must never find a program there: secure_path sets root's own PATH here
# and not in the base image's sudoers. Root's PATH holds only root-owned
# folders, and a check before USER 1001 fails the build if the box user can
# change a program in them. Vercel's in-box agent starts `sudo` itself,
# without no_new_privs, and may find it by a PATH lookup. A planted
# /app/.venv/bin/sudo would then get root, so a root-only guard folder with a
# link to the real sudo comes first on the image PATH. Sandbox image builds
# only (--build-arg INCLUDE_SANDBOX_SUDO=1): API/worker images keep no root
# path.
ARG INCLUDE_SANDBOX_SUDO=false
RUN if [ "$INCLUDE_SANDBOX_SUDO" = "1" ] || [ "$INCLUDE_SANDBOX_SUDO" = "true" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends sudo \
        && rm -rf /var/lib/apt/lists/* \
        && printf '%s\n' \
            'Defaults always_set_home' \
            'Defaults !env_reset' \
            'Defaults !fqdn' \
            'Defaults secure_path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"' \
            'appuser ALL=(ALL) NOPASSWD:ALL' \
            > /etc/sudoers.d/sandbox \
        && chmod 0440 /etc/sudoers.d/sandbox \
        && visudo -cf /etc/sudoers.d/sandbox \
        && test -x /usr/bin/setpriv \
        && install -d -o root -g root -m 0755 /usr/local/libexec/skynet-path-guard \
        && ln -s /usr/bin/sudo /usr/local/libexec/skynet-path-guard/sudo; \
    fi

# AutoSaddler v2 needs Python 3.12+ and pins its own closure (pydantic, starlette,
# mcp, ...) apart from the backend's, so it also gets its own venv. The engine
# runs it as a child process of the worker with this interpreter
# (native_runtime.AUTOSADDLER_IMAGE_PYTHON, SKY-728), and the Continue check
# reports autosaddler_ready from it (SKY-645).
COPY core/service_gateway/optimization/blackbox/autosaddler_requirements.txt /opt/autosaddler/requirements.txt
RUN python -m venv /opt/autosaddler/venv \
    && /opt/autosaddler/venv/bin/python -m pip install --no-cache-dir --no-deps \
        -r /opt/autosaddler/requirements.txt \
    && /opt/autosaddler/venv/bin/python -c "import autosaddler.v2.core.engine"

# dspy.Flex serve-time dependency. An optimized Flex program ALWAYS executes
# its generated Python in a Deno/Pyodide WASM sandbox (dspy.PythonInterpreter
# shells out to `deno` on PATH) — even the un-optimized baseline runs through
# the interpreter — so the runtime image needs the deno binary plus a warm
# npm:pyodide cache (~40MB binary + ~14MB pyodide).
# DENO_DIR must match at build and run time so the runtime sandbox hits the
# cache primed here; it lives under /app so the chgrp/chmod below makes it
# group-0 writable for the runtime v8 code cache.
ARG DENO_VERSION=2.6.6
ENV DENO_DIR=/app/.deno
RUN umask 0002; \
        case "$(dpkg --print-architecture)" in \
            amd64) DENO_TARGET=x86_64-unknown-linux-gnu ;; \
            arm64) DENO_TARGET=aarch64-unknown-linux-gnu ;; \
            *) echo "unsupported arch for Deno: $(dpkg --print-architecture)" >&2; exit 1 ;; \
        esac \
        && curl -fsSL --retry 10 --retry-all-errors --retry-delay 2 --continue-at - \
            "https://github.com/denoland/deno/releases/download/v$DENO_VERSION/deno-$DENO_TARGET.zip" -o /tmp/deno.zip \
        && unzip -o /tmp/deno.zip -d /usr/local/bin \
        && rm /tmp/deno.zip \
        && chmod 0755 /usr/local/bin/deno \
        && if [ "$PKG_MANAGER" = "uv" ]; then PY=/app/.venv/bin/python; else PY=python; fi \
        && RUNNER_JS=$("$PY" -c 'import os, dspy.primitives.python_interpreter as m; print(os.path.join(os.path.dirname(m.__file__), "runner.js"))') \
        && deno cache "$RUNNER_JS"

# The setup agent's read-only GitHub repository tools (SKY-327). The version
# and checksums match GITHUB_MCP_VERSION in core/service_gateway/agents/github_mcp.py.
ARG GITHUB_MCP_VERSION=2.1.0
RUN case "$(dpkg --print-architecture)" in \
            amd64) GH_MCP_ARCH=x86_64; GH_MCP_SHA256=a442f9db287cea01008bcb55fe6bc0292270301046c3edbd1a8b22d6e4157b2b ;; \
            arm64) GH_MCP_ARCH=arm64; GH_MCP_SHA256=34d5a268f65cd1e9b7107fa976f3571ccd575f9df00cec489fec79a039923a22 ;; \
            *) echo "unsupported arch for github-mcp-server: $(dpkg --print-architecture)" >&2; exit 1 ;; \
        esac \
        && curl -fsSL --retry 10 --retry-all-errors --retry-delay 2 \
            "https://github.com/github/github-mcp-server/releases/download/v$GITHUB_MCP_VERSION/github-mcp-server_Linux_$GH_MCP_ARCH.tar.gz" \
            -o /tmp/github-mcp-server.tar.gz \
        && echo "$GH_MCP_SHA256  /tmp/github-mcp-server.tar.gz" | sha256sum -c - \
        && tar --no-same-owner -xzf /tmp/github-mcp-server.tar.gz -C /usr/local/bin github-mcp-server \
        && rm /tmp/github-mcp-server.tar.gz \
        && chmod 0755 /usr/local/bin/github-mcp-server

# Go and Rust, so a repository or a metric in these languages can build in a
# box (SKY-739). Sandbox image builds only (--build-arg INCLUDE_GO_RUST=1):
# API/worker images stay without the two large toolchains. Each toolchain has
# its own layer, under the VCR limit of 500 MB for each compressed layer.
# Root owns both trees, because the sudo check below follows the links in
# /usr/local/bin. The Rust archive is the official standalone installer: it
# installs only rustc, cargo and the standard library, with no rustup.
ARG INCLUDE_GO_RUST=false
ARG GO_VERSION=1.27.4
RUN if [ "$INCLUDE_GO_RUST" = "1" ] || [ "$INCLUDE_GO_RUST" = "true" ]; then \
        case "$(dpkg --print-architecture)" in \
            amd64) GO_ARCH=amd64; GO_SHA256=7226736c2339719cda28fbf3a54d71aa63bcefe376e98cef00034268dab24840 ;; \
            arm64) GO_ARCH=arm64; GO_SHA256=3392582988a273a87ab5043ee1b2c9c17a2c3c00580bf9326c47a2e0aaaeac92 ;; \
            *) echo "unsupported arch for Go: $(dpkg --print-architecture)" >&2; exit 1 ;; \
        esac \
        && curl -fsSL --retry 10 --retry-all-errors --retry-delay 2 \
            "https://go.dev/dl/go$GO_VERSION.linux-$GO_ARCH.tar.gz" -o /tmp/go.tar.gz \
        && echo "$GO_SHA256  /tmp/go.tar.gz" | sha256sum -c - \
        && tar --no-same-owner -xzf /tmp/go.tar.gz -C /usr/local \
        && rm /tmp/go.tar.gz \
        && ln -s /usr/local/go/bin/go /usr/local/bin/go \
        && ln -s /usr/local/go/bin/gofmt /usr/local/bin/gofmt \
        && go version | grep -Fq "go$GO_VERSION "; \
    fi
ARG RUST_VERSION=1.100.0
RUN if [ "$INCLUDE_GO_RUST" = "1" ] || [ "$INCLUDE_GO_RUST" = "true" ]; then \
        case "$(dpkg --print-architecture)" in \
            amd64) RUST_TARGET=x86_64-unknown-linux-gnu; RUST_SHA256=5fb0a7fff979867975f375e23687d265254ffc4129325351bb611c209519cd0b ;; \
            arm64) RUST_TARGET=aarch64-unknown-linux-gnu; RUST_SHA256=95dabd6b3a6c7114646e067a36f512cbbf03eb09bec8b0dbef454aa2c721c364 ;; \
            *) echo "unsupported arch for Rust: $(dpkg --print-architecture)" >&2; exit 1 ;; \
        esac \
        && curl -fsSL --retry 10 --retry-all-errors --retry-delay 2 \
            "https://static.rust-lang.org/dist/rust-$RUST_VERSION-$RUST_TARGET.tar.gz" -o /tmp/rust.tar.gz \
        && echo "$RUST_SHA256  /tmp/rust.tar.gz" | sha256sum -c - \
        && tar --no-same-owner -xzf /tmp/rust.tar.gz -C /tmp \
        && "/tmp/rust-$RUST_VERSION-$RUST_TARGET/install.sh" --prefix=/opt/rust --disable-ldconfig \
            --components="rustc,cargo,rust-std-$RUST_TARGET" \
        && rm -rf /tmp/rust.tar.gz "/tmp/rust-$RUST_VERSION-$RUST_TARGET" \
        && for BIN in rustc rustdoc cargo; do \
            ln -s "/opt/rust/bin/$BIN" "/usr/local/bin/$BIN" || exit 1; \
        done \
        && rustc --version | grep -Fq "rustc $RUST_VERSION " \
        && cargo --version | grep -Fq "cargo $RUST_VERSION "; \
    fi

COPY --chown=1001:0 . .

# Install the project itself. pip does an editable --no-deps install (every
# dependency is already present from the layer above); uv re-syncs now that the
# project source is in place.
RUN if [ "$PKG_MANAGER" = "pip" ]; then \
        umask 0002; \
        pip install --no-cache-dir --no-deps -e .; \
    else \
        umask 0002; \
        UV_PYTHON_DOWNLOADS=never uv sync --frozen; \
    fi

# SWE-agent 1.1.0's default edit tool runs `pip install tree-sitter==0.21.3
# tree-sitter-languages` at the start of each run, and its editor imports
# tree_sitter_languages with the python3 on PATH. Harness commands run with the
# runtime interpreter first on PATH, so the exact wheels go into it here: pip
# then finds them installed and does not go to the network (SKY-578). This
# step comes after the last uv sync because an exact sync removes packages
# that uv.lock does not list. Hashes: the cp312 manylinux wheels for amd64 and arm64.
RUN umask 0002; \
        if [ "$PKG_MANAGER" = "uv" ]; then PY=/app/.venv/bin/python; else PY=python; fi \
        && printf '%s\n' \
            'tree-sitter==0.21.3 --hash=sha256:af992dfe08b4fefcfcdb40548d0d26d5d2e0a0f2d833487372f3728cd0772b48 --hash=sha256:6a3e06ae2a517cf6f1abb682974f76fa760298e6d5a3ecf2cf140c70f898adf0' \
            'tree-sitter-languages==1.10.2 --hash=sha256:6d2f1cd1d1bdd65332f9c2b67d49dcf148cf1ded752851d159ac3e5ee4f4d260 --hash=sha256:15db3c8510bc39a80147ee7421bf4782c15c09581c1dc2237ea89cefbd95b846' \
            > /tmp/swe-agent-tree-sitter.txt \
        && "$PY" -m pip install --no-cache-dir --no-deps --require-hashes --only-binary :all: \
            -r /tmp/swe-agent-tree-sitter.txt \
        && rm /tmp/swe-agent-tree-sitter.txt \
        && "$PY" -c "from tree_sitter_languages import get_parser; get_parser('python')"

# The uv-script harnesses (Terminus, OpenHands SDK) resolve their pins from
# these wheels with uv --find-links (UV_HARNESS_WHEELS in harnesses/base.py).
# A harness step box has no network unless the user grants hosts, and a local
# box's read-only root refuses uv's cache lock, so a read-only wheel folder is
# the offline source (SKY-1112). Each set equals the module's _SCRIPT_PINS, and
# a test checks it. Each set resolves on its own, as uv resolves each harness.
# pip wheel also builds the few dependencies that ship only as an sdist.
RUN for PINS in "harbor==0.25.0 litellm==1.93.0 openai==2.24.0" \
        "openhands-sdk==1.61.0 openhands-tools==1.61.0 fastapi==0.136.3"; do \
        python -m pip wheel --no-cache-dir --disable-pip-version-check \
            --wheel-dir /opt/skynet-harness-wheels $PINS || exit 1; \
    done

# SWE-agent keeps its /root paths in its own install folder (SKY-1112), so the
# box user needs nothing in /root. /root stays root-owned, so UID 1001 cannot
# plant dotfiles that a root command reads. The build leaves group-writable
# caches in /root (umask 0002), so each top-level entry except the stock
# dotfiles closes to root. A recursive chmod would copy the 722 MB uv cache
# into this layer and pass the registry layer limit.
RUN find /root -mindepth 1 -maxdepth 1 ! -name .bashrc ! -name .profile -exec chmod go-rwx {} + \
    && chmod 0711 /root

ARG GIT_SHA=unknown

# Login shells must retain the same interpreter used to install the pinned dependencies.
# The sudo guard folder comes first, as on the image PATH below.
RUN printf '%s\n' 'export PATH="/usr/local/libexec/skynet-path-guard:/app/.venv/bin:$PATH"' > /etc/profile.d/skynet-runtime.sh

# Codex turns unified exec on unless a root-owned /etc/codex/requirements.toml
# turns it off (SKY-389). The image ships that file, so a Vercel box needs no
# root write. Codex runs as appuser with its own sandbox off, under
# no_new_privs, so it cannot use the sandbox image's sudo to rewrite the file.
# Keep the content equal to CODEX_REQUIREMENTS in
# core/service_gateway/optimization/blackbox/sandbox_runtime.py.
RUN install -d -o root -g root -m 0755 /etc/codex \
    && printf '[features]\nunified_exec = false\n' > /etc/codex/requirements.toml \
    && chown root:root /etc/codex/requirements.toml \
    && chmod 0644 /etc/codex/requirements.toml

# Root commands trust every program on root's PATH, so a sandbox sudo build
# fails if the box user (UID 1001, GID 0) can change one. /bin and /sbin link
# to /usr/bin and /usr/sbin here. A link is checked by its target, and a
# broken link fails the build. The check tests only the final target of a
# link, not the folders on the way. A build with PKG_MANAGER=pip and the sudo
# argument fails here by design; the sandbox image uses the default uv
# installer.
RUN if [ "$INCLUDE_SANDBOX_SUDO" = "1" ] || [ "$INCLUDE_SANDBOX_SUDO" = "true" ]; then \
        set -e; \
        open=$(find -L /usr/local/sbin /usr/local/bin /usr/sbin /usr/bin \( ! -user root -o -perm /022 \) -print); \
        if [ -n "$open" ]; then \
            echo "box user can change these root PATH entries:" >&2; \
            echo "$open" >&2; \
            exit 1; \
        fi; \
    fi

USER 1001

# The box user can write /app/.venv/bin. A PATH lookup of `sudo` by a process
# without no_new_privs must never find a box user program, so the root-only
# guard folder comes first. Images without INCLUDE_SANDBOX_SUDO have no such
# folder, and the box user cannot create it.
ENV PATH="/usr/local/libexec/skynet-path-guard:/app/.venv/bin:$PATH"
# sudo gives a root command its secure_path, without /app/.venv/bin. The root
# [run] supervisor gives this PATH back to the entry it starts as the box user.
ENV APP_ENTRY_PATH="$PATH"
ENV PYTHONUNBUFFERED=1
# The Go and Rust caches go to /tmp, because a local Docker box has a
# read-only root and only /tmp and /workspace are writable. GOTOOLCHAIN=local
# keeps the pinned Go: a go.mod that asks for a newer one fails instead of
# downloading it from proxy.golang.org during setup.
ENV GOCACHE=/tmp/go-build GOPATH=/tmp/go CARGO_HOME=/tmp/cargo GOTOOLCHAIN=local
ENV WORKER_CONCURRENCY=4
ENV WORKER_POLL_INTERVAL=2.0
ENV SKYNET_CODE_VERSION=$GIT_SHA
ENV LOG_LEVEL=INFO
# Containerized runs default to structured logs; override to "text" only
# when running the image interactively for debugging.
ENV LOG_FORMAT=json
# litellm uses its bundled cost map instead of fetching model_prices_and_context_window.json from GitHub on import.
ENV LITELLM_LOCAL_MODEL_COST_MAP=True
# Recommendation embeddings are served by an internal OpenAI-compatible API;
# no model weights are loaded inside the backend container.
# REMOTE_DB_URL must be set at runtime (e.g., via docker-compose or -e flag)
# ENV REMOTE_DB_URL=postgresql://user:password@host:5432/skynet

EXPOSE 8000

# One image, two roles: the API (default) and the standalone job worker
# (SERVICE_ROLE=worker, no HTTP). Both services deploy from this
# same Dockerfile; the env var picks the entrypoint so neither service needs
# a dashboard-only custom start command.
# Bind the platform-provided PORT when present (PaaS runtimes inject it and
# route edge traffic to it), else 8000. The command exports that port as
# API_PORT, which settings.port reads first, so settings.port and the
# generalist agent's derived MCP self-dial URL always match the bind, even when
# docker compose passes an API_PORT from backend/.env. The sh -c + exec keeps
# the process as PID 1 for clean SIGTERM handling.
# Python decides the bind, so local mode is read exactly as Settings reads it
# (any case, and backend/.env). It prints the checked loopback API_HOST in
# local mode and nothing otherwise. If the local-mode guard fails, the import
# fails too and the server refuses to start, so it never binds 0.0.0.0 in
# local mode.
# Uvicorn trusts X-Forwarded-For/-Proto only from FORWARDED_ALLOW_IPS; behind a
# load balancer, set it to the balancer's subnet CIDRs. Unset keeps uvicorn's
# own default (127.0.0.1).
CMD ["sh", "-c", "if [ \"$SERVICE_ROLE\" = \"worker\" ]; then exec python worker_main.py; else export API_PORT=\"${PORT:-8000}\"; LOCAL_HOST=$(python -c 'from core.config import local_bind_host; print(local_bind_host())' 2>/dev/null | tail -n 1); exec uvicorn main:app --host \"${LOCAL_HOST:-0.0.0.0}\" --port \"$API_PORT\" --proxy-headers --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS:-127.0.0.1}\"; fi"]
