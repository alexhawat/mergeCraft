# GitHub CLI runtime

Both Action images build GitHub CLI v2.105.0 from upstream commit
`e1219499a578b69e3437adaa31cd60614e23c802`.
Both builds verify the source archive checksum and use the digest-pinned
Go builder with `GOTOOLCHAIN=local`. Before compiling, `go mod edit` upgrades
the upstream `golang.org/x/net` pin from v0.62.0 to v0.64.0 and sets
`golang.org/x/crypto` to the required v0.60.0. The builders append the
checksums from `docker/gh.sum` to `go.sum` and compile with `-mod=readonly`.
This backport addresses CVE-2026-97044 and CVE-2026-97047 in x/net.

The runtime also pins npm 11.19.1's tarball independently of Node 22. Node's
bundled npm 10 and even npm 10.9.9 retain other vulnerable bundled libraries.
No agent-CLI lockfile dependencies are changed by this tooling update.

Python package installation in these images uses `uv pip` or `uv sync`.
Standalone pip and the `ensurepip` bootstrap are intentionally absent: pip
26.2.1 still vendors msgpack 1.1.2 and setuptools 70.3.0. Their findings are
from the base Python image, not mergeCraft's `uv.lock`. Removing those unused
copies avoids retaining or reintroducing vulnerable code; no scan waiver or
metadata suppression is used. Local CLI installations outside the Action
image are unchanged.

PR image validation builds both images without registry publishing or release
credentials, exercises the installed tools, and scans the actual image.
Release validation retains both Trivy JSON (package/layer attribution) and
SARIF; HIGH/CRITICAL fixed findings still fail the job. Both images are
scanned even when the first image has findings. A passing PR scan does not
prove release signing, attestation, promotion, or consumer-pin acceptance.

## Analyzer image: actionlint runtime

The actual PR image scan additionally found Go stdlib HIGH vulnerabilities in
the official actionlint 1.7.12 binary (Go 1.26.1). The latest upstream release
was still 1.7.12 on 2026-09-08. docker/Dockerfile.analyzers rebuilds unchanged source
`914e7df21a07ef503a81201c76d2b11c789d3fca` with the same pinned Go 1.26.8
toolchain as gh. Its source archive SHA256 is
`30a9b942aa2a9c5246d8434d3ad9ff010969d1d4510281c4d395e18665192e6e`.
The upstream go.mod/go.sum remain unchanged and the build uses `-mod=readonly`.
This affects the shipped analyzer image; the independent CI bootstrap binary
remains separately pinned by scripts/workflow_lint.sh.
