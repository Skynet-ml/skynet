# Protected optimizer deployment

Build `backend/Dockerfile` from the same source and dependency lock as the API/worker deployment. The image contains the offline dependencies; wizard execution does not install missing built-in packages. Secrets belong in the trusted parent environment, never the image. `.dockerignore` excludes `.env*`.

## Vercel images

Push a **linux/amd64** image to the selected project's Vercel Container Registry (VCR), wait for its repository state to become **Ready**, and resolve the immutable digest. Set `VERCEL_SANDBOX_IMAGE` to that verified image. It must contain `@sha256:` followed by the complete 64-character digest. Configure `VERCEL_TOKEN`, `VERCEL_TEAM_ID`, and `VERCEL_PROJECT_ID` only on the parent. A GHCR reference or a mutable `:latest` tag is not a protected runtime profile.

When extending a VCR image with zstd layers, publish through the Vercel CLI’s OCI Buildx exporter. Preserve the original compression media types when reusing layers; legacy Docker pushes can relabel zstd blobs as gzip. Verify a real sandbox command after publication even when the image is Ready.

Build the sandbox image with `--build-arg INCLUDE_SHINKA_EVOLVE=1 --build-arg INCLUDE_SANDBOX_SUDO=1 --build-arg INCLUDE_GO_RUST=1`. Build the worker image with `--build-arg INCLUDE_SHINKA_EVOLVE=1` too, because the ShinkaEvolve engine runs in the worker. Vercel runs commands as the image's `USER` (`appuser`, UID 1001) and runs a `sudo: true` command through the box's own `sudo` binary. The sandbox image ships `sudo` with a NOPASSWD rule for `appuser`, as Vercel's managed images do, because the `[run]` supervisor needs root. Only the parent's own `sudo: true` commands reach root. The Vercel provider starts every non-root command through `/usr/bin/setpriv --no-new-privs --inh-caps=-all --ambient-caps=-all`, so the box image must have `/usr/bin/setpriv`. Vercel starts every command with all Linux capabilities in its ambient set, so without the drop the non-root box user could write root-owned files such as `/etc`, `/usr/bin` and the standard library (SKY-901). Every image built from `backend/Dockerfile` has `/usr/bin/setpriv` (util-linux). On an image without it, each command fails; no command runs without the block. Every process that command starts keeps the Linux `no_new_privs` flag, and the kernel then ignores the setuid bit of `sudo`. So Codex, which runs as `appuser` with its own sandbox off, cannot rewrite `/etc/codex/requirements.toml` (SKY-389), and the `[run]` entry cannot get root (SKY-398). The sandbox image build fails when `/usr/bin/setpriv` is missing. API/worker images ship no `sudo`. The image build writes the requirements file root-owned and mode 0644, and the parent only reads it back before Codex starts. Only a box that lacks the file, such as the local Docker box with its empty `/etc/codex` mount, gets the root write; on a Vercel image without the file, the root write runs through the image's `sudo`, and an image without `sudo` fails Codex setup closed.

Code from before the sudo image starts user code as plain `bash`, without `no_new_privs`. On the sudo image, the box's NOPASSWD `sudo` then gives that user code root. To roll out, deploy this code to every worker first, and only then pin the sudo image in `VERCEL_SANDBOX_IMAGE`. To roll the code back to a commit before the sudo image, do these steps in this order:

1. Pin a no-sudo image in `VERCEL_SANDBOX_IMAGE` again.
2. Cancel or wait out the runs that use the sudo image. A run keeps the first image it opens, and a resume reuses it.
3. Then deploy the older code.

Vercel does not execute Docker `CMD` or `ENTRYPOINT`; Skynet starts each command explicitly. `WORKDIR` is honored. The engine does not run in the image: the worker runs it. Boxes run the repository setup (one setup box for each run makes the after-setup state, `core/sandbox/snapshots.py`), scorer dependency resolution, step commands, scorers, metrics and stages. A box can also run the guest runner, such as the outer box of a paid Continue check, a debug preview or a completed-run interaction. A guest runner box runs the image's own `/app` copy of the backend with the image's Python and dependencies, and the parent ships only the request. The two share one contract, `SANDBOX_PROTOCOL` in `core/worker/sandbox_protocol.py`, covering the request and event shapes; bump it whenever either changes, including an added request field, which an older image's models drop without an error (`core/worker/tests/test_sandbox_protocol.py` pins the request shapes per protocol). Before sending a request, the worker reads the image's own protocol from that module and refuses an image that lacks it (built before it existed) or speaks another one, asking for a rebuild. Worker dependency or Python updates never block a sandbox. A run records the image it first opens on the job (`sandbox_image`), and every later box for that run, including a box after a resume or a redeploy, boots from that image. Rebuild and re-pin the image to ship image changes to new runs. Image publication and dependency installation alone do not establish that a live setup check succeeded. [Vercel image documentation](https://vercel.com/docs/sandbox/concepts/images)

Keep runtime networking disabled. The parent owns model dispatch, sandbox controls, credentials, cumulative budget reservations, and final usage settlement. Guests use separate scoped capabilities through the stdout/file mailbox. Anthropic Messages, Chat Completions, and the bounded stateless Responses path share this metered dispatch boundary.

Every run uses the engine loop (`core/worker/engine_loop.py`, hosted by `core/worker/loop_host.py`) and keeps no box alive for the whole job. The worker runs the engine loop and its model calls with no box open. Each engine command opens one box for one step, commits that step to the step log, and the box then stops. Each call of the run's repository scorer is one `evaluate` step (`blackbox/repo_scorer.py`). That step opens its own candidate box, its own metric box, and one box for each `[target.<name>]` stage (see Repository scoring boxes). The metric box gets the metric files, the case, its model route, the candidate box's output, and the parent's answers to the metric's stage calls, `[services.<name>]` requests and MCP server calls. The metric box never gets the candidate tree, so no candidate code reaches the metric. A resume replays the step log: each committed step gives its recorded result, with no model call and no box, and real work starts again at the first new step. Each paid Continue check runs in one outer box (`blackbox/preflight.py`). The outer box asks the API process (the trusted parent) to score, and the parent opens the scorer boxes (`core/api/preflight_execution.py`). A fresh wizard path has two Continue checks (Evaluation and Optimization) plus the submitted run; matching evidence retries reuse the completed check rather than opening another session. Python scorers also use one dependency-resolution session when a matching lock is unavailable, before the full readiness check. The runtime estimate includes this additional setup session.

## Web chat machine

A web chat's sandbox can use its own image (SKY-1406). `backend/chat-sandbox/Dockerfile` installs the languages, tools, databases, browser and Docker that each chat has. Optimization runs never use this image.

1. Build it: `docker buildx build --platform linux/amd64 backend/chat-sandbox`. The last build step runs `check-tools`, which runs the version command of each tool. The build fails when one is missing.
2. Push it to the project's VCR and wait for **Ready**.
3. Add the key `CHAT_SANDBOX_IMAGE` with the digest reference to the app secret `skynet/<environment>/app`. Do this before step 4. ECS does not start a task that names a key that is not in the secret, so the wrong order stops new tasks.
4. Add `CHAT_SANDBOX_IMAGE` to the Terraform key list and apply. For one environment, use `app_secret_keys_extra` in `infra/terraform/environments/<environment>/main.tf`. For both, use `backend_only_secret_keys` in `infra/terraform/modules/environment/secrets.tf`; then each environment's secret needs the key first.
5. For a later digest, change the value in the secret and deploy again. A running task keeps the old value.

The key is not in Terraform now. Without step 4 the backend does not get the value, and a chat uses `VERCEL_SANDBOX_IMAGE` with no error. That image has no Docker and lacks many of the tools.

A new digest rebuilds each saved environment copy at its next use, because the image is part of the copy's key. PostgreSQL and Redis are installed but do not run. Skynet starts only the Docker daemon.

### Network of a chat sandbox

Each chat environment has a network level (SKY-1408). `core/service_gateway/agents/chat_network.py` turns the level into the box's policy, for the start, for the setup box and for each live change. Its `DEFAULT_NETWORK_LEVEL` is the level of a new environment. The form has the same default in `ChatEnvironmentDialog.tsx`.

- **None.** No outside access.
- **Limited.** The user's hosts, and with "Allow package managers" the exact hosts of `PACKAGE_MANAGER_HOSTS`. Never add a wildcard for cloud storage to that list.
- **Full.** All public hosts.
- **Every level.** Private, link-local and metadata addresses are denied by subnet, so a host name that resolves to one is blocked too. The list is IPv4 only: Vercel refuses to start a box with an IPv6 range, and its boxes have no IPv6 route.
- **HTTPS only at Limited.** Vercel's firewall reads the host from the TLS name, so it blocks plain HTTP. The chat image's own apt sources use HTTPS. An `apt-get` in a user's Dockerfile or image with `http://` sources needs Full or HTTPS sources. HTTPS sources also need CA certificates in the base image. `ubuntu` and `debian` images have none: copy the box's `/etc/ssl/certs/ca-certificates.crt` into the build context, and `COPY` it to the same path before apt runs.
- **Changes.** An open box takes a new level, host or network secret before its next command, or within about 45 seconds. A box that does not take it loses its network, and ends when that fails too.
- **Network secrets.** The firewall adds the header outside the box. The value never enters the box's environment, files or setup image. No run can read such a secret.

### Traffic reserve

Skynet reserves `SANDBOX_NETWORK_BYTES_CAP` of traffic for each box before it opens. A chat box and a run box stop when they reach it. The chat saves its files and continues with the next message in a new box. A run ends as a normal budget stop and keeps its committed steps.

Vercel has no traffic limit for a box, so Skynet reads the count about every 30 seconds. Traffic between two reads can pass the reserve. Skynet pays it, never the user. For a run box, the settlement stores it as `unbilled_network_bytes` and logs a warning. If a stop fails, the provider code closes the network and tries again until Vercel confirms the stop or the funded lifetime ends.

## Local Docker sandbox (local mode)

With `APP_LOCAL_MODE=1` (the Mac app), the protected parent opens its boxes as containers on the local Docker daemon instead of Vercel microVMs. The async Docker provider in `core/sandbox/providers/docker.py` implements the same `SandboxEnvironment` contract as the Vercel provider, and the sync bridge in `blackbox/sandbox_runtime.py` opens both, so the model mailbox, the sandbox broker and the guest protocol do not change. Hosted deployments (local mode off) still accept only Vercel.

- **Image.** `APP_LOCAL_SANDBOX_IMAGE` holds a local image id (`sha256:<64 hex>`), built from `backend/Dockerfile` and read with `docker image inspect --format '{{.Id}}'`. In local mode only this bare id is accepted as the deployment image; a user image pinned by registry digest is also accepted (see User images). The Dockerfile builds natively for `linux/arm64` on Apple silicon (see Image platforms). The Mac app still builds it with `--platform linux/amd64` and runs it under Rosetta, until SKY-876 (Mac app job boxes in Apple container VMs) switches it to arm64.
- **CLI.** `APP_DOCKER_BIN` selects the Docker CLI (default `docker`). OrbStack works through the same CLI.
- **Isolation.** Each box runs `docker run -d --rm --init --network none --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 1024 --cpus <vcpus> --memory <vcpus × 2048>m`, with no published ports. Only the tmpfs mounts `/workspace` (the working directory and `HOME`) and `/tmp` are writable. The box's only process is `sleep <lifetime>`, so the container and every command in it end at the wall-time limit. Commands run through `docker exec` in their own process group, and a timeout kills that whole group.
- **Streaming.** Command output is read line by line while the command runs, so the model mailbox answers guest model requests mid-command. File writes use a separate `docker exec` with a tar stream and can run beside an in-flight command.
- **Setup boxes and registries.** A box that needs package registries during setup (`allowed_hosts`, set to `PACKAGE_REGISTRY_HOSTS`) never joins Docker's `bridge`: on Docker Desktop that network reaches services that listen only on the Mac's loopback, through `host.docker.internal` (192.168.65.254), and the internet at large. Instead the box gets its own `docker network create --internal` network with no route to the internet or to the Mac's loopback. That network's gateway address is the Docker VM itself, so services that listen on the VM (for example rpcbind on port 111) stay reachable from the box. Its only way to the internet is an egress proxy sidecar (`docker_egress_proxy.py`, standard library only) that runs on the box's own image, joins that network and `bridge`, and runs with a read-only root, no capabilities and user 65534. The box reaches it through `HTTPS_PROXY`/`HTTP_PROXY` (both cases, plus `npm_config_https_proxy`/`npm_config_proxy`), which pip, uv, npm, yarn, cargo, go and git read. The proxy tunnels only `CONNECT <exact allowlisted host>:443`, and only when every address the host resolves to is public; it then connects to that checked address. It refuses any other host or port, any plain HTTP request, raw IPs, and names that resolve to the Docker host range, private, loopback or link-local addresses. A tool that ignores the proxy variables finds no route and fails. When the workspace switches the box offline, it disconnects the box, probes that the hosts are unreachable, and removes the proxy and the network.
- **Labels.** Every box, egress proxy and setup network has `skynet=blackbox` and `skynet.job=<owner>`. When a job ends abnormally, the worker removes the job's leftover containers by the `skynet.job` label and then its networks. A killed backend runs no such cleanup: `--rm` and the `sleep` lifetime remove the box and its proxy, but the setup network stays, and each one holds a /16 of Docker's address pool. So in local mode the worker removes every `skynet=blackbox` network with no attached container when it starts. It skips networks younger than 5 minutes, because a box that is still opening has a network with no container yet, maybe in another worker or backend on the same Docker daemon. It logs a failure and goes on. The desktop shell's quit sweep removes containers by the `skynet.job` label only, not networks.
- **Cost.** Local boxes are never billed: no Vercel quote, no budget reservation, and `runtime_cost_profile(..., "docker")` reports zero bounds.
- **Preflight.** `docker_sandbox_unavailable_reason` reports `sandbox.docker_unavailable` when the CLI is missing or the daemon does not answer, and `sandbox.docker_image_missing` when the image id is unset or not present.

Known gaps against Vercel: the setup box's egress has no byte cap (Vercel's `SANDBOX_NETWORK_BYTES_CAP`), and the proxy allows port 443 only. The box and command environment reach each command over stdin, never as `docker` arguments, because the box environment can hold the gateway key. tmpfs pages count toward the container's memory limit.

## Local Apple container network (SKY-878)

With `APP_LOCAL_SANDBOX_PROVIDER=apple_container`, the local boxes are Apple `container` VMs (`core/sandbox/providers/apple_container.py`). The provider has the same two network modes as the Docker box. It has no open mode, so `AsyncBridgeRuntime.open` refuses a box that asks for open egress, on every open path. Local-folder runs use the provider that `APP_LOCAL_SANDBOX_PROVIDER` selects, in the backend and in the wizard.

- **Deny all.** The box runs with `container run --network none --no-dns`. `none` is the CLI's reserved name for no network attachment (container 1.7.1, `NetworkClient.noNetworkName`). The VM has loopback only. `--no-dns` writes no DNS configuration.
- **Allowlist.** The box gets its own network, `container network create --internal <name>-net`, with the `skynet` and `skynet.job` labels. `--internal` makes a vmnet host-only network (`VMNET_HOST_MODE`), which has no route to the internet. The Mac holds the network's gateway address (`container network inspect`, `status.ipv4Gateway`). After the VM answers, the backend starts `docker_egress_proxy.py` with `--host <gateway> --peer <subnet>` as a child process on the Mac (`core/sandbox/local_egress_proxy.py`). The gateway and `status.ipv4Subnet` come from the same inspect. The proxy closes a client from outside the subnet before it reads anything, so a box on another network cannot use it. The gateway must be private and not `0.0.0.0`. The proxy has the same checks as the Docker sidecar: `CONNECT` to an exact allowlisted host on port 443, and public addresses only. Every command in the box gets `HTTPS_PROXY`, `HTTP_PROXY` and the npm proxy variables. Each request goes into the run record as an `egress` call, within the caps of `egress_record.py`.
- **Lifetime.** The proxy exits when the backend closes its stdin, and when the box lifetime ends. A stop stops the proxy, records its log, removes the container, then deletes the network. A failed start does the same cleanup before the error goes on.
- **macOS.** A network other than the default needs macOS 26. On an older Mac the network create fails, so an allowlist box does not start. A deny-all box starts on any supported Mac.

Gaps:

- Code in an allowlist box can reach a Mac service that listens on every interface, through the gateway address. A Docker Desktop box cannot, because its gateway is inside the Docker VM.
- Nothing sweeps Apple container networks. A killed worker leaves its network until someone deletes it (`container network delete`). The SKY-1128 local sweep must cover networks too. Its VMs stop when their lifetime ends.
- A killed `network create` client is handled: the box looks for the network for `late_run_seconds` and deletes it when it appears.
- Unverified risk: when the Mac forwards IP packets (for example with Internet Sharing or a VPN that turns on forwarding), an allowlist VM may reach an IP address directly and go around the proxy. No test shows this on a Mac. `test_real_vms_reach_no_ip_directly_and_listed_hosts_only_through_the_proxy` checks it on a real Mac; it runs only with the `container` CLI on `PATH` and `SKYNET_APPLE_CONTAINER_E2E=1`. Every other test uses a fake CLI.

## User images (SKY-889)

A box can start from a user image instead of the deployment image. A user image is a `name@sha256:<64 hex>` reference in a neutral OCI registry, plus optional (username, password) pull credentials. A box with no user image starts exactly as before. A user image must match one strict reference grammar, `[host/]path@sha256:<64 hex>` (`digest_image` in `providers/docker.py`). It refuses a leading `-`, so the reference can never be a CLI option, and any `@` or user info before the digest. The image builder and its registry are SKY-888 (build and store user images); this part takes only the reference and the credentials.

- **Protected execution.** `bind_protected_sandbox` accepts an `image` that is the deployment's own immutable reference, as before. A user image comes as `source_image` instead, and it needs `user_image_repository` (the owner's repository in the SKY-888 registry). The bind fails closed: a `source_image` with no owner repository, or next to an `image`, raises `UnpricedOperationError`. The user image must lie under that repository, pinned by digest (`trusted_user_image(image, repository)`). This holds in local mode too, although its deployment image is a bare `sha256:` id. A mutable tag, a short digest, another owner's repository, another host (for example `10.0.0.5:5000/x@sha256:...`) or a reference outside the strict grammar raises `UnpricedOperationError`. With no `image`, the deployment image is used, as before.
- **Vercel.** Vercel Sandbox starts only from its own registry (VCR). `VercelEnvironment(source_image=..., pull_credentials=..., copy_image=...)` first calls the injected copier, which copies the image into VCR and returns the copy's digest reference. The box is then priced and created from that copy. The copy runs before the box's own reservation, with a limit of `COPY_TIMEOUT` (1 hour). The provider also needs `user_image_repository` and refuses an image outside it. Each process copies one source digest into one Vercel team and project once for each owner repository. The cache key is the source image, the owner repository, and the Vercel team and project. It holds no credentials, because the run's pull token renews about every 45 minutes. Boxes of the same owner share one copy, also when their credentials are different. Another owner copies again. Later boxes with the same key reuse the copy, and boxes that start at the same time wait for one copy. Each waiter is shielded: a cancel of one box does not stop the copy for the others. The copy is cancelled only when its last waiter leaves. A failed or cancelled copy is not kept. A failed copy, a time-out or a result that is not pinned by digest raises `ImageCopyError`, a `SandboxInfraError`, and no box is reserved or created. Its message names only the error type, because a copier message can echo the credentials. A box from a snapshot skips the copy. A user image with no copier raises `SandboxFatalError`. The copier is `VcrCopier` (`core/sandbox/vcr_copy.py`, SKY-898). The worker has no Docker daemon, so it copies with plain OCI Distribution calls. It reads the manifest and blobs from the source registry with the pull credentials and pushes them to `vcr.vercel.com/<team>/<project>/user-<owner>` by digest. VCR takes HTTP Basic auth as `oidc` with a project OIDC token from `POST /projects/<id>/token`, the same token that `vercel vcr login` gets. Blobs that VCR already holds are skipped. An index copies only its linux/amd64 image, so the copy has that image's digest. The copier waits until VCR no longer lists the image as `preparing`. The bridge gives the copier to every hosted Vercel runtime that has `VERCEL_TOKEN`, `VERCEL_TEAM_ID` and `VERCEL_PROJECT_ID`. On a billable provider, the bridge wraps the copier in `metered_copier` (`core/sandbox/bridge.py`). Before each new copy, it reserves the copy's time limit (`image_copy_usd(COPY_RESERVE_SECONDS)`) on the run budget. After the copy, it settles the started minutes, also for a failed copy. A reused copy calls no copier and costs nothing. When the run cannot fund the copy, `BudgetError` stops it before it starts, and the provider passes that `BudgetError` on unchanged, not as `ImageCopyError`.
- **Docker.** A digest image that `docker image inspect` does not find is pulled with `docker pull` before the box starts, with a 30-minute limit. A cancel kills the pull at once, because a pull creates no container. `docker run` still uses `--pull never`. With credentials, the pull uses its own temporary `--config` folder that holds the auth, never the command line, and `-H` with the current context's daemon address. A tag or a local `sha256:` id is never pulled. A failed pull raises `SandboxInfraError`. Docker Hub references (no host, `docker.io`, `index.docker.io`, `registry-1.docker.io`) use Docker's own `https://index.docker.io/v1/` auth key; Apple logs in to `docker.io` for them (`registry_host`). Gap: `-H` keeps the daemon address but not a context's TLS material.
- **Apple container.** The provider already pulls its image. With credentials it first runs `container registry login --password-stdin <host>`, so the password goes only over stdin. A cancel kills the login and the pull at once. The login stores the credentials in the macOS Keychain, as a manual login does. A failed login stops the start. Gap: it is not verified that the CLI boots a local image by its `sha256:` id without a pull.
- **Daytona.** The digest image goes to Daytona as it is, and Daytona pulls it. Daytona takes no pull credentials per call: a private registry needs an entry in the Daytona organization (for ECR, an IAM role that Daytona assumes). So the provider takes no credentials.

## Repository scoring boxes

A repository run scores each version in two new boxes (SKY-398), plus one
new offline box for each `[target.<name>]` stage. The candidate box opens
from the saved after-setup state and runs the `[run]`
entry. The metric box opens from the saved metric state and holds only the
metric files and the runner. Each box has its own `operation_key`, so each
reserves its own hold. On Vercel the saved states are snapshots. In local
Docker mode they are tar files that the parent keeps, because a box keeps
`--read-only` and the parent does not use `docker commit`. `SandboxSpec`
names the state in `snapshot_id` or `snapshot_archive`. The opener checks the
prepared tree's digest before it lays out a version. The stage boxes open
before the metric runs. The metric reaches a stage with `call(name, input)`,
the parent runs the stage in its box, and it writes the answer back into the
metric box.

The metric setup box makes the saved metric state once for each run
(`RepoWorkspace._setup_metric`). It opens with `private=True`, no services,
no secret and the package registry hosts (`PACKAGE_REGISTRY_HOSTS`) as its
only network. It installs the packages of `.optimize/metric-requirements.txt`.
When `ascent.toml` sets `[metric] setup` (SKY-740), it then installs the
metric files into `.app-metric/repo` and runs the command there once, with
the 30-minute setup time limit. A failed or timed-out build raises
`RepoSetupError` with the redacted last lines of its output, before any
candidate box opens. After the build, the box removes the metric files
again, so the saved state holds the build output but no metric source. The
parent then saves the box state. The saved state can be the box working
folder only, so files that the build writes outside it may not be kept;
build into the metric files' folder. Files inside the working folder are
kept and enter every metric box. Local Docker boxes and the local runtime
set `HOME` to the working folder. The image sends the Go and Rust caches to
`/tmp` (see the table below), but the local runtime does not, so there
`~/.cargo` and `~/go` stay in the saved state. A metric setup should keep
its caches small, for example with `CARGO_HOME` or `GOMODCACHE` under
`/tmp`. Each metric box then extracts the metric files over that folder again, so the built files stay next to them.
The box has its own `metric-setup` operation key, so its time counts in the
run's cost.

The parent starts the `[run]` supervisor with `sudo: true`, through the model
mailbox, so the entry keeps its model route. On Vercel the root exec wrapper
first makes a root-owned `/tmp/.app-root-output-<token>` folder with mode 0755.
It stops if anything is already at that name. It sends the supervisor's
stdout to `output.out` in that folder. The supervisor checks that file and
its folder, then starts the entry as the owner of the
candidate tree, so the entry cannot write the wrapper's files. Before the
switch, the supervisor sets `no_new_privs` on itself, so the entry cannot use
the box's `sudo` to get back to root. If it cannot set the flag, it does not
start the entry. A root command gets only the system folders on `PATH`, from
the image's `sudo` rule and from the provider, because the box user can write
`/app/.venv/bin`. Those folders are root-owned, and the box user cannot write
any program file in them. Vercel's in-box agent starts `sudo` itself, so the
image puts a root-only guard folder, `/usr/local/libexec/skynet-path-guard`,
with one link to `/usr/bin/sudo`, first on its `PATH` and its login shell
`PATH`. A `sudo` that the box user plants in `/app/.venv/bin` is then never
found first. How the agent finds `sudo` is not verified on a real box; check
it on a real box before you pin the sandbox image. After the switch, the
entry gets the image's box `PATH` from `APP_ENTRY_PATH`: the guard folder
first, then `/app/.venv/bin`. In a local
Docker box the supervisor's stdout is a pipe and its root has no
capabilities, so it cannot switch users and the entry runs as the
supervisor's user. A root with capabilities switches users also with a pipe.
Only the supervisor command gets a root model proxy. That proxy starts from
`/usr/local/bin/python3` and runs only the proxy and config bytes whose
digests the parent sent. `test_metric_isolation.py` proves the user switch on Docker with a
privileged `docker exec` that stands in for Vercel's root.

## Offline dependencies

| Dependency | Execution identity |
| --- | --- |
| GEPA, including OA engines/recipes | `0632cdb5dcc052e690eab439e1b4a7e3e9cfe407` |
| DSPy | `3.3.1` |
| pip, for scorer wheel resolution | `26.2.1` |
| Node | `22.22.0` |
| Pi | `@earendil-works/pi-coding-agent@1.10.0` |
| Codex | `@openai/codex@0.153.0` |
| OpenCode | `opencode-ai@1.18.27` |
| Prime Agent | `prime-agent@0.9.7` (release tarball), with a prebuilt Python kernel at `/opt/prime-agent/kernel-venv` |
| Node for eve | `24.21.0` at `/opt/node24/bin/node`; eve only, because eve needs Node 24 or later |
| eve | `eve@1.0.0-rc.6`, with `ai@7.0.165`, `@ai-sdk/openai-compatible@3.0.87` and `zod@4.6.7` |
| ShinkaEvolve | `shinka-evolve==0.0.7` and its exact closure from `core/service_gateway/optimization/blackbox/shinka_requirements.txt`, in its own venv at `/opt/shinka/venv`; only image builds with `--build-arg INCLUDE_SHINKA_EVOLVE=1`, which the worker image needs because the engine runs in the worker |
| Deno, for the Flex-capable profile | `2.6.6`, with the prewarmed `/app/.deno` Pyodide cache |
| Go | `1.27.4` at `/usr/local/go`, with `go` and `gofmt` in `/usr/local/bin`; sandbox image builds only, with `--build-arg INCLUDE_GO_RUST=1` |
| Rust | `1.100.0` (`rustc`, `rustdoc`, `cargo` and the standard library, no `rustup`) at `/opt/rust`, linked in `/usr/local/bin`; sandbox image builds only, with `--build-arg INCLUDE_GO_RUST=1` |

The Go and Rust archives come from `go.dev/dl` and `static.rust-lang.org`, each with a pinned SHA-256 for amd64 and arm64. The image sets `GOCACHE=/tmp/go-build`, `GOPATH=/tmp/go` and `CARGO_HOME=/tmp/cargo`, because `/tmp` is writable in Vercel and local Docker boxes. `GOTOOLCHAIN=local` keeps the pinned Go: a `go.mod` that asks for a newer Go fails and does not download one.

`sandbox-runtime/package-lock.json` locks the CLI dependency graph and package integrity. Pi 1.10.0 publishes no `npm-shrinkwrap.json`. Its `package.json` pins its own `@earendil-works/*` packages (`pi-ai`, `pi-agent-core`, `pi-tui` and the others) to exactly `1.10.0`, so this lockfile and the launch-time `npm install -g` fallback outside protected runs resolve the same Pi packages. Its other dependencies use ranges, so the fallback passes `--before` with `PI_RESOLVE_BEFORE` (`harnesses/pi.py`, just after the Pi 1.10.0 release). Every fallback install then resolves the same tree. That tree can hold other patch versions of the non-Pi dependencies than this lockfile, and root `overrides` here apply only to this lockfile. When you change `PI_VERSION`, change `PI_RESOLVE_BEFORE` too: a time before the new release makes the fallback install fail. Prime Agent and its three `@earendil-works/*` runtime packages resolve from Prime Intellect's release host rather than the npm registry; lockfile integrity still applies. The Prime Agent kernel is built with the image's Python from the pinned `sandbox-runtime/prime-agent-kernel.txt`, and the Prime launch sets `PRIME_AGENT_KERNEL_PYTHON` to it so it never bootstraps over the network. ShinkaEvolve's pinned closure conflicts with the backend's own dependencies, so an image built with `--build-arg INCLUDE_SHINKA_EVOLVE=1` builds it into `/opt/shinka/venv` with the image's Python. The switch is off by default; an image without it omits the ~700 MB layer and its GPL packages. The engine runs in the worker: `shinka_evolve.py` starts the upstream runner as a child process of the worker with that interpreter (`native_runtime.SHINKA_IMAGE_PYTHON`). So the worker image needs the switch. A worker without the interpreter fails a single ShinkaEvolve run with `blackbox.shinka_interpreter_missing`. In Auto, the ShinkaEvolve lane fails and the other lanes go on. The engine readiness check of a Continue check runs in the API process, which uses the same backend image as the worker (`infra/terraform/scripts/build-push.sh` builds one image for both, with `--build-arg INCLUDE_SHINKA_EVOLVE=1`). It reports `shinka_ready` when `/opt/shinka/venv/bin/python` is executable, is Python 3.12 or later and finds the `shinka` package. When it is false, a Continue check refuses a single ShinkaEvolve run. The check reads the API's image, so it is true for the worker only while both services run the same image. The eve launch builds a temporary project outside the workspace. When the image has eve, the project links each preinstalled package into its own `node_modules`, so `eve build` runs with no registry. Its tools run in the run workspace through a Skynet sandbox provider. Python dependencies come from `uv.lock` or the selected complete requirements lock.

Codex uses Responses and disables transport retries/websockets in its generated provider configuration. OpenCode's pinned package bundles its OpenAI-compatible provider; the protected profile disables model-catalog refresh, updates, default auth plugins, and language-server downloads. Built-in readiness checks verify exact CLI versions in the selected sandbox. Authored dependency commands run in the same offline sandbox boundary and may use only packages already installed in the pinned image. Scorer and agent dependencies are installed during their paid Continue check; command syntax that requires a real candidate remains separately verified without inventing one. Missing offline dependencies fail setup clearly. The submitted run repeats preparation in its own boxes, so readiness evidence never substitutes for run isolation.

## Image platforms

`backend/Dockerfile` builds for `linux/amd64` and `linux/arm64` from the same file and the same locks. Vercel boxes use the amd64 image. ECS (`infra/terraform/scripts/build-push.sh`) uses the arm64 image. The Mac app's Apple container VMs (SKY-876) will use it too; today the Mac app still builds an amd64 image. Each architecture-specific download (the OpenCode binary package, Deno, `github-mcp-server`, Go and Rust) selects its build by `TARGETARCH` or `dpkg --print-architecture`, with a pinned checksum for each architecture where the Dockerfile pins one. npm installs the matching Codex binary package from `sandbox-runtime/package-lock.json`. The Python dependencies, the Prime Agent kernel venv, the ShinkaEvolve venv and the SWE-agent tree-sitter wheels (hash-pinned for both architectures) install on arm64 with no change. The arm64 sandbox image (`--build-arg INCLUDE_SHINKA_EVOLVE=1 --build-arg INCLUDE_SANDBOX_SUDO=1 --build-arg INCLUDE_GO_RUST=1`) was checked in a local Docker box (`--network none --read-only --cap-drop ALL`, tmpfs `/workspace` and `/tmp`) on 2026-12-03. These checks pass: `import core`, `SANDBOX_PROTOCOL` 32, `codex --version`, `opencode --version`, `deno --version`, `github-mcp-server --version`, `prime-agent --version`, the Prime Agent kernel imports, `pi`, `eve`, the ShinkaEvolve import, the tree-sitter parser, `go`, `rustc`, `cargo`, `/usr/bin/setpriv` and the sudo guard link. The image has no `/opt/autosaddler` on any architecture: AutoSaddler is a retired engine (`RETIRED_ENGINES` in `core/models/blackbox.py`). OpenCode needs a writable `HOME`, as every local and Vercel box gives it.

## Scorer packages

Python scorer setup inspects imports in the selected sandbox and resolves missing distributions against the account registry (Settings → Optimization; PyPI by default). Optional package requirements disambiguate import names and version constraints. Resolution uses pip 26.2.1 and accepts wheels with SHA-256 hashes only; source distributions and direct URL requirements are unsupported. The parent brokers bounded registry downloads through a separate package-only mailbox capability, with DNS pinning, TLS verification, and no redirects. Sandbox networking remains disabled.

The signed lock binds exact wheel versions, URLs, and hashes to the scorer source, Python patch version, and immutable sandbox image. Subsequent checks and runs install these artifacts into the private scorer workspace using `--no-index --no-deps --require-hashes`. An altered lock or changed source/image requires resolution again. The full scorer check executes after installation; resolving packages alone is not successful scorer evidence. Resolution and scorer checks use the same authorized setup budget and preserve pending usage and budget stops. Built-in image dependencies remain bound to the image digest. Registry downloads are limited to 256 MiB per wheel and 512 MiB per dependency set.

Candidates the optimizer writes later may import packages the lock never saw. Before such a candidate scores, the parent scans its imports and runs the setup script's `extend` action in the same box: missing roots resolve against the account registry with every locked distribution pinned as a constraint, and only the new wheels install. The relay therefore keeps the index reachable under a lock, bounded by the same budget check and download ceiling. A candidate whose packages cannot be installed receives that failure as scorer feedback.

The image ships OSMesa (`libosmesa6`, `libgl1`, `libglu1-mesa`) and the scorer runs with `PYOPENGL_PLATFORM=osmesa`, so PyOpenGL-based renderers such as pyrender work without a display or GPU.

## External evaluators and tools

User-selected remote evaluators keep their original `POST {candidate, case}` protocol. The parent retains the selected endpoint and bearer credential, pins its permitted DNS address, verifies TLS for the original host, and disables redirects and transport retries. Private/loopback endpoints require the existing explicit `DISCOVER_ALLOW_PRIVATE` deployment opt-in; cloud metadata addresses remain denied. The guest receives an opaque evaluator-only capability, separate from model, tool, and sandbox controls.

External evaluator and MCP service fees are outside Skynet Total. Their relay still checks the owning execution generation and cancellation state; it does not invent zero-cost provider receipts. Every hosted Anything setup and run requires the deployment's managed Vercel profile. The external endpoint call leaves through the trusted parent relay, while target and scorer execution stay in boxes. The engine runs in the worker. A supplied seed is scored on a non-held-out case, and an HTTP failure remains a failed check with the original status. Seedless setup verifies endpoint readiness and clearly defers the actual request until a real candidate exists.

## Skynet-keyed connectors

`core/billing/env_connectors.py` lists the hosted MCP connectors that Skynet pays for: `maps` (Google Maps Grounding Lite) and `browser` (Browserbase). Each catalog entry gives the hosted MCP URL, the config setting that holds Skynet's key, the allowed tool names and the USD price of one call.

- A run asks for connectors with `env_connectors: ["maps", ...]`. The parent gateway opens one `McpToolsBroker` for each connector, with its own scoped token, beside any user `live_mcp` roster. The guest gets only `_skynet_connector_routes` (gateway URL and token). It never gets the provider URL or the key.
- A connector with no key in config (`GOOGLE_MAPS_API_KEY`, `BROWSERBASE_API_KEY`) is not offered. Setup fails with a message that names each missing connector and its setting.
- Each `tools/call` reserves the tool's catalog price through `operation_quote` before the provider sees it, and settles that price as a `tool` cost with the connector name as its role. A call that does not fit the budget is refused before dispatch. A call that fails before the broker sends the tool request (an admission stop, a connection or `initialize` failure) releases its hold. A call that fails or is interrupted after the send settles at the catalog price, because connectors have no usage reconciler. Tool listing is free. A tool name outside the catalog is refused.
- The broker redacts each key header and query value from tool results. Keys never enter the payload, the run record or an error message.
- Applying connector lists to boxes and the guest environment wiring belong to SKY-354.

## Recovery contract

A worker that goes away does not end the run. The orphan sweep (`recover_orphaned_jobs` in `core/storage/remote.py`) requeues each funded active run whose lease expired. The run keeps the same job and cumulative funded budget. The requeue fences the previous execution generation, and the new generation waits for unresolved prior usage before it admits new work. The new generation opens the same step log and replays each committed step, with no model call and no box, until it reaches the first new step. A run with no committed step and no checkpoint starts again from the beginning. A run with committed steps gets at most `MAX_AUTOMATIC_RESUMES` (4) automatic resumes; other automatic requeues count against `job_max_attempts`. A graceful worker restart counts against neither. `recover_orphaned_jobs` and `requeue_for_resume` are the source of truth for the cases below. When the remaining budget cannot cover the resume, the run stops with `stop_reason=budget_reached`. When a user cancel or pause races the sweep, the run keeps the user's status. The sweep fails every other run that it cannot requeue, with `stop_reason=interrupted`. These are a run at `MAX_AUTOMATIC_RESUMES` or `job_max_attempts`, and a run whose prior usage makes no settlement progress for `ORPHANED_USAGE_WAIT`. The usage-wait stop keeps the interrupted budget generation (`recovery.interrupted_budget_generation`, from `_interrupted_recovery`). A user stop that races the sweep also keeps it, when the run has one. A cap stop does not keep it.

The owner can also Resume a run manually. The resume checks in `core/api/routers/optimizations/lifecycle.py` and `_resume_candidate_id` in `core/api/routers/_helpers.py` are the source of truth. Resume is offered for a `failed`, `cancelled`, `paused` or budget-stopped run that has a saved GEPA checkpoint or keeps the interrupted budget generation (`is_interrupted_stop`). Only GEPA writes checkpoints, so for every other engine manual Resume needs that kept generation. A run that the sweep failed at an automatic resume cap does not keep it, so without a GEPA checkpoint it offers Retry or Clone. A run stopped at `MAX_AUTOMATIC_RESUMES` has an attempts count of 4 or more, at or above the default `job_max_attempts` (3). So even with a GEPA checkpoint, Resume is offered only when `JOB_MAX_ATTEMPTS` is above its attempts count. The resume replays the step log in the same way. A saved checkpoint must still pass its compatibility checks, which include the run's pinned sandbox image. Any other stopped run offers Retry or Clone. Manual resumes count against `job_max_attempts`, except a resume of a paused run, of a budget stop or of a worker-restart stop.

Budget-reached stops and user cancellation are never resumed without the owner. A fresh restart returns to configuration for fresh authorization. A stopped run retains only an upstream-selected evaluated incumbent, with explicit final-evaluation evidence; no-result stops remain distinct from failures and from evaluated results.
