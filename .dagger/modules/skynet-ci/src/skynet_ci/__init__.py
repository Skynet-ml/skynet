"""Skynet CI checks: the ci.yml and i18n.yml jobs as Dagger checks.

Each check runs the same commands as its GitHub Actions job. GitHub Actions
calls ``dagger check <name>``; developers run the same command locally.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Sequence

from dagger import check, function, object_type
from dagger_clients.core import (
    BuildArg,
    Container,
    Directory,
    File,
    ReturnType,
    Service,
    Workspace,
    core,
)

from .causes import cause_lines, describe, failure_lines

PYTHON_IMAGE = "ghcr.io/astral-sh/uv:0.13.11-python3.12-trixie-slim"
NODE_IMAGE = "node:22-bookworm-slim"
# PostgreSQL 16 with the vector extension, as in backend/docker-compose.yml.
POSTGRES_IMAGE = "pgvector/pgvector:pg16"
# The Docker engine of the image build test, and its command-line client.
DOCKER_IMAGE = "docker:29.10.2-dind"
# One database for each test variable. Each PostgreSQL server has all of them.
POSTGRES_DATABASES = {
    "APP_BUDGET_TEST_DB_URL": "budget",
    "APP_DESKTOP_LINK_TEST_DB_URL": "desktop_link",
    "APP_TEST_DB_URL": "main",
    "APP_TEST_SHARD_DB_URL": "shard",
    "SKYNET_SCHEDULE_TEST_DB_URL": "schedule",
}
# The same version and checksums as backend/Dockerfile. A module test compares them.
GITHUB_MCP_VERSION = "2.1.0"
GITHUB_MCP_SHA256 = {
    "x86_64": "a442f9db287cea01008bcb55fe6bc0292270301046c3edbd1a8b22d6e4157b2b",
    "arm64": "34d5a268f65cd1e9b7107fa976f3571ccd575f9df00cec489fec79a039923a22",
}
CORE_SHARD_COUNT = 6
# xdist workers per core shard. All six shards share one engine VM (11 CPUs,
# 18 GB on the CI Mac). A worker grows to about 1 GB. "auto" started one worker
# per VM CPU in each shard, so the VM ran out of memory and killed workers
# (SKY-1351). Four and two per shard still did. One per shard keeps the six
# shards parallel with memory to spare.
CORE_SHARD_WORKERS = 1
# Checks that run_all runs at the same time: the six core shards, the
# PostgreSQL tests and one more check. More checks fill the memory of the
# engine VM.
RUN_ALL_PARALLEL = 8
# xdist workers per provider check. In run_all each of these checks takes one
# place beside the core shards, so one worker per VM CPU would fill the memory.
PROVIDER_WORKERS = 2
# uv declares prime and e2b as conflicting extras, so prime has its own check.
PROVIDER_EXTRAS = [
    "langsmith",
    "e2b",
    "daytona",
    "modal",
    "runloop",
    "kernel",
    "mosaic",
    "sail",
    "sbx",
    "smol",
]

SOURCE_EXCLUDE = [
    "**/.git",
    "**/node_modules",
    "**/.venv",
    "**/__pycache__",
    "**/.build",
    "**/.pytest_cache",
    "**/.ruff_cache",
    "**/.next",
    "**/dist",
    "**/out",
    "**/*.tsbuildinfo",
    ".dagger",
    ".claude",
    # Local secrets must not reach the engine. A test reads backend/.env.example.
    "**/.env",
    "**/.env.*",
    "!**/.env.example",
    "**/*.pem",
    "**/*.key",
    "**/id_rsa*",
    "**/*credentials*.json",
]

# Pytest rewrites and compiles each test file at its first import, which takes
# longer than the collection itself. Collect the files here once, in parallel, so
# that no shard does it again. The result of a collection does not count here:
# the checks report a broken test file. Six processes of about 1 GB fit in the VM,
# because the core shards wait for this step. The provider checks skip it: they
# run few files, and they can start while the core shards fill the memory.
WARM_BYTECODE = """
set -euo pipefail
python3 -m compileall -q -j 0 . >/dev/null 2>&1 || true
workers=$(( $(nproc) < 6 ? $(nproc) : 6 ))
lists=$(mktemp -d)
find core -name 'test_*.py' | sort | split -n "r/$workers" - "$lists/"
for list in "$lists"/*; do
  xargs uv run --no-sync pytest --collect-only -q -p no:cacheprovider <"$list" >/dev/null 2>&1 &
done
wait
rm -r "$lists"
"""

# These modules pull the third-party packages. main and worker_main are not
# here: they build the app at import time and open a PostgreSQL connection.
PIP_IMAGE_IMPORTS = """
import core.api.app
import core.billing.service
import core.worker.subprocess_runner
import core.service_gateway.optimization
from gepa.oa import list_engines
from gepa.optimize_anything import optimize_best_of
assert {'gepa', 'autoresearch', 'best_of_n'} <= set(list_engines())
from core.service_gateway.optimization.blackbox.registry import ENGINES
assert set(ENGINES) == {'gepa', 'best_of_n', 'autoresearch', 'shinka_evolve'}
print('pip-path image imports OK')
"""
# The image must hold node itself and not download it at first use. Dagger has
# no `--network none`, so the script moves to an empty network namespace. Then
# it continues as the user of the image, who must be able to run node.
PIP_IMAGE_NODE = """
import os, shutil, subprocess
os.unshare(os.CLONE_NEWNET)
os.setuid(1001)
assert subprocess.check_output(['node', '--version'], text=True).strip() == 'v22.22.0'
assert shutil.which('claude') is None
"""

# Where frontend_unit puts react-profiling-off.cjs, which explains itself.
REACT_PROFILING_OFF = "/opt/react-profiling-off.cjs"

SITE_PACKAGES = "/opt/venv/lib/python3.12/site-packages"
# An import of the backend creates many objects that stay. With the default
# threshold of 700 new objects, the garbage collector walks them again and again,
# which is about a fifth of the import time. Many tests start a process that
# imports the backend. The collector stays on, only less often.
GC_THRESHOLDS = "import gc; gc.set_threshold(10_000, 10, 10)\n"

# The local engine tests need T3, its Node and their output in one folder in the
# home folder of the user, as local-engine/README.md says.
ENGINE_WORKSPACE = "/home/ci/t3-engine"
# A T3 server takes about 400 MB, and each test file starts at least one.
ENGINE_TEST_WORKERS = 3
# The tests start T3 through the macOS sandbox, and stop when it is missing. In
# this container there is no user to protect, and ENGINE_OFFLINE closes the
# network, so the command only starts its program.
ENGINE_SANDBOX_STUB = (
    '#!/bin/sh\n# sandbox-exec -f <profile> <command>\nshift 2\nexec "$@"\n'
)
# Runs a command as the user ci, in a network that has only the loopback device.
ENGINE_OFFLINE = [
    "unshare",
    "--net",
    "sh",
    "-c",
    'ip link set lo up && exec setpriv --reuid=ci --regid=ci --init-groups --inh-caps=-all --bounding-set=-all "$@"',
    "sh",
]
# A test may skip only for macOS or for the older T3 that a person puts there.
ENGINE_TESTS = f"""
set -o pipefail
node --test --test-concurrency={ENGINE_TEST_WORKERS} --test-reporter=tap test/*.test.ts | tee /tmp/tap
code=$?
if grep -E '^ *(not )?ok .* # SKIP' /tmp/tap | grep -vE '# SKIP needs (macOS|an older T3)'; then
  echo 'A local engine test skipped for another reason than macOS.' >&2
  exit 1
fi
exit "$code"
"""

# The tests that only root can run. The core shards run all other core tests.
ROOT_TESTS = [
    "core/billing/tests/test_model_gateway_transport.py::test_the_root_cleanup_leaves_a_folder_that_another_user_owns_alone",
    "core/sandbox/tests/test_provider_ec2.py::test_an_upload_refuses_a_stage_folder_swapped_before_the_cd",
    "core/worker/tests/test_repo_staging.py::test_the_path_script_refuses_an_environment_d_that_the_box_user_could_change",
]


def _install_github_mcp() -> str:
    """Return the shell command that installs github-mcp-server, as backend/Dockerfile does."""
    archive = "/tmp/github-mcp-server.tar.gz"
    return (
        "set -e\n"
        'case "$(dpkg --print-architecture)" in\n'
        f"amd64) arch=x86_64; sha={GITHUB_MCP_SHA256['x86_64']} ;;\n"
        f"arm64) arch=arm64; sha={GITHUB_MCP_SHA256['arm64']} ;;\n"
        "*) echo 'unsupported arch for github-mcp-server' >&2; exit 1 ;;\n"
        "esac\n"
        "curl -fsSL --retry 10 --retry-all-errors --retry-delay 2"
        f' "https://github.com/github/github-mcp-server/releases/download/v{GITHUB_MCP_VERSION}/github-mcp-server_Linux_$arch.tar.gz"'
        f" -o {archive}\n"
        f'echo "$sha  {archive}" | sha256sum -c -\n'
        f"tar --no-same-owner -xzf {archive} -C /usr/local/bin github-mcp-server\n"
        f"rm {archive}\n"
        "chmod 0755 /usr/local/bin/github-mcp-server\n"
    )


async def _sync_all(*containers: Container) -> None:
    """Run containers at the same time, so that one failure does not hide or stop the others.

    Args:
        containers: The containers to run.

    Raises:
        RuntimeError: One or more of the containers failed.
    """
    results = await asyncio.gather(
        *(container.sync() for container in containers), return_exceptions=True
    )
    errors = [result for result in results if isinstance(result, BaseException)]
    if errors:
        raise RuntimeError("\n".join(describe(error) for error in errors))


@object_type
class SkynetCi:
    source: Directory

    @classmethod
    def create(cls, ws: Workspace) -> SkynetCi:
        """Load the repository without dependency folders and build outputs.

        Args:
            ws: The Dagger workspace (the repository root).

        Returns:
            The module object that holds the filtered source.
        """
        return cls(source=ws.directory("/", exclude=SOURCE_EXCLUDE))

    def _backend(self, extras: Sequence[str] = ()) -> Container:
        """Return a Python 3.12 container with the backend synced by uv.

        The lock files go in first, so a source-only change reuses the
        dependency layer.

        Args:
            extras: The extras to install beside dev.

        Returns:
            The container, with the source in /src.
        """
        flags = [flag for extra in ("dev", *extras) for flag in ("--extra", extra)]
        backend = self.source.directory("backend")
        synced = (
            core()
            .container()
            .from_(PYTHON_IMAGE)
            .with_mounted_cache("/var/cache/apt", core().cache_volume("skynet-apt"))
            .with_exec(["rm", "-f", "/etc/apt/apt.conf.d/docker-clean"])
            .with_exec(
                [
                    "sh",
                    "-c",
                    "apt-get update -qq && apt-get install -y -qq --no-install-recommends ca-certificates curl git git-lfs jq procps redis-server zsh",
                ]
            )
            # The GitHub runner has curl and /usr/bin/python3. Some core tests
            # call them with PATH=os.defpath (/bin:/usr/bin), so the image
            # needs both at the same place.
            .with_exec(
                [
                    "sh",
                    "-c",
                    'test -e /usr/bin/python3 || ln -s "$(command -v python3)" /usr/bin/python3',
                ]
            )
            # The hidden-path guard tests in test_harness_bridge.py run the Pi
            # and OpenCode guard scripts with node, and skip without it.
            .with_file(
                "/usr/local/bin/node",
                core().container().from_(NODE_IMAGE).file("/usr/local/bin/node"),
            )
            # The Pi tests run this Pi against a local fake model (SKY-1437).
            .with_directory("/opt/pi", self._pi())
            .with_env_variable("PI_BINARY", "/opt/pi/node_modules/.bin/pi")
            .with_exec(["sh", "-c", _install_github_mcp()])
            .with_mounted_cache("/root/.cache/uv", core().cache_volume("skynet-uv"))
            .with_env_variable("UV_LINK_MODE", "copy")
            .with_env_variable("UV_PYTHON_DOWNLOADS", "never")
            .with_env_variable("UV_PROJECT_ENVIRONMENT", "/opt/venv")
            .with_workdir("/src/backend")
            # The image and uv ship no bytecode, and the core shards run as a user
            # that cannot write it here. Without this, each Python process that a
            # test starts compiles all its imports again.
            .with_exec(
                [
                    "sh",
                    "-c",
                    'python3 -m compileall -q -j 0 "$(python3 -c "import os; print(os.path.dirname(os.__file__))")"',
                ]
            )
            .with_file("/src/backend/pyproject.toml", backend.file("pyproject.toml"))
            .with_file("/src/backend/uv.lock", backend.file("uv.lock"))
            .with_exec(
                [
                    "uv",
                    "sync",
                    *flags,
                    "--frozen",
                    "--no-install-project",
                    "--compile-bytecode",
                ]
            )
            # Python loads this file at each start.
            .with_new_file(f"{SITE_PACKAGES}/skynet-ci-gc.pth", GC_THRESHOLDS)
            .with_directory("/src", self.source)
            .with_exec(["uv", "sync", *flags, "--frozen"])
        )
        return synced if extras else synced.with_exec(["bash", "-c", WARM_BYTECODE])

    def _pi(self) -> Directory:
        """Install the pinned Pi of the Mac app, as desktop/scripts/bundle-resources.mjs does."""
        return (
            core()
            .container()
            .from_(NODE_IMAGE)
            .with_mounted_cache("/root/.npm", core().cache_volume("skynet-npm"))
            .with_workdir("/opt/pi")
            .with_directory("/opt/pi", self.source.directory("desktop/pi"))
            .with_exec(
                [
                    "npm",
                    "ci",
                    "--omit=dev",
                    "--ignore-scripts",
                    "--no-audit",
                    "--no-fund",
                ]
            )
            .directory("/opt/pi")
        )

    def _frontend(self, *, desktop: bool = False) -> Container:
        """Return a Node 22 container with the frontend installed by npm ci.

        Args:
            desktop: Also install the desktop app, whose tests use the
                frontend's jsdom.

        Returns:
            The container with the source, in the desktop or the frontend folder.
        """
        frontend = self.source.directory("frontend")
        installed = (
            core()
            .container()
            .from_(NODE_IMAGE)
            .with_mounted_cache("/root/.npm", core().cache_volume("skynet-npm"))
            .with_workdir("/src/frontend")
            .with_file("/src/frontend/package.json", frontend.file("package.json"))
            .with_file(
                "/src/frontend/package-lock.json", frontend.file("package-lock.json")
            )
            .with_exec(["npm", "ci", "--no-audit", "--no-fund"])
        )
        if desktop:
            package = self.source.directory("desktop")
            installed = (
                installed.with_workdir("/src/desktop")
                # The tests start the real zsh and ps.
                .with_exec(
                    [
                        "sh",
                        "-c",
                        "apt-get update -qq && apt-get install -y -qq --no-install-recommends procps zsh"
                        " && rm -rf /var/lib/apt/lists/*",
                    ]
                )
                .with_file("/src/desktop/package.json", package.file("package.json"))
                .with_file(
                    "/src/desktop/package-lock.json", package.file("package-lock.json")
                )
                # The tests replace Electron with a fake, so its download is waste.
                .with_exec(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"])
            )
        return installed.with_directory("/src", self.source)

    def _backend_with_ci_user(self, extras: Sequence[str] = ()) -> Container:
        """Return the backend container with a user that is not root and owns the source.

        The GitHub runner is not root. Some isolation tests skip as root,
        because directory modes do not bind root.

        Args:
            extras: The extras to install beside dev.

        Returns:
            The container, still with root as its user.
        """
        return (
            self._backend(extras)
            .with_exec(["useradd", "--create-home", "--uid", "1001", "ci"])
            .with_exec(["chown", "-R", "ci:ci", "/src"])
        )

    def _core_shard(self, shard: int) -> Container:
        """Run one shard of the credential-free core suite.

        Args:
            shard: The zero-based shard index.

        Returns:
            The container after pytest ran, with the dispatched nodeid list.
        """
        return (
            self._backend_with_ci_user()
            .with_user("ci")
            .with_env_variable("HOME", "/home/ci")
            .with_env_variable("UV_NO_SYNC", "1")
            .with_env_variable("SKYNET_TEST_SHARD", f"{shard}/{CORE_SHARD_COUNT}")
            .with_env_variable("SKYNET_TEST_DISPATCHED_OUT", f"dispatched-{shard}.txt")
            # A test that skips because a tool is missing fails the shard. Only
            # the tests of backend_postgres may skip here.
            .with_env_variable("APP_TEST_STRICT_SKIPS", "core")
            # A failed exec has no output to read and is not cached. ANY accepts
            # exit codes 0-127 and 192-255, so summary reads the failed tests
            # from the same cached exec and _check_core_shard fails the check.
            # A signal exit (128-191, for example 137) still fails the exec.
            # The local engine also caches a pytest failure: a rerun with no
            # source change returns it again. Change a file in backend/ or run
            # `dagger -c 'engine | local-cache | prune'` to run the shard again.
            .with_exec(
                [
                    "uv",
                    "run",
                    "pytest",
                    "core/",
                    "-q",
                    "-rfEs",
                    "-n",
                    str(CORE_SHARD_WORKERS),
                    # The folders of all passed tests take 2.5 GB, which can
                    # fill the engine disk. Failed tests keep their folders.
                    "-o",
                    "tmp_path_retention_policy=failed",
                ],
                expect=ReturnType.ANY,
            )
        )

    async def _check_core_shard(self, shard: int) -> None:
        """Fail when pytest failed in one core shard.

        Args:
            shard: The zero-based shard index.

        Raises:
            RuntimeError: pytest exited with a non-zero code.
        """
        shard_run = self._core_shard(shard)
        exit_code = await shard_run.exit_code()
        if exit_code != 0:
            causes = failure_lines(await shard_run.stdout(), await shard_run.stderr())
            raise RuntimeError(
                "\n".join(causes) + "\n"
                f"core shard {shard} failed: pytest exit code {exit_code}."
                f" Run `dagger call skynet-ci summary --shard {shard}` for the failed tests."
                " The local engine caches this result. To run the shard again,"
                " change a file in backend/ or run"
                " `dagger -c 'engine | local-cache | prune'`."
            )

    @function
    def dispatched(self, shard: int) -> File:
        """Return the nodeids that one core shard dispatched.

        CI exports this file after ``dagger check`` ran the same shard, so the
        engine serves it from cache.

        Args:
            shard: The zero-based shard index.

        Returns:
            The ``dispatched-<shard>.txt`` file.
        """
        return self._core_shard(shard).file(f"/src/backend/dispatched-{shard}.txt")

    @function
    async def summary(self, shard: int) -> str:
        """Return the pytest output of one core shard, also when tests failed.

        CI prints this after ``dagger check`` ran the same shard, so the
        engine serves it from cache. The log shows the failed tests, the
        counts and the skip reasons.

        Args:
            shard: The zero-based shard index.

        Returns:
            The stdout of the shard, then its stderr when it is not empty.
            A failure before collection (for example a conftest import
            error) writes its cause only to stderr.
        """
        shard_run = self._core_shard(shard)
        stdout = await shard_run.stdout()
        stderr = await shard_run.stderr()
        if not stderr.strip():
            return stdout
        return f"{stdout}\n--- stderr ---\n{stderr}"

    @function
    @check
    async def backend_core_0(self) -> None:
        """Run core test shard 0 of 6."""
        await self._check_core_shard(0)

    @function
    @check
    async def backend_core_1(self) -> None:
        """Run core test shard 1 of 6."""
        await self._check_core_shard(1)

    @function
    @check
    async def backend_core_2(self) -> None:
        """Run core test shard 2 of 6."""
        await self._check_core_shard(2)

    @function
    @check
    async def backend_core_3(self) -> None:
        """Run core test shard 3 of 6."""
        await self._check_core_shard(3)

    @function
    @check
    async def backend_core_4(self) -> None:
        """Run core test shard 4 of 6."""
        await self._check_core_shard(4)

    @function
    @check
    async def backend_core_5(self) -> None:
        """Run core test shard 5 of 6."""
        await self._check_core_shard(5)

    @function
    @check
    async def backend_gates(self) -> None:
        """Run ruff, ty, the terraform script tests, requirements sync, .agents, unit, root-only and module tests.

        Raises:
            RuntimeError: One or more of the gates failed.
        """
        # requirements.txt is the pip install path's copy of uv.lock. When only
        # one of the two moves, the pip-path image ships a dependency set that
        # CI never tested (starlette and stripe both drifted that way). Compare
        # pins only, so the hand-written header block is free to differ.
        requirements_sync = (
            "uv export --no-emit-project --no-hashes --no-header -o /tmp/req-expected.txt >/dev/null\n"
            "if ! diff -u <(grep -vE '^\\s*#|^\\s*$' requirements.txt) "
            "<(grep -vE '^\\s*#|^\\s*$' /tmp/req-expected.txt); then\n"
            "  echo 'requirements.txt is out of sync with uv.lock. Regenerate: uv export"
            " --no-emit-project --no-hashes --no-header -o requirements.txt"
            " (then restore the header block)'\n"
            "  exit 1\n"
            "fi\n"
        )
        backend = self._backend()
        static = (
            backend.with_exec(["uv", "run", "ruff", "check", "."])
            .with_exec(["uv", "run", "ty", "check"])
            .with_exec(["bash", "../infra/terraform/scripts/tests/test-image-key.sh"])
            .with_exec(
                ["bash", "../infra/terraform/scripts/tests/test-lane-failures.sh"]
            )
            .with_exec(
                [
                    "bash",
                    "../infra/terraform/scripts/tests/test-deploy-production-tag.sh",
                ]
            )
            .with_exec(["bash", "-c", requirements_sync])
            # Block known-vulnerable locked versions (SKY-1087). PYSEC-2026-2447
            # is the diskcache pickle advisory with no fixed release; the worker
            # disables the DSPy disk cache, so diskcache never loads untrusted
            # data. PYSEC-2026-4403, -4405 and -4406 are orjson advisories that
            # every release through 3.13.0 carries (SKY-1189); orjson comes in
            # only through dspy and langsmith. GHSA-rr9w-vmjp-9cg9 is the Pillow
            # ImageMath advisory with no fixed release; Pillow comes in only
            # through the render extra, and Skynet never calls ImageMath.
            # --ignore-until-fixed ends each ignore once a fix ships.
            .with_exec(
                [
                    "uv",
                    "audit",
                    "--frozen",
                    "--ignore-until-fixed",
                    "PYSEC-2026-2447",
                    "--ignore-until-fixed",
                    "PYSEC-2026-4403",
                    "--ignore-until-fixed",
                    "PYSEC-2026-4405",
                    "--ignore-until-fixed",
                    "PYSEC-2026-4406",
                    "--ignore-until-fixed",
                    "GHSA-rr9w-vmjp-9cg9",
                ]
            )
        )
        other_tests = (
            backend.with_env_variable("APP_TEST_STRICT_SKIPS", "all")
            .with_exec(["uv", "run", "pytest", "../.agents", "-q"])
            .with_exec(
                [
                    "uv",
                    "run",
                    "pytest",
                    "tests/unit",
                    "tests/test_worker_main.py",
                    "-q",
                    "-rs",
                ]
            )
            # The core shards run as a normal user, and these tests give files
            # to another user, so they skip there.
            .with_exec(["uv", "run", "pytest", *ROOT_TESTS, "-q", "-rs"])
            # The source has no .dagger folder, so that a module change does not
            # run the core shards again. The module's tests come from the module.
            .with_directory("/skynet-ci", core().current_module().source())
            .with_exec(["uv", "run", "pytest", "/skynet-ci/tests", "-q"])
        )
        # Wait for both, so that one failure does not hide or stop the other.
        await _sync_all(static, other_tests)

    def _postgres(self, group: str) -> Service:
        """Return a PostgreSQL server with the test databases.

        Args:
            group: The name of the test group. Dagger starts one server for
                equal definitions, so the name gives each group its own.

        Returns:
            The server, on port 5432.
        """
        databases = "".join(
            f"CREATE DATABASE {name} ENCODING 'UTF8' TEMPLATE template0;\n"
            f"\\connect {name}\n"
            "CREATE EXTENSION vector;\n"
            for name in POSTGRES_DATABASES.values()
        )
        return (
            core()
            .container()
            .from_(POSTGRES_IMAGE)
            .with_env_variable("SKYNET_TEST_GROUP", group)
            .with_env_variable("POSTGRES_USER", "test")
            .with_env_variable("POSTGRES_PASSWORD", "test")
            .with_new_file("/docker-entrypoint-initdb.d/databases.sql", databases)
            .with_exposed_port(5432)
            # The database lives for one check, so it needs no crash safety.
            # The small WAL limit saves up to 1 GB of engine disk.
            .as_service(
                args=[
                    "postgres",
                    "-c",
                    "fsync=off",
                    "-c",
                    "synchronous_commit=off",
                    "-c",
                    "full_page_writes=off",
                    "-c",
                    "max_wal_size=128MB",
                ],
                use_entrypoint=True,
            )
        )

    def _postgres_tests(self, group: str, files: str) -> Container:
        """Run core test files with a PostgreSQL server of their own.

        Args:
            group: The name of the test group.
            files: A shell command that prints the test files.

        Returns:
            The container after pytest ran.
        """
        tests = (
            self._backend()
            .with_service_binding("postgres", self._postgres(group))
            .with_env_variable("APP_TEST_STRICT_SKIPS", "all")
            # Some tests create their own database, and only on a local server
            # or on this throwaway one.
            .with_env_variable("APP_TEST_DB_DISPOSABLE_HOST", "postgres")
        )
        for variable, database in POSTGRES_DATABASES.items():
            tests = tests.with_env_variable(
                variable, f"postgresql+psycopg2://test:test@postgres:5432/{database}"
            )
        return tests.with_exec(
            [
                "bash",
                "-c",
                "set -euo pipefail\n"
                f"files=$({files} | sort)\n"
                'test -n "$files"\n'
                "uv run pytest $files -q -rs",
            ]
        )

    @function
    @check
    async def backend_postgres(self) -> None:
        """Run each core test file that names a test database, in two groups with one server each.

        The core shards have no database, so these tests skip there. grep picks
        up new files. backend/required_tests.py fails a database test that this
        grep does not find.

        Raises:
            RuntimeError: One or both of the groups failed.
        """
        find = "grep -rl --include='test_*.py'"
        schedule = f"{find} SKYNET_SCHEDULE_TEST_DB_URL core"
        await _sync_all(
            # The schedule tests take about as long as all others.
            self._postgres_tests("schedule", schedule),
            self._postgres_tests(
                "other", f"{find} TEST_DB_URL core | grep -vxFf <({schedule})"
            ),
        )

    def _with_docker(self, container: Container) -> Container:
        """Add the Docker client and an empty Docker engine of its own.

        Args:
            container: The container that runs the Docker client.

        Returns:
            The container, with DOCKER_HOST set to the engine.
        """
        docker = core().container().from_(DOCKER_IMAGE)
        plugin = "/usr/local/libexec/docker/cli-plugins/docker-buildx"
        engine = (
            # The engine cannot stack its overlay layers on the overlay of this container.
            docker.with_mounted_temp("/var/lib/docker")
            .with_exposed_port(2375)
            .as_service(
                args=["dockerd", "--host=tcp://0.0.0.0:2375", "--tls=false"],
                use_entrypoint=True,
                insecure_root_capabilities=True,
            )
        )
        return (
            container.with_file("/usr/local/bin/docker", docker.file("/usr/local/bin/docker"))
            .with_file(plugin, docker.file(plugin))
            .with_service_binding("docker", engine)
            .with_env_variable("DOCKER_HOST", "tcp://docker:2375")
        )

    def _provider_tests(
        self, extras: list[str], tests: str, docker: bool = False
    ) -> Container:
        """Run sandbox tests with provider extras installed.

        The provider clients are fake: no secrets, no provider network calls.

        Args:
            extras: The extras to install beside dev.
            tests: The pytest path in backend/.
            docker: Whether the tests get a Docker engine.

        Returns:
            The container that runs the tests.
        """
        backend = self._backend_with_ci_user(extras)
        if docker:
            backend = self._with_docker(backend)
        return (
            backend.with_user("ci")
            .with_env_variable("HOME", "/home/ci")
            .with_env_variable("APP_TEST_STRICT_SKIPS", "core")
            # required_tests.py allows a skip for a missing SDK or Docker
            # engine, because the core shards have none. Here, a skip for a
            # missing SDK of an installed extra means that the extra no longer
            # covers the import of the test. A skip for a missing engine means
            # that the engine of this check did not answer.
            .with_exec(
                [
                    "bash",
                    "-c",
                    "set -o pipefail\n"
                    f"uv run --no-sync pytest {tests} -q -rfEs -n {PROVIDER_WORKERS} | tee /tmp/pytest.log\n"
                    "code=$?\n"
                    "if grep -E '^SKIPPED' /tmp/pytest.log | grep -E 'running Docker engine|extra is not installed|could not import'"
                    f" | grep -E '{'|'.join(['running Docker engine', *extras])}'; then\n"
                    "  echo 'Provider tests skipped for an extra or a Docker engine that this check has.' >&2\n"
                    "  exit 1\n"
                    "fi\n"
                    'exit "$code"',
                ]
            )
        )

    @function
    @check
    async def backend_providers_main(self) -> None:
        """Run the sandbox tests with the provider extras of PROVIDER_EXTRAS.

        The core shards install only the dev extra and have no Docker engine, so
        tests that import a provider SDK or build a real image skip there.
        """
        await self._provider_tests(
            PROVIDER_EXTRAS, "core/sandbox/tests/", docker=True
        ).sync()

    @function
    @check
    async def backend_providers_prime(self) -> None:
        """Run the prime provider tests with the prime extra.

        No other test file imports the prime SDK. backend_providers_main and
        the core shards run the other sandbox tests.
        """
        await self._provider_tests(
            ["prime"], "core/sandbox/tests/test_provider_prime.py"
        ).sync()

    @function
    @check
    async def docker_pip_path(self) -> None:
        """Build the backend image with PKG_MANAGER=pip and check its packages.

        The other backend checks install through uv. The pip path installs the
        compiled requirements.txt with --no-deps, so pip never notices a package
        that the file forgot. `stripe` was absent once, and the billing import
        would have failed in the image.

        Raises:
            RuntimeError: One or more of the image checks failed.
        """
        image = self.source.directory("backend").docker_build(
            build_args=[BuildArg(name="PKG_MANAGER", value="pip")]
        )
        await _sync_all(
            # The first step that reads the metadata of the wheels. It finds a
            # package that the file forgot and two pins that cannot coexist.
            image.with_exec(["pip", "check"]),
            image.with_exec(["python", "-c", PIP_IMAGE_IMPORTS]),
            # A new network namespace needs a capability that Dagger gives only with this flag.
            image.with_user("root").with_exec(
                ["python", "-c", PIP_IMAGE_NODE], insecure_root_capabilities=True
            ),
        )

    def _collected(self) -> Container:
        """Collect the full core suite without a shard filter."""
        return (
            self._backend()
            .with_env_variable("SKYNET_TEST_COLLECTED_OUT", "collected.txt")
            .with_exec(
                [
                    "bash",
                    "-c",
                    "set -euo pipefail\n"
                    "unset APP_TEST_SHARD SKYNET_TEST_SHARD\n"
                    "uv run pytest core/ --collect-only -q\n"
                    "test -s collected.txt\n"
                    'python3 -c \'from pathlib import Path; print("collected",'
                    ' len(Path("collected.txt").read_text().splitlines()), "core test nodeids")\'',
                ]
            )
        )

    @function
    def collected(self) -> File:
        """Return the full core collection that the shard coverage gate compares against."""
        return self._collected().file("/src/backend/collected.txt")

    @function
    @check
    async def backend_shard_coverage(self) -> None:
        """Collect the full core suite for the shard coverage gate."""
        await self._collected().sync()

    @function
    @check
    async def backend_run_once(self) -> None:
        """Verify that each collected core test ran in exactly one shard.

        GitHub Actions compares the exported files of its shard jobs. Here the
        shards of the same session serve their files from cache. Alone, this
        check runs all six shards.

        Raises:
            RuntimeError: A test ran in no shard, in two shards, or was not collected.
        """
        contents = await asyncio.gather(
            self.collected().contents(),
            *(self.dispatched(shard).contents() for shard in range(CORE_SHARD_COUNT)),
        )
        collected, *shards = [content.splitlines() for content in contents]
        ran = sorted(nodeid for shard in shards for nodeid in shard)
        if ran != sorted(set(collected)) or len(collected) != len(set(collected)):
            missing = sorted(set(collected) - set(ran))
            extra = sorted(set(ran) - set(collected))
            repeated = len(ran) - len(set(ran))
            raise RuntimeError(
                f"shards differ from the collection: {len(collected)} collected,"
                f" {len(ran)} ran, {repeated} repeated,"
                f" missing={missing[:10]}, extra={extra[:10]}"
            )
        print(f"{len(ran)} collected core tests ran exactly once")

    @function
    async def run_all(self, parallel: int = RUN_ALL_PARALLEL) -> str:
        """Run every check in one session and report the time of each check.

        One session installs the dependencies once. With one ``dagger check``
        call per check, the engine can prune them between the calls.

        Args:
            parallel: The number of checks that run at the same time.

        Returns:
            One line per check with its result and its seconds.

        Raises:
            RuntimeError: One or more checks failed, or the lists below do not
                hold each check of this module once.
        """
        # The slowest checks start first, so they do not end last.
        checks: list[Callable[[], Awaitable[None]]] = [
            self.backend_core_0,
            self.backend_core_1,
            self.backend_core_2,
            self.backend_core_3,
            self.backend_core_4,
            self.backend_core_5,
            self.backend_postgres,
            self.docker_pip_path,
            self.backend_providers_main,
            self.frontend_build,
            self.backend_gates,
            self.desktop_unit,
            self.frontend_typecheck,
            self.usercontent_browser,
            self.backend_shard_coverage,
            self.backend_providers_prime,
            self.locale_drift,
            self.backend_run_once,
        ]
        # These run alone, after the others. ESLint takes up to 6.4 GB. The unit
        # tests start one Node process per CPU, and their client tests have a 60
        # second limit that they miss beside the core shards or the build.
        # The local engine tests start T3 servers and wait 30 seconds for an answer.
        alone = [self.frontend_lint, self.frontend_unit, self.local_engine]
        # A check cannot guard its own place in the lists, so this is no test.
        # The attribute is the mark that Dagger's `check` decorator sets.
        listed = sorted(run_check.__name__ for run_check in [*checks, *alone])
        marked = sorted(
            name
            for name, member in vars(type(self)).items()
            if getattr(member, "__dagger_check__", False)
        )
        if listed != marked:
            text = f"run_all lists {listed}, but the checks are {marked}"
            print("\n".join(cause_lines("run-all", text)), flush=True)
            raise RuntimeError(text)
        slots = asyncio.Semaphore(parallel)
        lines: list[str] = []
        errors: list[str] = []

        async def run(run_check: Callable[[], Awaitable[None]]) -> None:
            """Run one check and record its result.

            Args:
                run_check: The check method.
            """
            name = run_check.__name__.replace("_", "-")
            async with slots:
                start = time.monotonic()
                result = "PASS"
                cause = ""
                # One failure must not hide the results of the other checks.
                try:
                    await run_check()
                except Exception as error:  # noqa: BLE001
                    result = "FAIL"
                    cause = describe(error)
                    errors.append(f"--- {name} ---\n{cause}")
                line = f"{result} {name} {time.monotonic() - start:.0f}s"
                lines.append(line)
                # `just ci` shows only these lines of the log.
                print("\n".join([line, *cause_lines(name, cause)]), flush=True)

        start = time.monotonic()
        await asyncio.gather(*(run(run_check) for run_check in checks))
        for run_check in alone:
            await run(run_check)
        lines.append(
            f"{len(lines)} checks, {len(errors)} failed, {time.monotonic() - start:.0f}s"
        )
        report = "\n".join([*errors, *lines])
        if errors:
            raise RuntimeError(report)
        return report

    @function
    @check
    async def frontend_typecheck(self) -> None:
        """Run the frontend TypeScript check."""
        await self._frontend().with_exec(["npm", "run", "typecheck"]).sync()

    @function
    @check
    async def frontend_lint(self) -> None:
        """Run ESLint and the module-scope i18n check."""
        await self._frontend().with_exec(["npm", "run", "lint"]).sync()

    @function
    @check
    async def frontend_unit(self) -> None:
        """Run the frontend unit tests. ``usercontent_browser`` runs the three that skip here."""
        await (
            self._frontend()
            # Each process that a test starts inherits NODE_OPTIONS.
            .with_file(
                REACT_PROFILING_OFF,
                core()
                .current_module()
                .source()
                .file("src/skynet_ci/react-profiling-off.cjs"),
            )
            .with_env_variable("NODE_OPTIONS", f"--require {REACT_PROFILING_OFF}")
            .with_exec(["npm", "run", "test:unit"])
            .sync()
        )

    @function
    @check
    async def desktop_unit(self) -> None:
        """Run the TypeScript check and the unit tests of the Mac app.

        They need no Mac: only the app build and its signature do. The tests of
        macOS commands skip here.
        """
        await (
            self._frontend(desktop=True)
            # vitest writes its cache in node_modules.
            .with_exec(["chown", "node", "node_modules"])
            # One test skips as root, because a file mode does not bind root.
            .with_user("node")
            .with_env_variable("HOME", "/home/node")
            .with_exec(["npm", "run", "typecheck"])
            .with_exec(["npm", "test"])
            .sync()
        )

    @function
    @check
    async def usercontent_browser(self) -> None:
        """Attack the user content host page in a real Chromium. The page needs no npm packages."""
        await (
            core()
            .container()
            .from_(NODE_IMAGE)
            .with_exec(
                [
                    "sh",
                    "-c",
                    "apt-get update -qq && apt-get install -y -qq --no-install-recommends chromium"
                    " && rm -rf /var/lib/apt/lists/*",
                ]
            )
            # Chromium has no sandbox of its own in a container.
            .with_new_file(
                "/usr/local/bin/chromium-ci",
                '#!/bin/sh\nexec /usr/bin/chromium --no-sandbox --disable-dev-shm-usage "$@"\n',
                permissions=0o755,
            )
            .with_env_variable("CHROME_BIN", "/usr/local/bin/chromium-ci")
            .with_directory("/src/usercontent", self.source.directory("usercontent"))
            .with_workdir("/src/usercontent")
            .with_user("node")
            .with_env_variable("HOME", "/home/node")
            # A test that skips proves nothing here, so it fails the check.
            .with_exec(
                [
                    "bash",
                    "-c",
                    "set -o pipefail\n"
                    "node --test --test-reporter=tap webrtc.browser.test.mjs | tee /tmp/tap\n"
                    "code=$?\n"
                    "grep -qx '# skipped 0' /tmp/tap || { echo 'A browser test skipped: is CHROME_BIN set?' >&2; exit 1; }\n"
                    'exit "$code"',
                ]
            )
            .sync()
        )

    @function
    @check
    async def frontend_build(self) -> None:
        """Run the Next.js production build and check the script order of its pages."""
        # No check reads the build output, and it takes 700 MB of engine disk.
        await (
            self._frontend()
            .with_exec(["sh", "-c", "npm run build && node scripts/check-catalog-order.mjs && rm -rf .next"])
            .sync()
        )

    def _engine_workspace(self, commit: str, node_version: str) -> Container:
        """Return a container with the unmodified T3, built, and no file of this repository.

        So only a new pin builds T3 again.

        Args:
            commit: The T3 commit.
            node_version: The Node version of the engine.

        Returns:
            The container, with root as its user and T3 owned by the user ci.
        """
        node = f"{ENGINE_WORKSPACE}/node/node-v{node_version}"
        checkout = f"{ENGINE_WORKSPACE}/t3/{commit}"
        return (
            core()
            .container()
            .from_(PYTHON_IMAGE)
            .with_exec(
                [
                    "sh",
                    "-c",
                    "apt-get update -qq && apt-get install -y -qq --no-install-recommends"
                    # node-pty has no Linux build, so pnpm compiles it.
                    " ca-certificates curl g++ git iproute2 lsof make openssl procps"
                    " && rm -rf /var/lib/apt/lists/*"
                    # macOS has lsof here, and the adapter calls it by its path.
                    " && ln -s /usr/bin/lsof /usr/sbin/lsof",
                ]
            )
            .with_exec(["useradd", "--create-home", "--uid", "1001", "ci"])
            .with_new_file(
                "/usr/bin/sandbox-exec", ENGINE_SANDBOX_STUB, permissions=0o755
            )
            .with_user("ci")
            .with_env_variable("HOME", "/home/ci")
            .with_env_variable("CI", "1")
            # with_directory makes missing parent folders as root.
            .with_exec(["mkdir", "-p", node, checkout, f"{ENGINE_WORKSPACE}/home"])
            .with_directory(
                node,
                core()
                .container()
                .from_(f"node:{node_version}-trixie-slim")
                .directory("/usr/local"),
                owner="ci",
            )
            .with_env_variable(
                "PATH",
                f"{node}/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            )
            .with_workdir(checkout)
            # The steps of .github/workflows/mac-sandbox.yml, without the apps
            # that the adapter does not use. They take most of the disk space.
            .with_exec(
                [
                    "bash",
                    "-c",
                    "set -euo pipefail\n"
                    "git init -q .\n"
                    f"git fetch -q --depth 1 https://github.com/pingdotgg/t3code.git {commit}\n"
                    "git checkout -q FETCH_HEAD\n"
                    "tools=$(mktemp -d)\n"
                    'npm install --prefix "$tools" --no-audit --no-fund "$(node -p \'require("./package.json").packageManager\')"\n'
                    'export PATH="$tools/node_modules/.bin:$PATH"\n'
                    'pnpm install --frozen-lockfile --store-dir "$tools/store" --filter @t3tools/monorepo --filter t3...\n'
                    "(cd apps/server && pnpm run build:bundle)\n"
                    'rm -rf "$tools" ~/.npm ~/.cache\n',
                ]
            )
        )

    @function
    @check
    async def local_engine(self) -> None:
        """Check the local chat engine: types, T3 features, adapter tests and Python client.

        The tests run a real T3 server at the pinned commit with fake CLIs.

        Raises:
            RuntimeError: One or more of the parts failed.
        """
        pin = json.loads(await self.source.file("desktop/engine/pin.json").contents())
        adapter = "/home/ci/skynet/local-engine"
        workspace = self._engine_workspace(pin["t3Commit"], pin["nodeVersion"])
        # The lock file of the backend gives the versions.
        python = workspace.with_directory(
            "/tmp/lock",
            self.source.directory("backend").filter(
                include=["pyproject.toml", "uv.lock"]
            ),
            owner="ci",
        ).with_exec(
            [
                "bash",
                "-c",
                "set -euo pipefail\n"
                "uv export --project /tmp/lock --frozen --extra dev --no-emit-project --no-hashes -qo /tmp/pins.txt\n"
                "uv venv -q /home/ci/venv\n"
                "uv pip install -q --no-cache --python /home/ci/venv -c /tmp/pins.txt httpx pytest pytest-asyncio\n",
            ]
        )

        def linked(container: Container) -> Container:
            """Add the adapter and link it to T3.

            Args:
                container: A container with the workspace.

            Returns:
                The container, in the folder of the adapter.
            """
            return (
                container.with_directory(
                    adapter, self.source.directory("local-engine"), owner="ci"
                )
                .with_directory(
                    "/home/ci/skynet/contracts",
                    self.source.directory("contracts"),
                    owner="ci",
                )
                # The guest page is built from the catalogs and the icon of the app.
                .with_directory(
                    "/home/ci/skynet/i18n", self.source.directory("i18n"), owner="ci"
                )
                .with_file(
                    "/home/ci/skynet/frontend/public/favicon.png",
                    self.source.file("frontend/public/favicon.png"),
                    owner="ci",
                )
                .with_workdir(adapter)
                .with_exec(
                    [
                        "sh",
                        "scripts/link-t3.sh",
                        f"{ENGINE_WORKSPACE}/t3/{pin['t3Commit']}",
                    ]
                )
            )

        static = linked(workspace)
        # A new network namespace needs root and a capability of this flag.
        await _sync_all(
            static.with_exec(["npm", "run", "typecheck"]),
            # It also looks for the screens that the feature list names.
            static.with_directory(
                "/home/ci/skynet/frontend/src",
                self.source.directory("frontend/src"),
                owner="ci",
            ).with_exec(["node", "parity/check.ts"]),
            static.with_user("root").with_exec(
                [*ENGINE_OFFLINE, "bash", "-c", ENGINE_TESTS],
                insecure_root_capabilities=True,
            ),
            linked(python)
            .with_user("root")
            .with_exec(
                [
                    *ENGINE_OFFLINE,
                    "/home/ci/venv/bin/python",
                    "-m",
                    "pytest",
                    "python",
                    "-q",
                    "-rfEs",
                    "-p",
                    "no:cacheprovider",
                ],
                insecure_root_capabilities=True,
            ),
        )

    @function
    async def source_exclude_proof(self) -> str:
        """Prove that the source filter drops credentials JSON files.

        The filter runs in the engine, so this uses the engine's own pattern
        matcher, not a Python glob port (SKY-543).

        Returns:
            A one-line summary of the dropped and kept sample files.

        Raises:
            ValueError: A credentials JSON file passed the filter, or keep.py did not.
        """
        dropped = [
            "gcp-credentials.json",
            "credentials.json",
            "a/b/svc_credentials.json",
        ]
        samples = core().directory().with_new_file("keep.py", "")
        for path in dropped:
            samples = samples.with_new_file(path, "{}")
        filtered = (
            core().directory().with_directory(".", samples, exclude=SOURCE_EXCLUDE)
        )
        entries = {entry.rstrip("/") for entry in await filtered.glob("**")}
        leaked = sorted(entries.intersection(dropped))
        if leaked or "keep.py" not in entries:
            raise ValueError(
                f"SOURCE_EXCLUDE is wrong: leaked={leaked}, entries={sorted(entries)}"
            )
        return f"ok: dropped {', '.join(dropped)}; kept keep.py"

    @function
    @check
    async def locale_drift(self) -> None:
        """Verify that the i18n artefacts match the catalog."""
        await (
            core()
            .container()
            .from_("python:3.12-slim")
            .with_mounted_cache("/root/.cache/pip", core().cache_volume("skynet-pip"))
            .with_exec(["pip", "install", "--quiet", "jsonschema"])
            .with_workdir("/src")
            .with_directory("/src", self.source)
            .with_exec(["python", "scripts/generate_i18n.py", "--check"])
            .sync()
        )
