# The machine of a web chat (SKY-1406). Vercel Sandbox starts it from the project's
# Vercel Container Registry, so build it for linux/amd64 and pin its digest in
# CHAT_SANDBOX_IMAGE. Steps: backend/SANDBOX_RUNTIME.md, "Web chat machine".
# Optimization runs never use this image.
FROM --platform=linux/amd64 docker.io/ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
ENV LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive

# Each group has its own layer, because VCR takes at most 500 MB for one compressed layer.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bzip2 ca-certificates curl file gh git git-lfs gnupg iproute2 jq less lsof nano openssh-client \
        procps ripgrep rsync sudo tmux unzip util-linux vim wget xz-utils zip \
        python3 python3-dev python3-pip python3-venv \
    && rm -rf /var/lib/apt/lists/*
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential clang cmake gdb libffi-dev libpq-dev libssl-dev ninja-build pkg-config zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        composer maven openjdk-21-jdk-headless php-cli php-curl php-mbstring php-pgsql php-sqlite3 php-xml php-zip \
        ruby-bundler ruby-dev ruby-full \
    && rm -rf /var/lib/apt/lists/*
# No service manager runs in the machine, so the two servers are installed and never started.
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-16 postgresql-client-16 redis-server \
    && rm -rf /var/lib/apt/lists/*
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        docker-buildx docker-compose-v2 docker.io fuse-overlayfs iptables \
    && rm -rf /var/lib/apt/lists/*

RUN fetch() { curl -fsSL --retry 5 --retry-all-errors "$1" -o /tmp/node.tar.xz; } \
    && fetch https://nodejs.org/dist/v22.24.0/node-v22.24.0-linux-x64.tar.xz \
    && echo "d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2  /tmp/node.tar.xz" | sha256sum -c - \
    && install -d /opt/node22 /opt/node24 \
    && tar --no-same-owner --strip-components=1 -xJf /tmp/node.tar.xz -C /opt/node22 \
    && fetch https://nodejs.org/dist/v24.24.0/node-v24.24.0-linux-x64.tar.xz \
    && echo "e18f625c59096773a08eabc889e41a9b44a265478ca3ad36441b66f8216dde17  /tmp/node.tar.xz" | sha256sum -c - \
    && tar --no-same-owner --strip-components=1 -xJf /tmp/node.tar.xz -C /opt/node24 \
    && rm /tmp/node.tar.xz \
    && export PATH="/opt/node22/bin:$PATH" \
    && npm install -g --prefix /opt/node22 \
        yarn@1.22.22 pnpm@12.30.1 eslint@10.17.0 prettier@3.10.3 @puppeteer/browsers@3.3.3 \
    && npm cache clean --force \
    && for program in node npm npx yarn pnpm eslint prettier; do \
        ln -s "/opt/node22/bin/$program" "/usr/local/bin/$program"; \
    done

# Chrome and its driver come from one release, because the driver refuses another version.
ARG CHROME_VERSION=159.0.8154.112
RUN apt-get update \
    && export PATH="/opt/node22/bin:$PATH" \
    && browsers install "chrome@$CHROME_VERSION" --install-deps --path /opt/browsers \
    && browsers install "chromedriver@$CHROME_VERSION" --path /opt/browsers \
    && ln -s "/opt/browsers/chrome/linux-$CHROME_VERSION/chrome-linux64/chrome" /usr/local/bin/google-chrome \
    && ln -s "/opt/browsers/chromedriver/linux-$CHROME_VERSION/chromedriver-linux64/chromedriver" \
        /usr/local/bin/chromedriver \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL --retry 5 --retry-all-errors https://go.dev/dl/go1.27.5.linux-amd64.tar.gz -o /tmp/go.tar.gz \
    && echo "174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91  /tmp/go.tar.gz" | sha256sum -c - \
    && tar --no-same-owner -xzf /tmp/go.tar.gz -C /usr/local \
    && rm /tmp/go.tar.gz \
    && ln -s /usr/local/go/bin/go /usr/local/go/bin/gofmt /usr/local/bin/

ARG RUST_VERSION=1.100.0
RUN name="rust-$RUST_VERSION-x86_64-unknown-linux-gnu" \
    && curl -fsSL --retry 5 --retry-all-errors "https://static.rust-lang.org/dist/$name.tar.gz" -o /tmp/rust.tar.gz \
    && echo "5fb0a7fff979867975f375e23687d265254ffc4129325351bb611c209519cd0b  /tmp/rust.tar.gz" | sha256sum -c - \
    && tar --no-same-owner -xzf /tmp/rust.tar.gz -C /tmp \
    && "/tmp/$name/install.sh" --prefix=/opt/rust --disable-ldconfig \
        --components=rustc,cargo,rust-std-x86_64-unknown-linux-gnu,rustfmt-preview,clippy-preview \
    && rm -rf /tmp/rust.tar.gz "/tmp/$name" \
    && ln -s /opt/rust/bin/* /usr/local/bin/

RUN get() { curl -fsSL --retry 5 --retry-all-errors "$1" -o "/tmp/$2" && echo "$3  /tmp/$2" | sha256sum -c -; } \
    && get https://services.gradle.org/distributions/gradle-9.9.4-bin.zip gradle.zip \
        b2e9488498a2495d12f499d55c9a16fc48b1961ef051d384e13276e333de9f9b \
    && get https://github.com/oven-sh/bun/releases/download/bun-v1.5.0/bun-linux-x64.zip bun.zip \
        a88270d43012c3dd0bf41f1977af753851c383b179c889ae1dba822c43533b8e \
    && get https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-unknown-linux-gnu.tar.gz uv.tar.gz \
        5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9 \
    && get https://github.com/mikefarah/yq/releases/download/v4.55.1/yq_linux_amd64 yq \
        6e92be74575f4a03255b0aff9f7fcba37071a26c955387d4f62ca21ed4e190e9 \
    && unzip -q /tmp/gradle.zip -d /opt \
    && ln -s /opt/gradle-9.9.4/bin/gradle /usr/local/bin/gradle \
    && unzip -qj /tmp/bun.zip '*/bun' -d /tmp \
    && install -m 0755 /tmp/bun /tmp/yq /usr/local/bin/ \
    && ln -s bun /usr/local/bin/bunx \
    && tar --no-same-owner --strip-components=1 -xzf /tmp/uv.tar.gz -C /usr/local/bin \
    && rm -rf /tmp/gradle.zip /tmp/bun.zip /tmp/uv.tar.gz /tmp/bun /tmp/yq

RUN for tool in poetry==2.5.3 black==26.12.0 mypy==2.5.0 pytest==9.2.0 ruff==0.17.8 conan==2.36.0; do \
        UV_TOOL_DIR=/opt/uv-tools UV_TOOL_BIN_DIR=/usr/local/bin UV_NO_CACHE=1 \
            uv tool install --python /usr/bin/python3 "$tool"; \
    done

# Vercel runs a command as the image's USER, and a `sudo: true` command through the machine's own sudo.
# Skynet starts each command of the agent with no_new_privs, so only Skynet's own root commands use this rule.
# The guard folder keeps a program of the agent's user from standing in for sudo. See backend/Dockerfile.
RUN useradd --uid 1001 --create-home --shell /bin/bash agent \
    && printf '%s\n' \
        'Defaults always_set_home' \
        'Defaults !env_reset' \
        'Defaults !fqdn' \
        'Defaults secure_path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"' \
        'agent ALL=(ALL) NOPASSWD:ALL' \
        > /etc/sudoers.d/sandbox \
    && chmod 0440 /etc/sudoers.d/sandbox \
    && visudo -cf /etc/sudoers.d/sandbox \
    && test -x /usr/bin/setpriv \
    && install -d -m 0755 /usr/local/libexec/skynet-path-guard \
    && ln -s /usr/bin/sudo /usr/local/libexec/skynet-path-guard/sudo \
    && install -d -o agent -g agent /workspace

# The Limited network of a chat lets only HTTPS pass (SKY-1408), and Ubuntu's own list uses plain HTTP.
RUN sed -i 's|http://|https://|' /etc/apt/sources.list.d/ubuntu.sources \
    && ! grep -r 'http://' /etc/apt/sources.list.d

COPY --chmod=0755 check-tools /usr/local/bin/check-tools

RUN open=$(find -L /usr/local/sbin /usr/local/bin /usr/sbin /usr/bin \( ! -user root -o -perm /022 \) -print); \
    if [ -n "$open" ]; then echo "the agent can change these root programs: $open" >&2; exit 1; fi

USER agent
WORKDIR /workspace
# The agent has no root, so global npm and pip packages go to its own home folder.
ENV HOME=/home/agent \
    NPM_CONFIG_PREFIX=/home/agent/.local \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    JAVA_HOME=/usr/lib/jvm/java-21-openjdk-amd64 \
    CHROME_BIN=/usr/local/bin/google-chrome \
    PATH=/usr/local/libexec/skynet-path-guard:/home/agent/.local/bin:/home/agent/go/bin:/home/agent/.cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

RUN check-tools
