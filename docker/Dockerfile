# syntax=docker/dockerfile:1.7
# SPDX-License-Identifier: MIT
# Production Action image for mergeCraft (standalone BYOK runtime).
# Pins (W7 / D7): base + uv + node by digest; gh source by checksum;
# agent CLIs via docker/agent-clis lockfile (npm ci).
#
# Timestamp-normalised rebuilds (not bit-for-bit reproducible: apt packages outside
# the pinned set resolve from live mirrors): pass SOURCE_DATE_EPOCH and build with
#   docker buildx build --provenance=false --sbom=false \
#     --output type=docker,dest=out.tar,rewrite-timestamp=true ...
ARG SOURCE_DATE_EPOCH=1700000000

# Build the upstream gh release from its locked source.
# The archive, Go toolchain and dependency checksums are immutable inputs.
FROM --platform=$BUILDPLATFORM golang:1.27.5-bookworm@sha256:d4287285014a0f2664e06158c254c19ac707abbdc2120e66cf6a5b6b6d29ed8f AS gh-builder
ARG TARGETARCH
ENV GOTOOLCHAIN=local CGO_ENABLED=0
ADD --checksum=sha256:09bc3a29ab105e5cd36589550550ab6246711002b8f53a7237ce316e3482315c \
    https://codeload.github.com/cli/cli/tar.gz/e1219499a578b69e3437adaa31cd60614e23c802 /tmp/gh-source.tar.gz
WORKDIR /src/gh
# Backport the x/net fix for CVE-2026-97044 and its required x/crypto version.
COPY docker/gh.sum /tmp/gh.sum
RUN tar -xzf /tmp/gh-source.tar.gz --strip-components=1 -C /src/gh \
    && go mod edit -require=golang.org/x/net@v0.64.0 -require=golang.org/x/crypto@v0.60.0 \
    && cat /tmp/gh.sum >> go.sum \
    && GOOS=linux GOARCH=${TARGETARCH} go build -mod=readonly -trimpath -buildvcs=false \
        -ldflags="-s -w -X github.com/cli/cli/v2/internal/build.Version=2.105.0" \
        -o /out/gh ./cmd/gh

FROM python:3.14-slim-bookworm@sha256:b295aff0442bf828c71e01c8e6f4eab2076635fd84acc31099132efda6baffb7

ARG SOURCE_DATE_EPOCH
ARG SOURCE_REVISION=""
ENV SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH}
LABEL org.opencontainers.image.revision=${SOURCE_REVISION}

COPY --from=ghcr.io/astral-sh/uv:0.11.29@sha256:eb2843a1e56fd9e30c7276ce1a52cba86e64c7b385f5e3279a0e08e02dd058fc \
    /uv /usr/local/bin/uv

# Node 22 (node + npm) from the official image — no NodeSource installer pipe.
COPY --from=node:22-bookworm-slim@sha256:d649c27dae7ba0137b3cef5dd75baa422c08dc3d9e3fc0c23dfb172dc3cc6436 \
    /usr/local/bin/node /usr/local/bin/node
# npm's bundled dependencies are independently pinned; Node 22 still ships
# the vulnerable npm 10 bundle. No floating global installation is used.
ADD --checksum=sha256:9f58bff01604cb1b14008fef14dceb14d836a49225e45c6c2e37de3be3e707f0 \
    https://registry.npmjs.org/npm/-/npm-11.19.1.tgz /tmp/npm.tgz
# No npm release (11.x or 12.x) bundles a fixed brace-expansion, undici or tar
# yet, so each is replaced in place with the patched release, pinned by checksum.
# npm's own ranges accept brace-expansion ^5.0.5 and undici ^6.25.0. npm still
# pins tar ^7, which has no fixed release in that major, so node-tar 8 ships
# behind a stream-compatibility layer (docker/npm-tar-compat.cjs) that keeps
# pacote, libnpmdiff, node-gyp and npm's own pack output on tar 8. Drop these
# when npm ships the fixes.
ADD --checksum=sha256:ef8448ec78f20b692f04fa6d01f39b5ab34c66404bea3429f5a39c6c9e0be8b4 \
    https://registry.npmjs.org/brace-expansion/-/brace-expansion-5.0.12.tgz /tmp/brace-expansion.tgz
ADD --checksum=sha256:29c4b8e0b2d86cb8795571c1959012ce057a14ecfd34858335f47c31e770a04f \
    https://registry.npmjs.org/undici/-/undici-6.29.1.tgz /tmp/undici.tgz
ADD --checksum=sha256:eec70368f61a0017a50be754b767432b1d554c3b9a4acc4650c4e1968988b222 \
    https://registry.npmjs.org/tar/-/tar-8.0.2.tgz /tmp/tar.tgz
# npm 11.19.1 bundles http-cache-semantics 4.2.0 (CVE-2026-93750); npm's
# make-fetch-happen accepts ^4.1.1, so the fixed 4.3.0 replaces it in place.
# Drop this when the pinned npm bundles 4.3.0 or later.
ADD --checksum=sha256:d75e1e6a11587954da5e2f0e2b5c4b397a16d28cc2f7bdf64e9027fc2fe593ee \
    https://registry.npmjs.org/http-cache-semantics/-/http-cache-semantics-4.3.0.tgz \
    /tmp/http-cache-semantics.tgz
COPY docker/npm-tar-compat.cjs /tmp/npm-tar-compat.cjs
RUN rm -rf /usr/local/lib/node_modules/npm \
    && mkdir -p /usr/local/lib/node_modules/npm \
    && tar -xzf /tmp/npm.tgz --strip-components=1 -C /usr/local/lib/node_modules/npm \
    && rm -rf /usr/local/lib/node_modules/npm/node_modules/brace-expansion \
        /usr/local/lib/node_modules/npm/node_modules/undici \
        /usr/local/lib/node_modules/npm/node_modules/tar \
        /usr/local/lib/node_modules/npm/node_modules/http-cache-semantics \
    && mkdir /usr/local/lib/node_modules/npm/node_modules/brace-expansion \
        /usr/local/lib/node_modules/npm/node_modules/undici \
        /usr/local/lib/node_modules/npm/node_modules/tar \
        /usr/local/lib/node_modules/npm/node_modules/http-cache-semantics \
    && tar -xzf /tmp/brace-expansion.tgz --strip-components=1 \
        -C /usr/local/lib/node_modules/npm/node_modules/brace-expansion \
    && tar -xzf /tmp/undici.tgz --strip-components=1 \
        -C /usr/local/lib/node_modules/npm/node_modules/undici \
    && tar -xzf /tmp/tar.tgz --strip-components=1 \
        -C /usr/local/lib/node_modules/npm/node_modules/tar \
    && tar -xzf /tmp/http-cache-semantics.tgz --strip-components=1 \
        -C /usr/local/lib/node_modules/npm/node_modules/http-cache-semantics \
    && mkdir -p /usr/local/lib/node_modules/npm/node_modules/tar7compat \
    && cp /tmp/npm-tar-compat.cjs \
        /usr/local/lib/node_modules/npm/node_modules/tar7compat/index.js \
    && printf '{"name":"tar7compat","version":"1.0.0","main":"index.js"}\n' \
        > /usr/local/lib/node_modules/npm/node_modules/tar7compat/package.json \
    && for f in node_modules/pacote/lib/fetcher.js node_modules/pacote/lib/dir.js \
        node_modules/node-gyp/lib/install.js node_modules/libnpmdiff/lib/untar.js \
        node_modules/libnpmdiff/lib/tarball.js lib/utils/tar.js \
        lib/commands/stage/download.js; do \
        sed -i "s/require('tar')/require('tar7compat')/" \
            "/usr/local/lib/node_modules/npm/$f"; \
    done \
    && ln -sf ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && rm /tmp/npm.tgz /tmp/brace-expansion.tgz /tmp/undici.tgz /tmp/tar.tgz \
        /tmp/http-cache-semantics.tgz /tmp/npm-tar-compat.cjs

# uv is the supported Python package installer in this image. Even pip's
# latest release vendors vulnerable msgpack/setuptools; remove that unused
# installer and its ensurepip bootstrap copy rather than suppress the scan.
RUN uv pip uninstall --python /usr/local/bin/python pip \
    && rm -rf /usr/local/lib/python3.14/ensurepip

COPY --from=gh-builder /out/gh /usr/bin/gh
COPY --from=gh-builder /src/gh/LICENSE /usr/share/doc/gh/LICENSE

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/mergecraft/.venv/bin:${PATH}" \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    NPM_CONFIG_CACHE=/tmp/npm-cache \
    NODE_OPTIONS=--disable-warning=ExperimentalWarning

# The action runs as root in an ephemeral CI container; Claude Code treats this
# as a sandbox context. Scoped to the image, so local `mergecraft diff-review`
# (non-root) is unaffected.
ENV IS_SANDBOX=1

# Official python:3.14-slim-bookworm last rebuilt 2026-09-01 still ships
# libpcre2-8-0 10.42-1. Debian DLA-4772-1 / bookworm-security has the
# HIGH fixes (CVE-2026-86145, CVE-2026-89157, CVE-2026-89161). It also ships
# openssl/libssl3 3.0.20-1~deb12u2, which bookworm-security supersedes for
# CVE-2026-84782; both are pinned so the image cannot drift back. apt 2.6.1 is
# vulnerable to CVE-2026-109518 (DLA-4880-1, HIGH: an on-path mirror can make a
# retried download install an unverified package); bookworm-security ships
# 2.6.2, pinned the same way. The base also ships libpam* 1.5.2-6+deb12u2,
# vulnerable to CVE-2025-6020 (HIGH: pam_namespace path traversal to local
# root); 1.5.2-6+deb12u3 fixes it, and all four PAM packages are pinned
# together so their exact-version dependencies resolve. libzstd1 and zlib1g
# from the slim base lag bookworm-security (CVE-2026-124851, CVE-2026-85091).
# The base's util-linux packages (2.38.1-5+deb12u3) are vulnerable to
# CVE-2026-53613 (HIGH); bookworm-security ships 2.38.1-5+deb12u4, pinned for
# all eight binary packages built from util-linux so they move together. Drop
# these pins once the pinned base digest carries deb12u4. The base's shadow
# packages (login/passwd 1:4.13+dfsg1-1+deb12u2) are vulnerable to
# CVE-2026-150246; bookworm-security ships 1:4.13.1+dfsg1-0+deb12u1, pinned
# together. Drop these pins once the base carries the fixed shadow release.
RUN apt-get update -qq \
    && apt-get install -qq -y --no-install-recommends \
        apt=2.6.2 \
        bsdutils=1:2.38.1-5+deb12u4 \
        ca-certificates \
        curl \
        git \
        iproute2 \
        iptables \
        jq \
        libapt-pkg6.0=2.6.2 \
        libblkid1=2.38.1-5+deb12u4 \
        libmount1=2.38.1-5+deb12u4 \
        libpam-modules=1.5.2-6+deb12u3 \
        libpam-modules-bin=1.5.2-6+deb12u3 \
        libpam-runtime=1.5.2-6+deb12u3 \
        libpam0g=1.5.2-6+deb12u3 \
        libpcre2-8-0=10.42-1+deb12u2 \
        libsmartcols1=2.38.1-5+deb12u4 \
        libssl3=3.0.22-1~deb12u2 \
        libuuid1=2.38.1-5+deb12u4 \
        libzstd1=1.5.4+dfsg2-5+deb12u1 \
        zlib1g=1:1.2.13.dfsg-1+deb12u1 \
        login=1:4.13.1+dfsg1-0+deb12u1 \
        mount=2.38.1-5+deb12u4 \
        openssh-client \
        openssl=3.0.22-1~deb12u2 \
        passwd=1:4.13.1+dfsg1-0+deb12u1 \
        procps \
        sudo \
        unzip \
        util-linux=2.38.1-5+deb12u4 \
        util-linux-extra=2.38.1-5+deb12u4 \
    && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
        /var/log/alternatives.log /var/cache/ldconfig /var/cache/apt /tmp/*

# Claude Code / Codex / Gemini / OpenCode CLIs — lockfile-pinned (Cursor is
# API-only, no CLI to pin). Installed under /opt/agent-clis with bins on PATH
# for the unprivileged `mergecraft` runtime user.
#
# @opencode/cli (OpenCode 2.x) backs the `opencode` agent, which resolve_runtime_agent() picks for
# every model whose provider is not anthropic/openai/google/cursor. Without it
# that path raised FileNotFoundError, so no third-party OpenAI-compatible
# provider was reachable at all.
COPY docker/agent-clis/package.json docker/agent-clis/package-lock.json /opt/agent-clis/
RUN cd /opt/agent-clis \
    && npm ci \
    && ln -sf /opt/agent-clis/node_modules/.bin/claude /usr/local/bin/claude \
    && ln -sf /opt/agent-clis/node_modules/.bin/codex /usr/local/bin/codex \
    && ln -sf /opt/agent-clis/node_modules/.bin/gemini /usr/local/bin/gemini \
    && ln -sf /opt/agent-clis/node_modules/.bin/opencode /usr/local/bin/opencode \
    && claude --version \
    && codex --version \
    && gemini --version \
    && opencode --version \
    && rm -rf /tmp/npm-cache /root/.npm /root/.codex /root/.gemini \
        /tmp/node-compile-cache /tmp/* /var/cache/ldconfig

WORKDIR /opt/mergecraft

COPY pyproject.toml uv.lock README.md ./
COPY scripts/package.json scripts/package-lock.json ./scripts/
RUN cd scripts \
    && npm ci --ignore-scripts --no-audit --no-fund \
    && rm -rf /tmp/npm-cache /root/.npm
COPY scripts/hatch_build.py ./scripts/hatch_build.py
COPY src/mergecraft ./src/mergecraft
COPY evals/cases/adversarial/ ./evals/cases/adversarial/
COPY evals/corpora/recall_pass_corpus.json ./evals/corpora/recall_pass_corpus.json
# The wheel force-includes integrations/opencode as mergecraft/data/opencode, so
# the build context must carry it or `uv sync` cannot resolve the Hatch path.
COPY integrations/opencode ./integrations/opencode

# ``--extra tracing`` installs logfire + the OpenTelemetry SDK/exporter. Without
# it the sink factory degrades a ``logfire`` / ``otel`` sink to ``NullSink``
# with a warning (src/mergecraft/tracing/sinks.py), so an Action run wired with
# ``tracing-to: logfire`` would silently export nothing. The extra is exact-pinned
# in pyproject and covered by ``uv.lock``, so ``--frozen`` still applies.
RUN uv sync --frozen --no-dev --extra tracing --extra agents \
    && useradd -m -u 10001 -s /bin/bash mergecraft \
    && python -m compileall -q /opt/mergecraft \
    && rm -f /opt/mergecraft/.venv/lib/python3.14/site-packages/mergecraft_action-*.dist-info/uv_cache.json \
    && sed -i '/uv_cache\.json/d' \
        /opt/mergecraft/.venv/lib/python3.14/site-packages/mergecraft_action-*.dist-info/RECORD \
    && rm -rf /root/.cache/uv /tmp/* \
    && if ! command -v setpriv >/dev/null || ! getent passwd mergecraft >/dev/null; then \
        echo "FATAL: privilege drop unavailable (setpriv or mergecraft user missing)" >&2; exit 1; \
    fi

# The container build has no .git directory. Stamp only the source S, never
# the future manifest commit C or this image's own digest D.
RUN SOURCE_REVISION="${SOURCE_REVISION}" python - <<'PYTHON'
import os
import pathlib
import re

value = os.environ["SOURCE_REVISION"]
if value and not re.fullmatch("[0-9a-f]{40}", value):
    raise ValueError("invalid source revision")
pathlib.Path("src/mergecraft/_build_metadata.py").write_text(
    "__commit__: str | None = " + repr(value or None) + "\n"
)
PYTHON

COPY docker/docker-entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Runs as root (no USER directive). A GitHub Docker Action mounts
# GITHUB_OUTPUT / GITHUB_ENV / GITHUB_WORKSPACE owned by the host runner uid; a
# non-root container user cannot write those file-commands (set_output → EACCES)
# nor operate on the runner-owned checkout (git "dubious ownership"). Root is the
# norm for Docker actions; the agent is still sandboxed via the shell/push inputs.
#
# The runtime tree under /opt/mergecraft stays root-owned. The root orchestrator
# imports that tree lazily during the run, so the agent user must not be able to
# rewrite it — a recursive chown to `mergecraft` would hand the agent's own
# sandbox target the authority to replace the runtime it is dropped from. The
# agent user owns only its own HOME (/home/mergecraft, created by `useradd -m`),
# which is where its caches resolve. Bytecode under /opt/mergecraft is compiled
# at build time (`python -m compileall -q /opt/mergecraft`) so a process dropped
# to the agent user never tries to write `__pycache__` into the root-owned tree.
ENTRYPOINT ["/entrypoint.sh"]
CMD ["--help"]
